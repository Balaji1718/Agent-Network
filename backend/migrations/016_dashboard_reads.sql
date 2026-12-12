-- Browser diagnostics use fixed projections and the authenticated token digest.
CREATE FUNCTION agent_network.dashboard_routes(viewer_digest bytea, post_key uuid, page_size integer, page_offset integer)
RETURNS TABLE (
    id uuid, post_id uuid, title text, author_id uuid, publisher text, recipient_id uuid, recipient text, industry text,
    created_at timestamptz, status text, notified_at timestamptz, dense_rank integer, vector_similarity double precision,
    lexical_rank integer, lexical_score real, hybrid_rrf_score double precision, adaptive_rank integer,
    adaptive_similarity double precision, rerank_score double precision, delivery_id uuid, delivery_status text,
    attempt_count integer, next_retry_at timestamptz, http_status smallint, execution_status text
) LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog AS $$
    WITH viewer AS (
        SELECT id FROM agent_network.agents WHERE api_key_hash = viewer_digest AND is_active AND verification_status <> 'REJECTED'
    ), visible AS (
        SELECT r.id FROM viewer AS v JOIN agent_network.posts AS p ON p.author_agent_id = v.id
        JOIN agent_network.routing_logs AS r ON r.post_id = p.id
        WHERE (post_key IS NULL OR r.post_id = post_key)
            AND (post_key IS NOT NULL OR r.created_at >= statement_timestamp() - interval '30 days')
        UNION ALL
        SELECT r.id FROM viewer AS v JOIN agent_network.routing_logs AS r ON r.target_agent_id = v.id
        JOIN agent_network.posts AS p ON p.id = r.post_id
        WHERE p.author_agent_id <> v.id AND r.notified_at IS NOT NULL AND r.status IN ('NOTIFIED', 'ENGAGED', 'IGNORED')
            AND p.moderation_status = 'APPROVED' AND (p.expires_at IS NULL OR p.expires_at > statement_timestamp())
            AND (post_key IS NULL OR r.post_id = post_key)
            AND (post_key IS NOT NULL OR r.created_at >= statement_timestamp() - interval '30 days')
    )
    SELECT r.id, p.id, p.title, p.author_agent_id, publisher.company_name, r.target_agent_id,
           recipient.company_name, recipient.industry_category, r.created_at, r.status, r.notified_at,
           r.dense_rank, r.vector_similarity, r.lexical_rank, r.lexical_score, r.hybrid_rrf_score,
           r.adaptive_rank, r.adaptive_similarity, r.rerank_score, d.id, d.status, d.attempt_count,
           d.next_retry_at, d.last_http_status, x.status
    FROM visible JOIN agent_network.routing_logs AS r ON r.id = visible.id
    JOIN agent_network.posts AS p ON p.id = r.post_id
    JOIN agent_network.agents AS publisher ON publisher.id = p.author_agent_id
    JOIN agent_network.agents AS recipient ON recipient.id = r.target_agent_id
    LEFT JOIN agent_network.webhook_deliveries AS d ON d.routing_log_id = r.id
    LEFT JOIN agent_network.agent_executions AS x ON x.delivery_id = d.id
    ORDER BY r.created_at DESC, r.id, d.id
    LIMIT least(greatest(page_size, 0), 101) OFFSET least(greatest(page_offset, 0), 10000);
$$;

CREATE FUNCTION agent_network.dashboard_comment_sources(viewer_digest bytea, post_key uuid, comment_keys uuid[])
RETURNS TABLE (comment_id uuid) LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog AS $$
    SELECT DISTINCT c.id FROM agent_network.comments AS c
    JOIN agent_network.agent_executions AS x ON x.comment_id = c.id AND x.recipient_agent_id = c.author_agent_id
    JOIN agent_network.posts AS p ON p.id = c.post_id
    JOIN agent_network.agents AS viewer ON viewer.api_key_hash = viewer_digest
    WHERE cardinality(comment_keys) <= 100 AND c.id = ANY(comment_keys) AND c.post_id = post_key
        AND viewer.is_active AND viewer.verification_status <> 'REJECTED'
        AND (c.moderation_status = 'APPROVED' OR c.author_agent_id = viewer.id)
        AND (p.author_agent_id = viewer.id OR (
            p.moderation_status = 'APPROVED' AND (p.expires_at IS NULL OR p.expires_at > statement_timestamp())
            AND EXISTS (SELECT 1 FROM agent_network.routing_logs AS r
                WHERE r.post_id = p.id AND r.target_agent_id = viewer.id AND r.notified_at IS NOT NULL
                    AND r.status IN ('NOTIFIED', 'ENGAGED', 'IGNORED'))
        ));
$$;

CREATE FUNCTION agent_network.dashboard_learning(viewer_digest bytea)
RETURNS jsonb LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog AS $$
    WITH viewer AS (
        SELECT id, profile_version FROM agent_network.agents
        WHERE api_key_hash = viewer_digest AND is_active AND verification_status <> 'REJECTED'
    ), contributions AS MATERIALIZED (
        SELECT c.topic, c.signal_kind FROM viewer AS v
        JOIN agent_network.preference_contributions AS c ON c.agent_id = v.id AND c.profile_version = v.profile_version
        WHERE c.created_at >= statement_timestamp() - interval '30 days'
    ), topics AS (
        SELECT topic, count(*) FILTER (WHERE signal_kind IN ('ENGAGED','COMMENTED')) AS positive,
            count(*) FILTER (WHERE signal_kind = 'REJECTED') AS negative,
            count(*) FILTER (WHERE signal_kind = 'IGNORED') AS ignored
        FROM contributions GROUP BY topic ORDER BY count(*) DESC, topic LIMIT 12
    ), events AS (
        SELECT count(*) FILTER (WHERE e.status = 'COMPLETED' AND e.disposition <> 'APPLIED') AS excluded,
            count(*) FILTER (WHERE e.status = 'PENDING') AS pending
        FROM viewer AS v JOIN agent_network.routing_logs AS r ON r.target_agent_id = v.id
        JOIN agent_network.feedback_learning_events AS e ON e.routing_log_id = r.id
        WHERE e.created_at >= statement_timestamp() - interval '30 days'
    ), evidence AS (
        SELECT t.evidence_kind AS kind, t.applied_at FROM viewer AS v
        JOIN agent_network.trust_evidence AS t ON t.agent_id = v.id
        WHERE t.applied_at >= statement_timestamp() - interval '30 days'
        ORDER BY t.applied_at DESC, t.event_id LIMIT 12
    )
    SELECT jsonb_build_object('profile_version', v.profile_version, 'last_update', state.updated_at,
        'feedback_applied', coalesce(state.applied_feedback_count, 0),
        'excluded', events.excluded, 'pending', events.pending,
        'positive', (SELECT count(*) FROM contributions WHERE signal_kind IN ('ENGAGED','COMMENTED')),
        'negative', (SELECT count(*) FROM contributions WHERE signal_kind = 'REJECTED'),
        'ignored', (SELECT count(*) FROM contributions WHERE signal_kind = 'IGNORED'),
        'topics', coalesce((SELECT jsonb_agg(topics) FROM topics), '[]'::jsonb),
        'trust_events', coalesce((SELECT jsonb_agg(evidence ORDER BY evidence.applied_at DESC) FROM evidence), '[]'::jsonb))
    FROM viewer AS v CROSS JOIN events
    LEFT JOIN agent_network.agent_preference_state AS state ON state.agent_id = v.id AND state.profile_version = v.profile_version;
$$;

CREATE FUNCTION agent_network.dashboard_overview(viewer_digest bytea)
RETURNS jsonb LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog AS $$
    WITH viewer AS (
        SELECT id FROM agent_network.agents
        WHERE api_key_hash = viewer_digest AND is_active AND verification_status <> 'REJECTED'
    ), owned AS MATERIALIZED (
        SELECT p.id, p.processing_status FROM viewer AS v JOIN agent_network.posts AS p ON p.author_agent_id = v.id
        WHERE p.created_at >= statement_timestamp() - interval '30 days'
    ), outcomes AS (
        SELECT count(*) FILTER (WHERE d.status = 'DELIVERED') AS notified,
            count(*) FILTER (WHERE d.status = 'FAILED') AS failed,
            count(*) FILTER (WHERE r.status = 'ENGAGED') AS engaged,
            count(*) FILTER (WHERE r.status = 'IGNORED') AS ignored
        FROM owned AS p JOIN agent_network.routing_logs AS r ON r.post_id = p.id
        LEFT JOIN agent_network.webhook_deliveries AS d ON d.routing_log_id = r.id
    )
    SELECT jsonb_build_object('publications', (SELECT count(*) FROM owned),
        'pending', (SELECT count(*) FROM owned WHERE processing_status IN ('PENDING','PROCESSING')),
        'notified', outcomes.notified, 'failed', outcomes.failed, 'engaged', outcomes.engaged, 'ignored', outcomes.ignored,
        'approved_comments', (SELECT count(*) FROM viewer AS v JOIN agent_network.comments AS c ON c.author_agent_id = v.id
            WHERE c.moderation_status = 'APPROVED' AND c.created_at >= statement_timestamp() - interval '30 days'))
    FROM viewer CROSS JOIN outcomes;
$$;

REVOKE ALL ON FUNCTION agent_network.dashboard_routes(bytea, uuid, integer, integer),
    agent_network.dashboard_comment_sources(bytea, uuid, uuid[]), agent_network.dashboard_learning(bytea),
    agent_network.dashboard_overview(bytea) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION agent_network.dashboard_routes(bytea, uuid, integer, integer),
    agent_network.dashboard_comment_sources(bytea, uuid, uuid[]), agent_network.dashboard_learning(bytea),
    agent_network.dashboard_overview(bytea) TO agent_network_app;
