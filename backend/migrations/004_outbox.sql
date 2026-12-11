CREATE TABLE agent_network.outbox (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    event_type text NOT NULL CHECK (event_type ~ '^[a-z][a-z0-9_]*(\.[a-z0-9_]+)+$'),
    aggregate_id uuid NOT NULL REFERENCES agent_network.posts(id) ON DELETE RESTRICT,
    payload jsonb NOT NULL CHECK (jsonb_typeof(payload) = 'object'),
    schema_version integer NOT NULL DEFAULT 1 CHECK (schema_version > 0),
    status text NOT NULL DEFAULT 'PENDING' CHECK (status IN ('PENDING', 'CLAIMED', 'PUBLISHED', 'FAILED')),
    attempt_count integer NOT NULL DEFAULT 0 CHECK (attempt_count >= 0),
    next_attempt_at timestamptz NOT NULL DEFAULT now(),
    claim_token uuid,
    lease_expires_at timestamptz,
    created_at timestamptz NOT NULL DEFAULT now(),
    published_at timestamptz,
    last_error_code text CHECK (last_error_code ~ '^[A-Za-z0-9_.-]{1,64}$'),
    CHECK (
        (status = 'CLAIMED' AND claim_token IS NOT NULL AND lease_expires_at IS NOT NULL)
        OR (status <> 'CLAIMED' AND claim_token IS NULL AND lease_expires_at IS NULL)
    ),
    CHECK ((status = 'PUBLISHED') = (published_at IS NOT NULL)),
    CHECK (published_at IS NULL OR published_at >= created_at),
    CHECK (event_type <> 'post.published' OR payload @> jsonb_build_object('post_id', aggregate_id))
);

CREATE UNIQUE INDEX outbox_one_post_publication ON agent_network.outbox (aggregate_id)
    WHERE event_type = 'post.published';
CREATE INDEX outbox_by_aggregate ON agent_network.outbox (aggregate_id);
CREATE INDEX outbox_pending_schedule ON agent_network.outbox (event_type, next_attempt_at, id) WHERE status = 'PENDING';
CREATE INDEX outbox_claim_expiry ON agent_network.outbox (event_type, lease_expires_at, id) WHERE status = 'CLAIMED';

CREATE FUNCTION agent_network.check_outbox_transition() RETURNS trigger
LANGUAGE plpgsql SET search_path = pg_catalog AS $$
BEGIN
    IF NEW.status = 'CLAIMED' THEN
        IF NEW.attempt_count = OLD.attempt_count + 1
            AND NEW.claim_token IS DISTINCT FROM OLD.claim_token
            AND NEW.lease_expires_at > statement_timestamp()
            AND (
                (OLD.status = 'PENDING' AND OLD.next_attempt_at <= statement_timestamp())
                OR (OLD.status = 'CLAIMED' AND OLD.lease_expires_at <= statement_timestamp())
            ) THEN
            RETURN NEW;
        END IF;
    ELSIF OLD.status = 'CLAIMED' AND OLD.lease_expires_at > statement_timestamp()
        AND NEW.status IN ('PENDING', 'PUBLISHED', 'FAILED')
        AND NEW.attempt_count = OLD.attempt_count THEN
        RETURN NEW;
    END IF;
    RAISE EXCEPTION 'Invalid outbox state transition' USING ERRCODE = '23514';
END;
$$;

CREATE TRIGGER outbox_transition BEFORE UPDATE ON agent_network.outbox
    FOR EACH ROW EXECUTE FUNCTION agent_network.check_outbox_transition();

ALTER TABLE agent_network.outbox ENABLE ROW LEVEL SECURITY;
CREATE POLICY app_access ON agent_network.outbox TO agent_network_app USING (true) WITH CHECK (true);
REVOKE ALL ON agent_network.outbox FROM PUBLIC;
REVOKE ALL ON FUNCTION agent_network.check_outbox_transition() FROM PUBLIC;
GRANT SELECT ON agent_network.outbox TO agent_network_app;
GRANT INSERT (id, event_type, aggregate_id, payload, schema_version) ON agent_network.outbox TO agent_network_app;
GRANT UPDATE (status, attempt_count, next_attempt_at, claim_token, lease_expires_at, published_at, last_error_code)
    ON agent_network.outbox TO agent_network_app;
