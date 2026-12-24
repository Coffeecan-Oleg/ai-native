-- Owner feedback belongs to a specific return event. No changes to published payloads.
create table platforma_skill_review_notes (
    event_id bigint primary key references platforma_skill_workflow_events(id) on delete cascade,
    note text not null check (length(btrim(note)) between 1 and 500)
);
