-- Only new, explicitly enabled invitations enter this outbox. No historical replay.
CREATE TABLE registry_author_notices (
    event_id bigint PRIMARY KEY REFERENCES registry_discovery_events(event_id),
    discovery_revision integer NOT NULL,
    status text NOT NULL DEFAULT 'queued'
        CHECK (status IN ('queued','sending','sent','cancelled','expired','rejected','unknown','limited')),
    attempts integer NOT NULL DEFAULT 0 CHECK (attempts BETWEEN 0 AND 3),
    ready_at timestamptz NOT NULL DEFAULT clock_timestamp() + interval '2 minutes',
    updated_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    message_id bigint CHECK (message_id > 0),
    CHECK ((status = 'sent') = (message_id IS NOT NULL))
);
CREATE INDEX registry_author_due ON registry_author_notices(ready_at, event_id)
    WHERE status = 'queued';
CREATE INDEX registry_author_active ON registry_author_notices(updated_at)
    WHERE status = 'sending';
