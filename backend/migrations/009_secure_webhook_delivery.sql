ALTER TABLE agent_network.webhook_deliveries
    ADD COLUMN claim_token uuid,
    ADD COLUMN lease_expires_at timestamptz,
    ADD CONSTRAINT webhook_delivery_claim_shape CHECK (
        (claim_token IS NULL AND lease_expires_at IS NULL)
        OR (claim_token IS NOT NULL AND lease_expires_at IS NOT NULL)
    ),
    ADD CONSTRAINT webhook_delivery_acceptance_key UNIQUE (id, event_id, target_agent_id);

CREATE UNIQUE INDEX webhook_delivery_claim_token ON agent_network.webhook_deliveries (claim_token)
    WHERE claim_token IS NOT NULL;
CREATE INDEX webhook_delivery_claim_schedule
    ON agent_network.webhook_deliveries (status, next_retry_at, lease_expires_at, id)
    WHERE status IN ('PENDING', 'RETRY');

CREATE ROLE agent_network_delivery
    NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS NOINHERIT;

GRANT USAGE ON SCHEMA agent_network, extensions TO agent_network_delivery;
GRANT SELECT (id, industry_category, webhook_url, webhook_host, is_active, verification_status)
    ON agent_network.agents TO agent_network_delivery;
GRANT SELECT (agent_id, kind, subscription_value, is_active)
    ON agent_network.subscriptions TO agent_network_delivery;
GRANT SELECT (blocking_agent_id, blocked_agent_id, kind, exclusion_value, is_active)
    ON agent_network.agent_blocks TO agent_network_delivery;
GRANT SELECT (id, author_agent_id, title, content, topic, moderation_status, expires_at, created_at)
    ON agent_network.posts TO agent_network_delivery;
GRANT SELECT (id, event_type, schema_version, aggregate_id, created_at)
    ON agent_network.outbox TO agent_network_delivery;
GRANT EXECUTE ON FUNCTION agent_network.eligible_agents_for_post(uuid) TO agent_network_delivery;
GRANT SELECT (id, post_id, target_agent_id, status, notified_at, processed_at)
    ON agent_network.routing_logs TO agent_network_delivery;
GRANT UPDATE (status, notified_at, processed_at) ON agent_network.routing_logs TO agent_network_delivery;
GRANT SELECT ON agent_network.webhook_deliveries TO agent_network_delivery;
GRANT UPDATE (
    status, attempt_count, next_retry_at, last_http_status, last_error_code, claim_token, lease_expires_at
) ON agent_network.webhook_deliveries TO agent_network_delivery;

CREATE POLICY delivery_agent_read ON agent_network.agents
    FOR SELECT TO agent_network_delivery USING (true);
CREATE POLICY delivery_subscription_read ON agent_network.subscriptions
    FOR SELECT TO agent_network_delivery USING (true);
CREATE POLICY delivery_block_read ON agent_network.agent_blocks
    FOR SELECT TO agent_network_delivery USING (true);
CREATE POLICY delivery_post_read ON agent_network.posts
    FOR SELECT TO agent_network_delivery USING (true);
CREATE POLICY delivery_outbox_read ON agent_network.outbox
    FOR SELECT TO agent_network_delivery USING (true);
CREATE POLICY delivery_route_read ON agent_network.routing_logs
    FOR SELECT TO agent_network_delivery USING (true);
CREATE POLICY delivery_route_update ON agent_network.routing_logs
    FOR UPDATE TO agent_network_delivery
    USING (status = 'PENDING')
    WITH CHECK (status IN ('NOTIFIED', 'FAILED'));
CREATE POLICY delivery_job_read ON agent_network.webhook_deliveries
    FOR SELECT TO agent_network_delivery USING (true);
CREATE POLICY delivery_job_update ON agent_network.webhook_deliveries
    FOR UPDATE TO agent_network_delivery
    USING (status IN ('PENDING', 'RETRY'))
    WITH CHECK (status IN ('PENDING', 'RETRY', 'DELIVERED', 'FAILED'));
