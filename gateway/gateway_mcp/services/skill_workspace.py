"""Employee workspace. Stable skill references only, scoped to a verified web identity."""
from gateway_mcp.services import corporate_access, employee_tasks, skill_library
from gateway_mcp.services.policy import has_scope

DEFAULTS = ('meeting-protocol', 'akmetron-contract-diff', 'akmetron-it-ticket')
BUNDLED = 'akmetron-corporate'


def require_employee(actor):
    if (not corporate_access.enabled() or actor is None or actor.tool_allowlist is not None
            or not has_scope(actor, 'skills:read')):
        raise PermissionError
    current = corporate_access.fresh_actor(actor.subject, ceiling=actor.scopes)
    if current.tool_allowlist is not None or not has_scope(current, 'skills:read'):
        raise PermissionError


def published(rows):
    return {r['name']: r for r in rows if r.get('publication_state', 'published') == 'published'}


def _pack(row):
    return skill_library.PACK if row['origin'] == 'uploaded' else BUNDLED


def read(actor, rows):
    require_employee(actor)
    visible = published(rows)
    with skill_library._db() as conn:
        saved = conn.execute('select quick_ids, recent_ids from platforma_skill_workspace where actor_subject=%s',
                             (actor.subject,)).fetchone() or {}
        favorites = conn.execute('select skill_pack, skill_id from assistant_skill_favorites where actor_subject=%s '
                                 'order by created_at desc, skill_id', (actor.subject,)).fetchall()
    choices = dict.fromkeys([*(saved.get('quick_ids') or []), *DEFAULTS, *employee_tasks.SCENARIOS])
    return {
        'quick': [k for k in choices if k in visible and employee_tasks.scenario_for(visible[k])][:3],
        'recent': [k for k in saved.get('recent_ids', []) if k in visible],
        'favorites': [f['skill_id'] for f in favorites if f['skill_id'] in visible
                      and f['skill_pack'] == _pack(visible[f['skill_id']])],
    }


def save(actor, rows, action, ids):
    require_employee(actor)
    size = {'quick': 3, 'reset': 0, 'favorite': 1, 'unfavorite': 1, 'recent': 1}
    if (not isinstance(action, str) or action not in size or not isinstance(ids, list)
            or len(ids) != size[action] or not all(isinstance(k, str) for k in ids) or len(set(ids)) != len(ids)):
        raise ValueError
    visible = published(rows)
    if any(k not in visible or (action == 'quick' and not employee_tasks.scenario_for(visible[k])) for k in ids):
        raise ValueError
    with skill_library._db() as conn:
        if action in ('favorite', 'unfavorite'):
            key = (actor.subject, _pack(visible[ids[0]]), ids[0])
            if action == 'favorite':
                conn.execute('insert into assistant_skill_favorites(actor_subject,skill_pack,skill_id) '
                             'values(%s,%s,%s) on conflict do nothing', key)
            else:
                conn.execute('delete from assistant_skill_favorites where actor_subject=%s and skill_pack=%s '
                             'and skill_id=%s', key)
        elif action == 'recent':
            # Update the locked row in PostgreSQL so two tabs cannot overwrite one another's lists.
            conn.execute("""insert into platforma_skill_workspace as w(actor_subject,recent_ids)
                            values(%s,%s::text[]) on conflict(actor_subject) do update set
                            recent_ids=(array_prepend(excluded.recent_ids[1],
                              array_remove(w.recent_ids,excluded.recent_ids[1])))[1:12]
                            where w.recent_ids[1] is distinct from excluded.recent_ids[1]""",
                         (actor.subject, ids))
        else:
            conn.execute("""insert into platforma_skill_workspace(actor_subject,quick_ids)
                            values(%s,%s::text[]) on conflict(actor_subject) do update
                            set quick_ids=excluded.quick_ids""", (actor.subject, ids or None))
