-- Metadata queue. A server or legacy reference is never a catalogue app ID.
CREATE TABLE registry_discoveries (
    id uuid PRIMARY KEY,
    portal text NOT NULL,
    kind text NOT NULL CHECK (kind IN ('app','server','legacy-app')),
    external_id text NOT NULL,
    title text NOT NULL,
    reported_owner text NOT NULL,
    server_id text,
    seen_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    first_seen timestamptz NOT NULL DEFAULT clock_timestamp(),
    visible boolean NOT NULL DEFAULT true,
    recipient text,
    dismissed boolean NOT NULL DEFAULT false,
    revision integer NOT NULL DEFAULT 1,
    project_id uuid REFERENCES registry_projects (id),
    UNIQUE (portal,kind,external_id),
    CHECK (recipient IS NULL OR (visible AND NOT dismissed AND project_id IS NULL))
);
CREATE INDEX registry_personal_requests ON registry_discoveries (portal,recipient) WHERE recipient IS NOT NULL;

CREATE TABLE registry_discovery_events (
    event_id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    discovery_id uuid NOT NULL REFERENCES registry_discoveries(id),
    action text NOT NULL,
    actor_subject text NOT NULL,
    recipient text,
    recorded_at timestamptz NOT NULL DEFAULT clock_timestamp()
);

CREATE TABLE registry_guide_inputs (
    project_id uuid PRIMARY KEY REFERENCES registry_projects(id),
    owner_subject text NOT NULL,
    project_revision integer NOT NULL,
    notes jsonb NOT NULL,
    updated_at timestamptz NOT NULL DEFAULT clock_timestamp()
);
