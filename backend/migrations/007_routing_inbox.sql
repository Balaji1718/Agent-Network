CREATE TABLE agent_network.routing_events (
    event_id uuid PRIMARY KEY REFERENCES agent_network.outbox(id) ON DELETE RESTRICT,
    stream_name text NOT NULL CHECK (stream_name ~ '^[a-zA-Z0-9:_-]{1,120}$'),
    status text NOT NULL DEFAULT 'PENDING' CHECK (status IN ('PENDING', 'CLAIMED', 'RETRY', 'COMPLETED', 'FAILED')),
    attempt_count integer NOT NULL DEFAULT 0 CHECK (attempt_count >= 0),
    next_attempt_at timestamptz NOT NULL DEFAULT statement_timestamp(),
    claim_token uuid,
    lease_expires_at timestamptz,
    result_code text CHECK (result_code ~ '^[a-z0-9_]{1,64}$'),
    received_at timestamptz NOT NULL DEFAULT statement_timestamp(),
    finished_at timestamptz,
    CHECK (
        (status = 'CLAIMED' AND claim_token IS NOT NULL AND lease_expires_at IS NOT NULL)
        OR (status <> 'CLAIMED' AND claim_token IS NULL AND lease_expires_at IS NULL)
    ),
    CHECK ((status IN ('COMPLETED', 'FAILED')) = (finished_at IS NOT NULL))
);

CREATE INDEX routing_events_due ON agent_network.routing_events (stream_name, next_attempt_at, event_id)
    WHERE status IN ('PENDING', 'RETRY');
CREATE INDEX routing_events_expired ON agent_network.routing_events (stream_name, lease_expires_at, event_id)
    WHERE status = 'CLAIMED';

CREATE TABLE agent_network.routing_stream_rejections (
    stream_name text NOT NULL CHECK (stream_name ~ '^[a-zA-Z0-9:_-]{1,120}$'),
    entry_id text NOT NULL CHECK (entry_id ~ '^[0-9]{1,20}-[0-9]{1,20}$'),
    reason text NOT NULL CHECK (reason IN ('invalid_envelope', 'unverified_event')),
    received_at timestamptz NOT NULL DEFAULT statement_timestamp(),
    PRIMARY KEY (stream_name, entry_id)
);

ALTER TABLE agent_network.routing_events ENABLE ROW LEVEL SECURITY;
ALTER TABLE agent_network.routing_stream_rejections ENABLE ROW LEVEL SECURITY;
REVOKE ALL ON agent_network.routing_events, agent_network.routing_stream_rejections FROM PUBLIC;
CREATE POLICY worker_events ON agent_network.routing_events TO agent_network_worker USING (true) WITH CHECK (true);
CREATE POLICY worker_rejections ON agent_network.routing_stream_rejections TO agent_network_worker USING (true) WITH CHECK (true);
GRANT SELECT ON agent_network.routing_events TO agent_network_worker;
GRANT INSERT (event_id, stream_name) ON agent_network.routing_events TO agent_network_worker;
GRANT UPDATE (status, attempt_count, next_attempt_at, claim_token, lease_expires_at, result_code, finished_at)
    ON agent_network.routing_events TO agent_network_worker;
GRANT INSERT (stream_name, entry_id, reason) ON agent_network.routing_stream_rejections TO agent_network_worker;
