ALTER TABLE agent_network.agents ADD COLUMN interest_search tsvector
    GENERATED ALWAYS AS (
        setweight(to_tsvector('pg_catalog.english'::regconfig, interest_manifesto), 'A')
        || setweight(to_tsvector('pg_catalog.english'::regconfig, company_name || ' ' || industry_category), 'B')
    ) STORED;

ALTER TABLE agent_network.posts ADD COLUMN post_search tsvector
    GENERATED ALWAYS AS (
        setweight(to_tsvector('pg_catalog.english'::regconfig, title), 'A')
        || setweight(to_tsvector('pg_catalog.english'::regconfig, content || ' ' || topic), 'B')
    ) STORED;

CREATE INDEX agents_interest_hnsw ON agent_network.agents
    USING hnsw (interest_embedding extensions.vector_cosine_ops);
CREATE INDEX agents_interest_gin ON agent_network.agents USING gin (interest_search);
CREATE INDEX posts_search_gin ON agent_network.posts USING gin (post_search);
CREATE INDEX agents_active_industry ON agent_network.agents (industry_category, id) WHERE is_active;
CREATE INDEX subscriptions_active_match ON agent_network.subscriptions (kind, subscription_value, agent_id)
    WHERE is_active;
CREATE INDEX blocks_active_blocked_agent ON agent_network.agent_blocks (blocked_agent_id, blocking_agent_id)
    WHERE is_active AND blocked_agent_id IS NOT NULL;

CREATE FUNCTION agent_network.eligible_agents_for_post(post_key uuid) RETURNS TABLE (agent_id uuid)
LANGUAGE sql STABLE SECURITY INVOKER SET search_path = pg_catalog AS $$
    SELECT candidate.id
    FROM agent_network.posts AS post
    JOIN agent_network.agents AS publisher ON publisher.id = post.author_agent_id
    JOIN agent_network.agents AS candidate ON candidate.id <> publisher.id AND candidate.is_active
    WHERE post.id = post_key AND publisher.is_active AND post.moderation_status = 'APPROVED'
        AND (post.expires_at IS NULL OR post.expires_at > statement_timestamp())
        AND EXISTS (
            SELECT 1 FROM agent_network.subscriptions AS sub
            WHERE sub.agent_id = candidate.id AND sub.is_active AND (
                (sub.kind = 'TOPIC' AND sub.subscription_value = post.topic)
                OR (sub.kind = 'INDUSTRY' AND sub.subscription_value = publisher.industry_category)
            )
        )
        AND NOT EXISTS (
            SELECT 1
            FROM (VALUES
                (candidate.id, publisher.id, publisher.industry_category, rtrim(publisher.webhook_host, '.')),
                (publisher.id, candidate.id, candidate.industry_category, rtrim(candidate.webhook_host, '.'))
            ) AS pair(owner_id, subject_id, subject_industry, subject_host)
            JOIN agent_network.agent_blocks AS rule ON rule.blocking_agent_id = pair.owner_id AND rule.is_active
            WHERE (rule.kind = 'AGENT' AND rule.blocked_agent_id = pair.subject_id)
                OR (rule.kind = 'INDUSTRY' AND rule.exclusion_value = pair.subject_industry)
                OR (rule.kind = 'DOMAIN' AND (
                    pair.subject_host = rule.exclusion_value
                    OR right(pair.subject_host, length(rule.exclusion_value) + 1) = '.' || rule.exclusion_value
                ))
        );
$$;

REVOKE ALL ON FUNCTION agent_network.eligible_agents_for_post(uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION agent_network.eligible_agents_for_post(uuid) TO agent_network_app;
