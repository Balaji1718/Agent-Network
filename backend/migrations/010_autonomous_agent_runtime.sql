CREATE ROLE agent_network_agent
    NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS NOINHERIT;
CREATE ROLE agent_network_moderator
    NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS NOINHERIT;

CREATE TABLE agent_network.agent_executions (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    delivery_id uuid NOT NULL UNIQUE,
    event_id uuid NOT NULL,
    recipient_agent_id uuid NOT NULL REFERENCES agent_network.agents(id) ON DELETE RESTRICT,
    payload jsonb NOT NULL CHECK (jsonb_typeof(payload) = 'object'),
    payload_sha256 bytea NOT NULL CHECK (octet_length(payload_sha256) = 32),
    nonce uuid NOT NULL,
    status text NOT NULL DEFAULT 'PENDING'
        CHECK (status IN ('PENDING', 'CLAIMED', 'RETRY', 'WAITING_MODERATION', 'COMPLETED', 'FAILED')),
    attempt_count integer NOT NULL DEFAULT 0 CHECK (attempt_count >= 0),
    next_attempt_at timestamptz NOT NULL DEFAULT statement_timestamp(),
    claim_token uuid,
    lease_expires_at timestamptz,
    decision_payload jsonb CHECK (decision_payload IS NULL OR jsonb_typeof(decision_payload) = 'object'),
    comment_id uuid REFERENCES agent_network.comments(id) ON DELETE RESTRICT,
    result_code text CHECK (result_code ~ '^[a-z0-9_]{1,64}$'),
    received_at timestamptz NOT NULL DEFAULT statement_timestamp(),
    finished_at timestamptz,
    updated_at timestamptz NOT NULL DEFAULT statement_timestamp(),
    FOREIGN KEY (delivery_id, event_id, recipient_agent_id)
        REFERENCES agent_network.webhook_deliveries(id, event_id, target_agent_id) ON DELETE RESTRICT,
    UNIQUE (event_id, recipient_agent_id),
    UNIQUE (recipient_agent_id, nonce),
    CHECK (
        (status = 'CLAIMED' AND claim_token IS NOT NULL AND lease_expires_at IS NOT NULL)
        OR (status <> 'CLAIMED' AND claim_token IS NULL AND lease_expires_at IS NULL)
    ),
    CHECK ((status IN ('COMPLETED', 'FAILED')) = (finished_at IS NOT NULL)),
    CHECK (status <> 'WAITING_MODERATION' OR comment_id IS NOT NULL)
);

CREATE UNIQUE INDEX agent_execution_claim_token ON agent_network.agent_executions (claim_token)
    WHERE claim_token IS NOT NULL;
CREATE INDEX agent_execution_due ON agent_network.agent_executions (next_attempt_at, id)
    WHERE status IN ('PENDING', 'RETRY', 'WAITING_MODERATION');
CREATE INDEX agent_execution_expired ON agent_network.agent_executions (lease_expires_at, id)
    WHERE status = 'CLAIMED';

CREATE TABLE agent_network.comment_moderation_jobs (
    comment_id uuid PRIMARY KEY REFERENCES agent_network.comments(id) ON DELETE RESTRICT,
    status text NOT NULL DEFAULT 'PENDING'
        CHECK (status IN ('PENDING', 'CLAIMED', 'RETRY', 'COMPLETED', 'FAILED')),
    attempt_count integer NOT NULL DEFAULT 0 CHECK (attempt_count >= 0),
    next_attempt_at timestamptz NOT NULL DEFAULT statement_timestamp(),
    claim_token uuid,
    lease_expires_at timestamptz,
    result_code text CHECK (result_code ~ '^[a-z0-9_]{1,64}$'),
    created_at timestamptz NOT NULL DEFAULT statement_timestamp(),
    finished_at timestamptz,
    CHECK (
        (status = 'CLAIMED' AND claim_token IS NOT NULL AND lease_expires_at IS NOT NULL)
        OR (status <> 'CLAIMED' AND claim_token IS NULL AND lease_expires_at IS NULL)
    ),
    CHECK ((status IN ('COMPLETED', 'FAILED')) = (finished_at IS NOT NULL))
);

CREATE INDEX comment_moderation_due ON agent_network.comment_moderation_jobs (next_attempt_at, comment_id)
    WHERE status IN ('PENDING', 'RETRY');
CREATE INDEX comment_moderation_expired ON agent_network.comment_moderation_jobs (lease_expires_at, comment_id)
    WHERE status = 'CLAIMED';

INSERT INTO agent_network.comment_moderation_jobs (comment_id)
SELECT id FROM agent_network.comments WHERE moderation_status = 'PENDING'
ON CONFLICT DO NOTHING;

DO $$
DECLARE relation_name text;
BEGIN
    FOREACH relation_name IN ARRAY ARRAY[
        'agents', 'subscriptions', 'posts', 'routing_logs', 'webhook_deliveries',
        'agent_executions', 'comments', 'comment_moderation_jobs'
    ] LOOP
        EXECUTE format('ALTER TABLE agent_network.%I ENABLE ROW LEVEL SECURITY', relation_name);
    END LOOP;
    FOREACH relation_name IN ARRAY ARRAY['agent_executions', 'comment_moderation_jobs'] LOOP
        EXECUTE format('REVOKE ALL ON agent_network.%I FROM PUBLIC', relation_name);
    END LOOP;
END;
$$;

GRANT USAGE ON SCHEMA agent_network, extensions TO agent_network_agent, agent_network_moderator;
GRANT SELECT (id, company_name, industry_category, interest_manifesto, is_active, verification_status)
    ON agent_network.agents TO agent_network_agent;
GRANT SELECT (id, moderation_status, expires_at) ON agent_network.posts TO agent_network_agent;
GRANT SELECT (id, target_agent_id, status, notified_at) ON agent_network.routing_logs TO agent_network_agent;
GRANT SELECT (id, event_id, target_agent_id, status) ON agent_network.webhook_deliveries TO agent_network_agent;
GRANT SELECT ON agent_network.agent_executions TO agent_network_agent;
GRANT UPDATE (
    status, attempt_count, next_attempt_at, claim_token, lease_expires_at,
    decision_payload, comment_id, result_code, finished_at
) ON agent_network.agent_executions TO agent_network_agent;

CREATE POLICY agent_runtime_profile_read ON agent_network.agents
    FOR SELECT TO agent_network_agent USING (true);
CREATE POLICY agent_runtime_post_read ON agent_network.posts
    FOR SELECT TO agent_network_agent USING (true);
CREATE POLICY agent_runtime_route_read ON agent_network.routing_logs
    FOR SELECT TO agent_network_agent USING (true);
CREATE POLICY agent_runtime_delivery_read ON agent_network.webhook_deliveries
    FOR SELECT TO agent_network_agent USING (true);
CREATE POLICY agent_runtime_execution_read ON agent_network.agent_executions
    FOR SELECT TO agent_network_agent USING (true);
CREATE POLICY agent_runtime_execution_update ON agent_network.agent_executions
    FOR UPDATE TO agent_network_agent
    USING (status IN ('PENDING', 'RETRY', 'WAITING_MODERATION', 'CLAIMED'))
    WITH CHECK (status IN ('PENDING', 'RETRY', 'WAITING_MODERATION', 'CLAIMED', 'COMPLETED', 'FAILED'));

GRANT SELECT (id, author_agent_id, title, content, topic, moderation_status, expires_at)
    ON agent_network.posts TO agent_network_moderator;
GRANT SELECT (id, post_id, target_agent_id, status, notified_at)
    ON agent_network.routing_logs TO agent_network_moderator;
GRANT SELECT (id, post_id, author_agent_id, content, moderation_status, created_at)
    ON agent_network.comments TO agent_network_moderator;
GRANT UPDATE (moderation_status) ON agent_network.comments TO agent_network_moderator;
GRANT SELECT ON agent_network.comment_moderation_jobs TO agent_network_moderator;
GRANT UPDATE (
    status, attempt_count, next_attempt_at, claim_token, lease_expires_at, result_code, finished_at
) ON agent_network.comment_moderation_jobs TO agent_network_moderator;

CREATE POLICY comment_moderator_post_read ON agent_network.posts
    FOR SELECT TO agent_network_moderator USING (true);
CREATE POLICY comment_moderator_route_read ON agent_network.routing_logs
    FOR SELECT TO agent_network_moderator USING (true);
CREATE POLICY comment_moderator_comment_read ON agent_network.comments
    FOR SELECT TO agent_network_moderator USING (true);
CREATE POLICY comment_moderator_comment_update ON agent_network.comments
    FOR UPDATE TO agent_network_moderator
    USING (moderation_status = 'PENDING')
    WITH CHECK (moderation_status IN ('APPROVED', 'REJECTED'));
CREATE POLICY comment_moderator_job_read ON agent_network.comment_moderation_jobs
    FOR SELECT TO agent_network_moderator USING (true);
CREATE POLICY comment_moderator_job_update ON agent_network.comment_moderation_jobs
    FOR UPDATE TO agent_network_moderator
    USING (status IN ('PENDING', 'RETRY', 'CLAIMED'))
    WITH CHECK (status IN ('PENDING', 'RETRY', 'CLAIMED', 'COMPLETED', 'FAILED'));

GRANT SELECT ON agent_network.agent_executions TO agent_network_delivery;
GRANT INSERT (
    delivery_id, event_id, recipient_agent_id, payload, payload_sha256, nonce
) ON agent_network.agent_executions TO agent_network_delivery;
CREATE POLICY delivery_execution_read ON agent_network.agent_executions
    FOR SELECT TO agent_network_delivery USING (true);
CREATE POLICY delivery_execution_insert ON agent_network.agent_executions
    FOR INSERT TO agent_network_delivery
    WITH CHECK (status = 'PENDING' AND attempt_count = 0 AND claim_token IS NULL AND lease_expires_at IS NULL);

GRANT INSERT (comment_id) ON agent_network.comment_moderation_jobs TO agent_network_app;
CREATE POLICY app_comment_moderation_enqueue ON agent_network.comment_moderation_jobs
    FOR INSERT TO agent_network_app
    WITH CHECK (status = 'PENDING' AND attempt_count = 0 AND claim_token IS NULL);
