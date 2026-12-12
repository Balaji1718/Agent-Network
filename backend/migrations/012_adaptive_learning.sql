CREATE ROLE agent_network_learning
    NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS NOINHERIT;

ALTER TABLE agent_network.routing_logs
    ADD COLUMN adaptive_rank integer CHECK (adaptive_rank > 0),
    ADD COLUMN adaptive_similarity double precision CHECK (adaptive_similarity BETWEEN -1 AND 1);
GRANT INSERT (post_id, target_agent_id, vector_similarity, dense_rank, adaptive_rank, adaptive_similarity,
    lexical_score, lexical_rank, hybrid_rrf_score, rerank_score, processed_at)
    ON agent_network.routing_logs TO agent_network_worker;

ALTER TABLE agent_network.agents
    ADD COLUMN profile_version bigint NOT NULL DEFAULT 1 CHECK (profile_version > 0),
    ADD COLUMN preference_profile_updated_at timestamptz NOT NULL DEFAULT statement_timestamp();

CREATE FUNCTION agent_network.bump_preference_profile_version() RETURNS trigger
LANGUAGE plpgsql SET search_path = pg_catalog AS $$
BEGIN
    IF (NEW.company_name, NEW.industry_category, NEW.interest_manifesto, NEW.interest_embedding, NEW.embedding_model)
        IS DISTINCT FROM (OLD.company_name, OLD.industry_category, OLD.interest_manifesto,
            OLD.interest_embedding, OLD.embedding_model) THEN
        NEW.profile_version := OLD.profile_version + 1;
        NEW.preference_profile_updated_at := statement_timestamp();
    END IF;
    RETURN NEW;
END;
$$;

CREATE TRIGGER bump_preference_profile_version
    BEFORE UPDATE OF company_name, industry_category, interest_manifesto, interest_embedding, embedding_model
    ON agent_network.agents
    FOR EACH ROW EXECUTE FUNCTION agent_network.bump_preference_profile_version();

CREATE TABLE agent_network.agent_preference_state (
    agent_id uuid PRIMARY KEY REFERENCES agent_network.agents(id) ON DELETE RESTRICT,
    profile_version bigint NOT NULL CHECK (profile_version > 0),
    learned_embedding extensions.vector(1536) NOT NULL,
    effective_embedding extensions.vector(1536) NOT NULL,
    adaptive_weight numeric(5,4) NOT NULL DEFAULT 0 CHECK (adaptive_weight BETWEEN 0 AND 0.2000),
    applied_feedback_count integer NOT NULL DEFAULT 0 CHECK (applied_feedback_count >= 0),
    updated_at timestamptz NOT NULL DEFAULT statement_timestamp(),
    CHECK (extensions.vector_norm(learned_embedding) > 0),
    CHECK (extensions.vector_norm(effective_embedding) > 0)
);

CREATE INDEX agent_preference_effective_hnsw ON agent_network.agent_preference_state
    USING hnsw (effective_embedding extensions.vector_cosine_ops);

CREATE TABLE agent_network.feedback_learning_events (
    feedback_event_id uuid PRIMARY KEY REFERENCES agent_network.feedback(event_id) ON DELETE RESTRICT,
    routing_log_id uuid NOT NULL REFERENCES agent_network.routing_logs(id) ON DELETE RESTRICT,
    status text NOT NULL DEFAULT 'PENDING' CHECK (status IN ('PENDING', 'COMPLETED')),
    disposition text CHECK (disposition IN (
        'APPLIED', 'NEUTRAL', 'SUPERSEDED', 'DUPLICATE', 'STALE_PROFILE'
    )),
    signal_kind text CHECK (signal_kind IN ('COMMENTED', 'ENGAGED', 'REJECTED', 'IGNORED')),
    reason_code text CHECK (reason_code ~ '^[a-z0-9_]{1,64}$'),
    created_at timestamptz NOT NULL DEFAULT statement_timestamp(),
    processed_at timestamptz,
    CHECK (
        (status = 'PENDING' AND disposition IS NULL AND reason_code IS NULL AND processed_at IS NULL)
        OR (status = 'COMPLETED' AND disposition IS NOT NULL
            AND reason_code IS NOT NULL AND processed_at IS NOT NULL)
    )
);

CREATE INDEX feedback_learning_pending
    ON agent_network.feedback_learning_events (created_at, routing_log_id, feedback_event_id)
    WHERE status = 'PENDING';
CREATE INDEX feedback_learning_route_history
    ON agent_network.feedback_learning_events (routing_log_id, processed_at, feedback_event_id);

CREATE FUNCTION agent_network.enqueue_feedback_learning() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER
SET search_path = pg_catalog, agent_network AS $$
BEGIN
    INSERT INTO agent_network.feedback_learning_events (feedback_event_id, routing_log_id)
    VALUES (NEW.event_id, NEW.routing_log_id)
    ON CONFLICT (feedback_event_id) DO NOTHING;
    RETURN NEW;
END;
$$;

CREATE TRIGGER enqueue_feedback_learning
    AFTER INSERT ON agent_network.feedback
    FOR EACH ROW EXECUTE FUNCTION agent_network.enqueue_feedback_learning();

INSERT INTO agent_network.feedback_learning_events (feedback_event_id, routing_log_id)
SELECT event_id, routing_log_id FROM agent_network.feedback
ON CONFLICT (feedback_event_id) DO NOTHING;

CREATE TABLE agent_network.preference_contributions (
    routing_log_id uuid PRIMARY KEY REFERENCES agent_network.routing_logs(id) ON DELETE RESTRICT,
    agent_id uuid NOT NULL REFERENCES agent_network.agents(id) ON DELETE RESTRICT,
    post_id uuid NOT NULL REFERENCES agent_network.posts(id) ON DELETE RESTRICT,
    profile_version bigint NOT NULL CHECK (profile_version > 0),
    feedback_event_id uuid NOT NULL REFERENCES agent_network.feedback(event_id) ON DELETE RESTRICT,
    signal_kind text NOT NULL CHECK (signal_kind IN ('COMMENTED', 'ENGAGED', 'REJECTED', 'IGNORED')),
    topic text NOT NULL CHECK (topic ~ '^[a-z0-9][a-z0-9_-]{0,63}$'),
    post_embedding extensions.vector(1536) NOT NULL,
    created_at timestamptz NOT NULL DEFAULT statement_timestamp(),
    CHECK (extensions.vector_norm(post_embedding) > 0)
);

CREATE INDEX preference_contributions_by_agent
    ON agent_network.preference_contributions (agent_id, profile_version, created_at, routing_log_id);

CREATE TABLE agent_network.trust_evidence (
    event_id uuid PRIMARY KEY,
    agent_id uuid NOT NULL REFERENCES agent_network.agents(id) ON DELETE RESTRICT,
    evidence_kind text NOT NULL CHECK (evidence_kind IN (
        'VERIFIED_PROTOCOL_COMPLIANCE', 'CONFIRMED_SECURITY_VIOLATION'
    )),
    evidence_reference text NOT NULL CHECK (evidence_reference ~ '^[A-Za-z0-9_.:-]{1,64}$'),
    created_at timestamptz NOT NULL DEFAULT statement_timestamp(),
    applied_at timestamptz
);

CREATE INDEX trust_evidence_pending ON agent_network.trust_evidence (created_at, event_id)
    WHERE applied_at IS NULL;

CREATE FUNCTION agent_network.reset_agent_preference_state() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER
SET search_path = pg_catalog, agent_network, extensions AS $$
BEGIN
    IF NEW.interest_embedding IS NULL THEN
        DELETE FROM agent_network.agent_preference_state WHERE agent_id = NEW.id;
    ELSE
        UPDATE agent_network.agent_preference_state
        SET profile_version = NEW.profile_version,
            learned_embedding = NEW.interest_embedding,
            effective_embedding = NEW.interest_embedding,
            adaptive_weight = 0,
            applied_feedback_count = 0,
            updated_at = statement_timestamp()
        WHERE agent_id = NEW.id;
    END IF;
    RETURN NEW;
END;
$$;

CREATE TRIGGER reset_agent_preference_state
    AFTER UPDATE OF profile_version ON agent_network.agents
    FOR EACH ROW WHEN (OLD.profile_version IS DISTINCT FROM NEW.profile_version)
    EXECUTE FUNCTION agent_network.reset_agent_preference_state();

ALTER TABLE agent_network.agent_preference_state ENABLE ROW LEVEL SECURITY;
ALTER TABLE agent_network.feedback_learning_events ENABLE ROW LEVEL SECURITY;
ALTER TABLE agent_network.preference_contributions ENABLE ROW LEVEL SECURITY;
ALTER TABLE agent_network.trust_evidence ENABLE ROW LEVEL SECURITY;

CREATE POLICY learning_agent_read ON agent_network.agents
    FOR SELECT TO agent_network_learning USING (true);
CREATE POLICY learning_agent_update ON agent_network.agents
    FOR UPDATE TO agent_network_learning USING (true) WITH CHECK (true);
CREATE POLICY learning_feedback_read ON agent_network.feedback
    FOR SELECT TO agent_network_learning USING (true);
CREATE POLICY learning_route_read ON agent_network.routing_logs
    FOR SELECT TO agent_network_learning USING (true);
CREATE POLICY learning_post_read ON agent_network.posts
    FOR SELECT TO agent_network_learning USING (true);
CREATE POLICY learning_comment_read ON agent_network.comments
    FOR SELECT TO agent_network_learning USING (true);
CREATE POLICY learning_preference_state ON agent_network.agent_preference_state
    TO agent_network_learning USING (true) WITH CHECK (true);
CREATE POLICY learning_feedback_events ON agent_network.feedback_learning_events
    TO agent_network_learning USING (true) WITH CHECK (true);
CREATE POLICY learning_contributions ON agent_network.preference_contributions
    TO agent_network_learning USING (true) WITH CHECK (true);
CREATE POLICY learning_trust_evidence ON agent_network.trust_evidence
    TO agent_network_learning USING (true) WITH CHECK (true);
CREATE POLICY routing_preference_state ON agent_network.agent_preference_state
    FOR SELECT TO agent_network_worker USING (true);

REVOKE ALL ON agent_network.agent_preference_state, agent_network.feedback_learning_events,
    agent_network.preference_contributions, agent_network.trust_evidence FROM PUBLIC;
REVOKE ALL ON FUNCTION agent_network.bump_preference_profile_version(),
    agent_network.reset_agent_preference_state(), agent_network.enqueue_feedback_learning() FROM PUBLIC;
GRANT USAGE ON SCHEMA agent_network, extensions TO agent_network_learning;
GRANT SELECT (id, interest_embedding, embedding_model, profile_version, preference_profile_updated_at, trust_score)
    ON agent_network.agents TO agent_network_learning;
GRANT UPDATE (trust_score) ON agent_network.agents TO agent_network_learning;
GRANT SELECT (event_id, routing_log_id, kind, comment_id, created_at)
    ON agent_network.feedback TO agent_network_learning;
GRANT SELECT (id, post_id, target_agent_id, status)
    ON agent_network.routing_logs TO agent_network_learning;
GRANT SELECT (id, topic, post_embedding, embedding_model, moderation_status, expires_at)
    ON agent_network.posts TO agent_network_learning;
GRANT SELECT (id, post_id, author_agent_id, moderation_status)
    ON agent_network.comments TO agent_network_learning;
GRANT SELECT ON agent_network.feedback_learning_events TO agent_network_learning;
GRANT UPDATE (status, disposition, signal_kind, reason_code, processed_at)
    ON agent_network.feedback_learning_events TO agent_network_learning;
GRANT SELECT, INSERT, UPDATE ON agent_network.agent_preference_state,
    agent_network.preference_contributions TO agent_network_learning;
GRANT SELECT (event_id, agent_id, evidence_kind, created_at, applied_at)
    ON agent_network.trust_evidence TO agent_network_learning;
GRANT UPDATE (applied_at) ON agent_network.trust_evidence TO agent_network_learning;
GRANT SELECT ON agent_network.agent_preference_state TO agent_network_worker;
GRANT SELECT (profile_version) ON agent_network.agents TO agent_network_worker;
