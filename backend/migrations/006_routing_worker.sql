CREATE ROLE agent_network_worker
    NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS NOINHERIT;

GRANT USAGE ON SCHEMA agent_network, extensions TO agent_network_worker;
GRANT SELECT (id, company_name, industry_category, interest_manifesto, interest_embedding,
    interest_search, webhook_host, is_active, verification_status)
    ON agent_network.agents TO agent_network_worker;
GRANT SELECT ON agent_network.subscriptions, agent_network.agent_blocks,
    agent_network.posts, agent_network.outbox TO agent_network_worker;
GRANT EXECUTE ON FUNCTION agent_network.eligible_agents_for_post(uuid) TO agent_network_worker;
GRANT UPDATE (moderation_status, processing_status, post_embedding, embedding_model)
    ON agent_network.posts TO agent_network_worker;
GRANT UPDATE (status, attempt_count, next_attempt_at, claim_token, lease_expires_at,
    published_at, last_error_code) ON agent_network.outbox TO agent_network_worker;

ALTER TABLE agent_network.routing_logs ADD COLUMN dense_rank integer CHECK (dense_rank > 0);
GRANT SELECT (id, post_id, target_agent_id) ON agent_network.routing_logs TO agent_network_worker;
GRANT INSERT (post_id, target_agent_id, vector_similarity, dense_rank, lexical_score,
    lexical_rank, hybrid_rrf_score, rerank_score, processed_at)
    ON agent_network.routing_logs TO agent_network_worker;
GRANT INSERT (routing_log_id, target_agent_id, event_id)
    ON agent_network.webhook_deliveries TO agent_network_worker;

CREATE POLICY worker_agent_read ON agent_network.agents FOR SELECT TO agent_network_worker USING (true);
CREATE POLICY worker_subscription_read ON agent_network.subscriptions FOR SELECT TO agent_network_worker USING (true);
CREATE POLICY worker_block_read ON agent_network.agent_blocks FOR SELECT TO agent_network_worker USING (true);
CREATE POLICY worker_posts ON agent_network.posts TO agent_network_worker USING (true) WITH CHECK (true);
CREATE POLICY worker_outbox ON agent_network.outbox TO agent_network_worker USING (true) WITH CHECK (true);
CREATE POLICY worker_routes ON agent_network.routing_logs TO agent_network_worker USING (true)
    WITH CHECK (status = 'PENDING' AND notified_at IS NULL);
CREATE POLICY worker_delivery_insert ON agent_network.webhook_deliveries FOR INSERT TO agent_network_worker
    WITH CHECK (status = 'PENDING' AND attempt_count = 0 AND last_http_status IS NULL);
