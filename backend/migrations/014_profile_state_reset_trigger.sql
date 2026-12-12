DROP TRIGGER reset_agent_preference_state ON agent_network.agents;

CREATE TRIGGER reset_agent_preference_state
    AFTER UPDATE ON agent_network.agents
    FOR EACH ROW WHEN (OLD.profile_version IS DISTINCT FROM NEW.profile_version)
    EXECUTE FUNCTION agent_network.reset_agent_preference_state();
