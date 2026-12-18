-- Reviews are private. Public history is constructed only from owner-approved publications.
create table platforma_skill_proposals (
    id uuid primary key,
    skill_id text not null,
    base_hash text not null,
    base_version text not null,
    author_subject text not null,
    author_label text not null,
    kind text not null check (kind in ('idea','edit','restore')),
    summary text not null check (length(summary) between 4 and 1200),
    instruction text not null check (octet_length(instruction) between 1 and 131072),
    status text not null default 'pending' check (status in ('pending','published','declined','withdrawn')),
    submitted_at timestamptz not null default now(),
    decided_at timestamptz,
    decision_by text,
    decision_label text,
    decision_note text
);
create index skill_proposals_by_skill on platforma_skill_proposals(skill_id,status,submitted_at desc);
create index skill_proposals_by_author on platforma_skill_proposals(author_subject,submitted_at desc);
create unique index skill_proposals_one_pending on platforma_skill_proposals(skill_id,author_subject) where status='pending';

create table platforma_skill_editions (
    id bigint generated always as identity primary key,
    proposal_id uuid not null unique references platforma_skill_proposals(id),
    skill_id text not null,
    base_version text not null,
    version text not null,
    -- For bundled material, never overlay another release's package.
    bundle_hash text,
    prior_text text not null,
    instruction text not null,
    entry_hash text not null,
    published_at timestamptz not null default now(),
    unique(skill_id,version)
);
create index skill_editions_latest on platforma_skill_editions(skill_id,id desc);

create table platforma_skill_forks (
    skill_id text primary key references platforma_skill_workflows(skill_id) on delete cascade,
    source_id text not null,
    source_version text not null,
    source_hash text not null
);

create table platforma_skill_ratings (
    skill_id text not null,
    base_hash text not null,
    actor_subject text not null,
    score smallint not null check(score between 1 and 5),
    updated_at timestamptz not null default now(),
    primary key(skill_id,base_hash,actor_subject)
);
