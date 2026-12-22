"""Per-call authorization, immutable operator policy and transactional admission."""
import asyncio
import re
from gateway_mcp.services import bitrix_identity, corporate_access, external_protocol as wire
from gateway_mcp.services.external_protocol import Failure, checked
from gateway_mcp.services.migrations import connect


def _owner(actor):
    checked(corporate_access.external_enabled(), "denied")
    corporate_access.require_owner(actor)


def _identity(actor):
    checked(corporate_access.external_enabled(), "denied")
    fresh = corporate_access.fresh_actor(actor.subject, ceiling=actor.scope_ceiling, tools=actor.tool_allowlist)
    checked({"tools:read", "tools:call"} <= set(fresh.scopes) and
            (fresh.tool_allowlist is None or corporate_access.EXTERNAL_TOOLS <= set(fresh.tool_allowlist)),
            "denied")
    return bitrix_identity.current_employee(actor.subject)


def _allowed(row, entry, user):
    return bool(row["enabled"] and entry and row["digest"] == wire.digest(entry)
                and (user["user_id"] in row["employees"] or
                     set(user.get("departments", ())).intersection(row["departments"])))


def _event(conn, actor, row, action, outcome="ok", tool="", cost=0):
    return conn.execute("""insert into platforma_external_mcp_events
        (server_id,actor_subject,action,outcome,tool,reserved,revision)
        values (%s,%s,%s,%s,%s,%s,%s) returning event_id""",
        (row["id"], actor.subject, action, outcome, tool, cost, row["revision"])).fetchone()["event_id"]


def _counts(conn, key):
    return conn.execute("""select count(*) filter (where action='read' and
            created_at >= date_trunc('day',now(),'Europe/Moscow')) as used,
        coalesce(sum(reserved) filter (where created_at >= date_trunc('day',now(),'Europe/Moscow')),0) as spent,
        count(*) filter (where created_at > clock_timestamp()-interval '1 minute') as minute
        from platforma_external_mcp_events where server_id=%s and action in ('read','check')
        and created_at >= least(date_trunc('day',now(),'Europe/Moscow'),now()-interval '1 minute')""",
        (key,)).fetchone()


def overview(actor):
    _owner(actor)
    catalog = wire.registry()
    with connect() as conn:
        rows = conn.execute("""select *,
            to_char(checked_at at time zone 'Europe/Moscow','DD.MM HH24:MI') as checked_stamp
            from platforma_external_mcp order by id""").fetchall()
        for row in rows:
            row.update(_counts(conn, row["id"]))
            entry = catalog.get(row["id"])
            row["valid"] = bool(entry and row["digest"] == wire.digest(entry))
        events = conn.execute("""select server_id, action, actor_subject, outcome, tool, revision,
            to_char(created_at at time zone 'Europe/Moscow','DD.MM HH24:MI:SS') as stamp
            from platforma_external_mcp_events order by event_id desc limit 25""").fetchall()
    return catalog, rows, events


def _row(conn, key, revision):
    row = conn.execute("select * from platforma_external_mcp where id=%s for update", (key,)).fetchone()
    checked(row and row["revision"] == revision, "conflict")
    return row


def _ids(raw):
    values = sorted(set(raw.replace(",", " ").split()))
    checked(len(values) <= 100 and all(re.fullmatch(r"[1-9][0-9]{0,18}", x) for x in values), "bad_input")
    return values


def change(actor, key, revision, action, form):
    _owner(actor)
    with connect() as conn:
        if action == "add":
            checked(key in wire.registry() and revision == 0, "bad_input")
            row = conn.execute("""insert into platforma_external_mcp(id) values (%s)
                               on conflict do nothing returning *""", (key,)).fetchone()
            checked(row, "conflict")
        else:
            row = _row(conn, key, revision)
            if action == "disable":
                conn.execute("update platforma_external_mcp set enabled=false,revision=revision+1 where id=%s", (key,))
            elif action == "enable":
                entry = wire.registry().get(key)
                checked(entry and wire.digest(entry) == row["digest"], "check_first")
                tools = sorted(set(form.get("tools", [])))
                employees, departments = _ids(form.get("employees", "")), _ids(form.get("departments", ""))
                checked(tools and set(tools) <= set(row["available"]) and
                        set(tools) <= entry["tools"].keys() and (employees or departments), "bad_input")
                numbers = [form.get(k, "") for k in ("minute", "day", "budget")]
                checked(all(re.fullmatch(r"[0-9]{1,8}", x) for x in numbers), "bad_input")
                minute, day, budget = map(int, numbers)
                checked(1 <= minute <= 60 and 1 <= day <= 10000 and
                        entry["kopecks"] <= budget <= 10000000, "bad_limit")
                conn.execute("""update platforma_external_mcp set revision=revision+1, enabled=true,
                    tools=%s, employees=%s, departments=%s, per_minute=%s, per_day=%s, budget=%s where id=%s""",
                    (tools, employees, departments, minute, day, budget, key))
            else:
                raise Failure("bad_input")
            row["revision"] += 1
        _event(conn, actor, row, action)


def _start_check(actor, key, revision):
    _owner(actor)
    entry = wire.registry().get(key)
    checked(entry, "invalid_config")
    with connect() as conn:
        row = _row(conn, key, revision)
        checked(_counts(conn, key)["minute"] < row["per_minute"], "limit")
        return entry, _event(conn, actor, row, "check", "started")


def _finish_check(actor, key, revision, entry, event, names, error):
    with connect() as conn:
        row = conn.execute("select * from platforma_external_mcp where id=%s for update", (key,)).fetchone()
        if row["revision"] != revision:
            error = "conflict"
        else:
            same = not error and row["digest"] == wire.digest(entry) and set(row["tools"]) <= set(names)
            conn.execute("""update platforma_external_mcp set revision=revision+1, checked_at=now(),
                enabled=enabled and %s, digest=%s, available=%s where id=%s""",
                (same, None if error else wire.digest(entry), names, key))
        conn.execute("update platforma_external_mcp_events set outcome=%s where event_id=%s", (error or "ok", event))
    if error:
        raise Failure(error)


async def probe(actor, key, revision):
    entry, event = await asyncio.to_thread(_start_check, actor, key, revision)
    names, error = [], ""
    try:
        names = await wire.exchange(key, entry)
    except Failure as exc:
        error = str(exc)
    await asyncio.to_thread(_finish_check, actor, key, revision, entry, event, names, error)


def catalogue(actor):
    user, catalog = _identity(actor), wire.registry()
    with connect() as conn:
        rows = conn.execute("select * from platforma_external_mcp where enabled order by id").fetchall()
    return [{"server": row["id"], "title": catalog[row["id"]]["label"],
             "tools": {name: catalog[row["id"]]["tools"][name] for name in row["tools"]}}
            for row in rows if _allowed(row, catalog.get(row["id"]), user)]


def _reserve(actor, key, tool, arguments):
    user = _identity(actor)
    entry = wire.registry().get(key)
    with connect() as conn:
        row = conn.execute("select * from platforma_external_mcp where id=%s for update", (key,)).fetchone()
        checked(row, "denied")
        try:
            checked(_allowed(row, entry, user) and tool in row["tools"] and tool in entry["tools"], "denied")
            wire.validate(entry["tools"][tool], arguments)
            counts = _counts(conn, key)
            checked(counts["minute"] < row["per_minute"] and counts["used"] < row["per_day"]
                    and counts["spent"] + entry["kopecks"] <= row["budget"], "limit")
        except Failure as exc:
            code = str(exc)
            _event(conn, actor, row, "refused", code)
        else:
            event = _event(conn, actor, row, "read", "started", tool, entry["kopecks"])
            return entry, event
    raise Failure(code)


def _finish_read(event, outcome):
    with connect() as conn:
        conn.execute("update platforma_external_mcp_events set outcome=%s where event_id=%s", (outcome, event))


async def read(actor, key, tool, arguments):
    entry, event = await asyncio.to_thread(_reserve, actor, key, tool, arguments)
    try:
        result = await wire.exchange(key, entry, tool, arguments)
    except Failure as exc:
        await asyncio.to_thread(_finish_read, event, str(exc))
        raise
    await asyncio.to_thread(_finish_read, event, "ok")
    return {"source": key, "tool": tool, "event": event, "untrusted_text": result}
