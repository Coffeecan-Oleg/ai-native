-- Existing favorites stay in assistant_skill_favorites. No prompts, queries or document contents.
create table platforma_skill_workspace (
    actor_subject text primary key,
    quick_ids text[] check (quick_ids is null or cardinality(quick_ids) = 3),
    recent_ids text[] not null default '{}' check (cardinality(recent_ids) <= 12)
);
