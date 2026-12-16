CREATE TABLE gateway_oauth_registered_clients (
    lookup_key text PRIMARY KEY,
    metadata jsonb NOT NULL,
    expires_at timestamptz NOT NULL
);
CREATE INDEX gateway_oauth_registered_clients_expiry_idx
    ON gateway_oauth_registered_clients (expires_at);
