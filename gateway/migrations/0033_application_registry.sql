-- Separate from factory_projects. No imports, changes to access grants or credentials.
CREATE TABLE registry_projects (
    id uuid PRIMARY KEY,
    portal text NOT NULL,
    author_subject text NOT NULL,
    author_name text NOT NULL,
    owner_subject text NOT NULL,
    owner_name text NOT NULL,
    offered_to text,
    creation_nonce uuid NOT NULL,
    revision integer NOT NULL CHECK (revision > 0),
    title text NOT NULL,
    purpose text NOT NULL,
    version text NOT NULL,
    stage text NOT NULL CHECK (stage IN ('idea','draft','building','testing','ready','live','paused','archive')),
    origin text NOT NULL CHECK (origin IN ('platform','independent','unknown')),
    proposed_id text,
    linked_id text,
    updated_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (portal, author_subject, creation_nonce),
    UNIQUE (portal, linked_id),
    CHECK (linked_id IS NULL OR (proposed_id IS NOT NULL AND linked_id = proposed_id))
);
CREATE INDEX registry_by_owner ON registry_projects (portal, owner_subject, updated_at DESC);
CREATE INDEX registry_invitations ON registry_projects (portal, offered_to) WHERE offered_to IS NOT NULL;

CREATE TABLE registry_revisions (
    project_id uuid NOT NULL REFERENCES registry_projects (id),
    revision integer NOT NULL,
    action text NOT NULL,
    actor_subject text NOT NULL,
    actor_name text NOT NULL,
    snapshot jsonb NOT NULL,
    recorded_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (project_id, revision)
);

-- Only selected metadata, no raw API payloads. An incomplete read never supersedes a good one.
CREATE TABLE registry_observations (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    portal text NOT NULL,
    observed_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    source text NOT NULL DEFAULT 'vibecode:mine+shared',
    outcome text NOT NULL,
    items jsonb,
    CHECK ((outcome = 'ok') = (items IS NOT NULL))
);
CREATE INDEX registry_latest ON registry_observations (portal, id DESC);
