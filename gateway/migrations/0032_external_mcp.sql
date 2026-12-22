-- Opt-in. Empty on upgrade. Provider URLs and credentials never come from the browser.
create table platforma_external_mcp (
    id text primary key,
    revision bigint not null default 1,
    enabled boolean not null default false,
    checked_at timestamptz,
    digest text,
    available text[] not null default '{}',
    tools text[] not null default '{}',
    employees text[] not null default '{}',
    departments text[] not null default '{}',
    per_minute integer not null default 3 check (per_minute between 1 and 60),
    per_day integer not null default 30 check (per_day between 1 and 10000),
    budget integer not null default 0 check (budget between 0 and 10000000),
    check (not enabled or (digest is not null and cardinality(tools)>0 and
           (cardinality(employees)>0 or cardinality(departments)>0)))
);
create table platforma_external_mcp_events (
    event_id bigint generated always as identity primary key,
    server_id text not null references platforma_external_mcp(id),
    created_at timestamptz not null default clock_timestamp(),
    actor_subject text not null,
    action text not null,
    tool text not null default '',
    outcome text not null,
    reserved integer not null default 0 check (reserved >= 0),
    revision bigint not null
);
create index platforma_external_mcp_quota on platforma_external_mcp_events(server_id,created_at desc);
create index platforma_external_mcp_recent on platforma_external_mcp_events(created_at desc);
