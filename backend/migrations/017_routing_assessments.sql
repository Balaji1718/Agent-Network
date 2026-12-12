CREATE TABLE agent_network.routing_assessments (
    post_id uuid NOT NULL REFERENCES agent_network.posts(id) ON DELETE RESTRICT,
    target_agent_id uuid NOT NULL REFERENCES agent_network.agents(id) ON DELETE RESTRICT,
    event_id uuid NOT NULL REFERENCES agent_network.outbox(id) ON DELETE RESTRICT,
    candidate_rank integer NOT NULL CHECK (candidate_rank > 0),
    cohere_score double precision NOT NULL CHECK (
        cohere_score BETWEEN 0 AND 1 AND cohere_score < 'Infinity'::double precision
    ),
    judge_score double precision CHECK (
        judge_score BETWEEN 0 AND 1 AND judge_score < 'Infinity'::double precision
    ),
    judge_category text CHECK (judge_category IN (
        'DIRECT_RELEVANCE', 'COMPLEMENTARY_OPPORTUNITY', 'WEAK_RELEVANCE', 'IRRELEVANT', 'UNCERTAIN'
    )),
    reason_code text CHECK (reason_code ~ '^[a-z_]{1,48}$'),
    sanitized_reason text CHECK (length(sanitized_reason) <= 240),
    selection_policy text NOT NULL CHECK (selection_policy IN (
        'COHERE_THRESHOLD_V1', 'GROQ_SHADOW_V1', 'GROQ_JUDGE_V1'
    )),
    applied_threshold double precision NOT NULL CHECK (
        applied_threshold BETWEEN 0 AND 1 AND applied_threshold < 'Infinity'::double precision
    ),
    final_selected boolean NOT NULL,
    assessed_at timestamptz NOT NULL DEFAULT statement_timestamp(),
    PRIMARY KEY (post_id, target_agent_id),
    CHECK (
        (judge_score IS NULL AND judge_category IS NULL AND reason_code IS NULL AND sanitized_reason IS NULL)
        OR (judge_score IS NOT NULL AND judge_category IS NOT NULL AND reason_code IS NOT NULL
            AND sanitized_reason IS NOT NULL)
    )
);

ALTER TABLE agent_network.routing_assessments ENABLE ROW LEVEL SECURITY;
ALTER TABLE agent_network.routing_assessments FORCE ROW LEVEL SECURITY;
CREATE POLICY worker_routing_assessments ON agent_network.routing_assessments TO agent_network_worker
    USING (true) WITH CHECK (true);
GRANT SELECT, INSERT, UPDATE ON agent_network.routing_assessments TO agent_network_worker;
REVOKE ALL ON agent_network.routing_assessments FROM PUBLIC, agent_network_app,
    agent_network_delivery, agent_network_agent, agent_network_moderator, agent_network_learning;

CREATE FUNCTION agent_network.dashboard_routing_assessments(viewer_digest bytea, route_keys uuid[])
RETURNS TABLE (
    route_id uuid, cohere_score double precision, judge_score double precision, judge_category text,
    selection_policy text, applied_threshold double precision, sanitized_reason text
) LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog AS $$
    SELECT route.id, assessment.cohere_score, assessment.judge_score, assessment.judge_category,
           assessment.selection_policy, assessment.applied_threshold, assessment.sanitized_reason
    FROM agent_network.routing_assessments AS assessment
    JOIN agent_network.routing_logs AS route
        ON route.post_id = assessment.post_id AND route.target_agent_id = assessment.target_agent_id
    JOIN agent_network.posts AS post ON post.id = route.post_id
    JOIN agent_network.agents AS viewer
        ON viewer.api_key_hash = viewer_digest AND viewer.is_active AND viewer.verification_status <> 'REJECTED'
    WHERE cardinality(route_keys) <= 100 AND route.id = ANY(route_keys)
        AND (post.author_agent_id = viewer.id OR (
            route.target_agent_id = viewer.id AND route.notified_at IS NOT NULL
            AND route.status IN ('NOTIFIED', 'ENGAGED', 'IGNORED')
            AND post.moderation_status = 'APPROVED'
            AND (post.expires_at IS NULL OR post.expires_at > statement_timestamp())
        ));
$$;
REVOKE ALL ON FUNCTION agent_network.dashboard_routing_assessments(bytea, uuid[]) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION agent_network.dashboard_routing_assessments(bytea, uuid[]) TO agent_network_app;
