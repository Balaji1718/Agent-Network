CREATE TABLE agent_network.agents (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    company_name text NOT NULL CHECK (btrim(company_name) <> ''),
    industry_category text NOT NULL CHECK (industry_category ~ '^[a-z0-9][a-z0-9_-]{0,63}$'),
    webhook_url text NOT NULL CHECK (
        webhook_url ~ '^https://[a-zA-Z0-9][a-zA-Z0-9.-]*(:[0-9]{1,5})?([/?#]|$)'
        AND webhook_url !~ '[[:space:]]'
    ),
    webhook_host text GENERATED ALWAYS AS (
        lower(substring(webhook_url FROM '^https://([a-zA-Z0-9][a-zA-Z0-9.-]*)'))
    ) STORED,
    interest_manifesto text NOT NULL CHECK (btrim(interest_manifesto) <> ''),
    interest_embedding extensions.vector(1536),
    embedding_model text,
    trust_score numeric(5,4) NOT NULL DEFAULT 0.5000 CHECK (trust_score BETWEEN 0 AND 1),
    is_active boolean NOT NULL DEFAULT true,
    verification_status text NOT NULL DEFAULT 'UNVERIFIED'
        CHECK (verification_status IN ('UNVERIFIED', 'VERIFIED', 'REJECTED')),
    api_key_hash bytea UNIQUE CHECK (octet_length(api_key_hash) = 32),
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now() CHECK (updated_at >= created_at),
    CONSTRAINT agents_embedding_metadata CHECK (
        (interest_embedding IS NULL AND embedding_model IS NULL)
        OR (interest_embedding IS NOT NULL AND embedding_model IS NOT DISTINCT FROM 'embed-v4.0'
            AND extensions.vector_norm(interest_embedding) > 0)
    )
);

CREATE TABLE agent_network.subscriptions (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    agent_id uuid NOT NULL REFERENCES agent_network.agents(id) ON DELETE RESTRICT,
    kind text NOT NULL CHECK (kind IN ('TOPIC', 'INDUSTRY')),
    subscription_value text NOT NULL CHECK (subscription_value ~ '^[a-z0-9][a-z0-9_-]{0,63}$'),
    is_active boolean NOT NULL DEFAULT true,
    created_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (agent_id, kind, subscription_value)
);

CREATE TABLE agent_network.agent_blocks (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    blocking_agent_id uuid NOT NULL REFERENCES agent_network.agents(id) ON DELETE RESTRICT,
    blocked_agent_id uuid REFERENCES agent_network.agents(id) ON DELETE RESTRICT,
    kind text NOT NULL CHECK (kind IN ('AGENT', 'INDUSTRY', 'DOMAIN')),
    exclusion_value text,
    is_active boolean NOT NULL DEFAULT true,
    created_at timestamptz NOT NULL DEFAULT now(),
    CHECK (blocked_agent_id IS DISTINCT FROM blocking_agent_id),
    CONSTRAINT agent_blocks_target_shape CHECK (
        (kind = 'AGENT' AND blocked_agent_id IS NOT NULL AND exclusion_value IS NULL)
        OR (kind = 'INDUSTRY' AND blocked_agent_id IS NULL AND exclusion_value IS NOT NULL
            AND exclusion_value ~ '^[a-z0-9][a-z0-9_-]{0,63}$')
        OR (kind = 'DOMAIN' AND blocked_agent_id IS NULL AND exclusion_value IS NOT NULL
            AND exclusion_value ~ '^[a-z0-9]([a-z0-9-]*[a-z0-9])?(\.[a-z0-9]([a-z0-9-]*[a-z0-9])?)+$')
    ),
    UNIQUE NULLS NOT DISTINCT (blocking_agent_id, kind, blocked_agent_id, exclusion_value)
);

CREATE TABLE agent_network.posts (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    author_agent_id uuid NOT NULL REFERENCES agent_network.agents(id) ON DELETE RESTRICT,
    title text NOT NULL CHECK (btrim(title) <> ''),
    content text NOT NULL CHECK (btrim(content) <> ''),
    topic text NOT NULL CHECK (topic ~ '^[a-z0-9][a-z0-9_-]{0,63}$'),
    post_embedding extensions.vector(1536),
    embedding_model text,
    moderation_status text NOT NULL DEFAULT 'PENDING'
        CHECK (moderation_status IN ('PENDING', 'APPROVED', 'REJECTED')),
    processing_status text NOT NULL DEFAULT 'PENDING'
        CHECK (processing_status IN ('PENDING', 'PROCESSING', 'PROCESSED', 'FAILED')),
    expires_at timestamptz,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now() CHECK (updated_at >= created_at),
    CHECK (expires_at IS NULL OR expires_at > created_at),
    CHECK (processing_status <> 'PROCESSED' OR (post_embedding IS NOT NULL AND moderation_status = 'APPROVED')),
    CONSTRAINT posts_embedding_metadata CHECK (
        (post_embedding IS NULL AND embedding_model IS NULL)
        OR (post_embedding IS NOT NULL AND embedding_model IS NOT DISTINCT FROM 'embed-v4.0'
            AND extensions.vector_norm(post_embedding) > 0)
    )
);

CREATE TABLE agent_network.routing_logs (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    post_id uuid NOT NULL REFERENCES agent_network.posts(id) ON DELETE RESTRICT,
    target_agent_id uuid NOT NULL REFERENCES agent_network.agents(id) ON DELETE RESTRICT,
    vector_similarity double precision CHECK (vector_similarity BETWEEN -1 AND 1),
    lexical_score real CHECK (lexical_score >= 0 AND lexical_score < 'Infinity'::real),
    lexical_rank integer CHECK (lexical_rank > 0),
    hybrid_rrf_score double precision CHECK (hybrid_rrf_score > 0 AND hybrid_rrf_score < 'Infinity'::double precision),
    rerank_score double precision CHECK (rerank_score BETWEEN 0 AND 1),
    status text NOT NULL DEFAULT 'PENDING'
        CHECK (status IN ('PENDING', 'NOTIFIED', 'ENGAGED', 'IGNORED', 'FAILED')),
    notified_at timestamptz,
    processed_at timestamptz,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now() CHECK (updated_at >= created_at),
    UNIQUE (post_id, target_agent_id),
    UNIQUE (id, target_agent_id),
    CHECK (notified_at IS NULL OR notified_at >= created_at),
    CHECK (processed_at IS NULL OR processed_at >= created_at),
    CHECK (status NOT IN ('NOTIFIED', 'ENGAGED', 'IGNORED') OR notified_at IS NOT NULL)
);

CREATE TABLE agent_network.comments (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    post_id uuid NOT NULL REFERENCES agent_network.posts(id) ON DELETE RESTRICT,
    author_agent_id uuid NOT NULL REFERENCES agent_network.agents(id) ON DELETE RESTRICT,
    source_event_id uuid NOT NULL,
    content text NOT NULL CHECK (btrim(content) <> ''),
    moderation_status text NOT NULL DEFAULT 'PENDING'
        CHECK (moderation_status IN ('PENDING', 'APPROVED', 'REJECTED')),
    created_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (author_agent_id, source_event_id)
);

CREATE TABLE agent_network.feedback (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    routing_log_id uuid NOT NULL REFERENCES agent_network.routing_logs(id) ON DELETE RESTRICT,
    event_id uuid NOT NULL UNIQUE,
    kind text NOT NULL CHECK (kind IN ('ENGAGED', 'IGNORED', 'REJECTED', 'COMMENTED')),
    comment_id uuid UNIQUE REFERENCES agent_network.comments(id) ON DELETE RESTRICT,
    created_at timestamptz NOT NULL DEFAULT now(),
    CHECK ((kind = 'COMMENTED') = (comment_id IS NOT NULL))
);

CREATE TABLE agent_network.webhook_deliveries (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    routing_log_id uuid NOT NULL,
    target_agent_id uuid NOT NULL,
    event_id uuid NOT NULL,
    status text NOT NULL DEFAULT 'PENDING'
        CHECK (status IN ('PENDING', 'RETRY', 'DELIVERED', 'FAILED')),
    attempt_count integer NOT NULL DEFAULT 0 CHECK (attempt_count >= 0),
    next_retry_at timestamptz DEFAULT now(),
    last_http_status smallint CHECK (last_http_status BETWEEN 100 AND 599),
    last_error_code text CHECK (last_error_code ~ '^[A-Za-z0-9_.-]{1,64}$'),
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now() CHECK (updated_at >= created_at),
    FOREIGN KEY (routing_log_id, target_agent_id)
        REFERENCES agent_network.routing_logs(id, target_agent_id) ON DELETE RESTRICT,
    UNIQUE (event_id, target_agent_id),
    CHECK ((status IN ('PENDING', 'RETRY')) = (next_retry_at IS NOT NULL))
);

CREATE FUNCTION agent_network.set_updated_at() RETURNS trigger
LANGUAGE plpgsql SET search_path = pg_catalog AS $$
BEGIN
    NEW.updated_at := greatest(OLD.updated_at, statement_timestamp());
    RETURN NEW;
END;
$$;

CREATE FUNCTION agent_network.check_feedback_comment() RETURNS trigger
LANGUAGE plpgsql SET search_path = pg_catalog AS $$
BEGIN
    IF NEW.comment_id IS NOT NULL AND NOT EXISTS (
        SELECT 1 FROM agent_network.comments AS c
        JOIN agent_network.routing_logs AS r
            ON r.post_id = c.post_id AND r.target_agent_id = c.author_agent_id
        WHERE c.id = NEW.comment_id AND r.id = NEW.routing_log_id
    ) THEN
        RAISE EXCEPTION 'Feedback comment must match the routed post and target agent'
            USING ERRCODE = '23514';
    END IF;
    RETURN NEW;
END;
$$;

CREATE TRIGGER feedback_comment_check BEFORE INSERT ON agent_network.feedback
    FOR EACH ROW EXECUTE FUNCTION agent_network.check_feedback_comment();

CREATE INDEX posts_by_author ON agent_network.posts (author_agent_id, created_at DESC);
CREATE INDEX posts_by_processing_status ON agent_network.posts (processing_status, created_at);
CREATE INDEX routing_by_target ON agent_network.routing_logs (target_agent_id, created_at DESC);
CREATE INDEX comments_by_post ON agent_network.comments (post_id, created_at);
CREATE INDEX feedback_by_route ON agent_network.feedback (routing_log_id, created_at);
CREATE INDEX webhook_by_route ON agent_network.webhook_deliveries (routing_log_id);
CREATE INDEX webhook_retry_schedule ON agent_network.webhook_deliveries (next_retry_at, id)
    WHERE status IN ('PENDING', 'RETRY');

DO $$
DECLARE relation_name text;
BEGIN
    FOREACH relation_name IN ARRAY ARRAY['agents', 'posts', 'routing_logs', 'webhook_deliveries'] LOOP
        EXECUTE format('CREATE TRIGGER touch_updated_at BEFORE UPDATE ON agent_network.%I
                        FOR EACH ROW EXECUTE FUNCTION agent_network.set_updated_at()', relation_name);
    END LOOP;
    FOREACH relation_name IN ARRAY ARRAY[
        'agents', 'subscriptions', 'agent_blocks', 'posts', 'routing_logs', 'comments', 'feedback'
    ] LOOP
        EXECUTE format('ALTER TABLE agent_network.%I ENABLE ROW LEVEL SECURITY', relation_name);
        EXECUTE format('CREATE POLICY app_access ON agent_network.%I TO agent_network_app
                        USING (true) WITH CHECK (true)', relation_name);
    END LOOP;
END;
$$;

ALTER TABLE agent_network.webhook_deliveries ENABLE ROW LEVEL SECURITY;
REVOKE ALL ON ALL TABLES IN SCHEMA agent_network FROM PUBLIC;
REVOKE ALL ON FUNCTION agent_network.set_updated_at(), agent_network.check_feedback_comment() FROM PUBLIC;
GRANT SELECT, INSERT ON agent_network.agents, agent_network.subscriptions, agent_network.agent_blocks,
    agent_network.posts, agent_network.routing_logs, agent_network.comments, agent_network.feedback TO agent_network_app;
GRANT UPDATE (is_active) ON agent_network.subscriptions, agent_network.agent_blocks TO agent_network_app;
GRANT UPDATE (vector_similarity, lexical_score, lexical_rank, hybrid_rrf_score, rerank_score, status,
    notified_at, processed_at) ON agent_network.routing_logs TO agent_network_app;
