GRANT SELECT (id, routing_log_id, event_id, target_agent_id, status)
    ON agent_network.webhook_deliveries TO agent_network_agent;
GRANT SELECT (id, post_id, target_agent_id, status, notified_at)
    ON agent_network.routing_logs TO agent_network_agent;
