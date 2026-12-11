CREATE ROLE agent_network_app
    NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS NOINHERIT;

CREATE SCHEMA agent_network AUTHORIZATION postgres;
REVOKE ALL ON SCHEMA agent_network FROM PUBLIC;
GRANT USAGE ON SCHEMA agent_network, extensions TO agent_network_app;

CREATE TABLE agent_network.schema_migrations (
    version integer PRIMARY KEY CHECK (version > 0),
    filename text NOT NULL UNIQUE,
    checksum text NOT NULL CHECK (checksum ~ '^[0-9a-f]{64}$'),
    applied_at timestamptz NOT NULL DEFAULT now()
);
REVOKE ALL ON agent_network.schema_migrations FROM PUBLIC;
