"""Projection for a shared connector, without an employee, CRM or general knowledge access."""
import hashlib
import re

from gateway_mcp.services import corporate_skills, skill_choice, skill_intents, skill_library
from gateway_mcp.services.text_search import SearchQuery

SKILL = re.compile(r"[a-z0-9][a-z0-9_-]{0,127}")
MAIN = "SKILL.md"

# Use only the approved publication, never the candidate. A draft can coexist with
# an older, still published version. Imported legacy rows alone do not count.
_PUBLICATIONS = """
    SELECT s.skill_id AS name, v.title, v.version, v.description,
           v.manifest -> 'SKILL.md' AS entry, {content} AS content,
           {manifest} AS files, {package} AS published_files
    FROM platforma_shared_skills s
    JOIN platforma_skill_workflows w ON w.skill_id = s.skill_id
    JOIN platforma_skill_versions v ON v.skill_id = s.skill_id
        AND v.revision = w.published_revision AND v.fingerprint = s.fingerprint
    WHERE s.origin = 'uploaded' AND w.stage <> 'archived'
      AND v.manifest ? 'SKILL.md'
      AND EXISTS (SELECT 1 FROM platforma_skill_workflow_events e
                  WHERE e.skill_id = w.skill_id AND e.action = 'published')
"""


def publications(skill=None, *, package=False):
    if not skill_library.enabled():
        return []
    sql = _PUBLICATIONS.format(content="NULL" if skill is None else "v.files ->> 'SKILL.md'",
                               manifest="v.manifest" if skill else "NULL",
                               package="v.files" if skill and package else "NULL")
    with skill_library._db() as conn, conn.cursor() as cur:
        if skill is None:
            cur.execute(sql)
        else:
            cur.execute(sql + " AND s.skill_id = %s", (skill,))
        return cur.fetchall()


def _rows(policy, skill=None, *, package=False):
    if not corporate_skills.enabled():
        raise PermissionError("disabled")
    excluded = set(policy["exclude"])
    if policy["bundled"]:
        for row in corporate_skills.list_skills(actor=None)["skills"]:
            name = row["name"]
            if (not SKILL.fullmatch(name) or name.startswith("shared-") or name in excluded
                    or MAIN not in row["files"] or skill is not None and skill != name):
                continue
            yield row
    if policy["owner_publications"]:
        if skill and not skill.startswith("shared-"):
            return
        for row in publications(skill, package=package):
            if re.fullmatch(r"shared-[a-f0-9]{32}", row["name"]) and row["name"] not in excluded:
                yield row


def catalogue(policy, query="", limit=8):
    if not isinstance(query, str) or len(query) > 200 or type(limit) is not int or limit < 1:
        raise ValueError("invalid search")
    # Clients sometimes ask for a large page to enumerate the whole catalogue.
    # A search stays bounded. A title-only overview already returns all names.
    limit = min(limit, 20)
    phrase = query.strip()
    question = SearchQuery(phrase)
    hints = skill_intents.intents(question) if phrase else ()
    matches = []
    available = list(_rows(policy))
    for row in available:
        if row.get("publication_state", "published") != "published":
            continue
        score = 1
        if phrase:
            score = skill_intents.score(question, row, hints)
        if score:
            matches.append((-score, row["title"].casefold(), row["name"], row))
    matches.sort(key=lambda hit: hit[:3])
    entries = []
    ranked = [m[3] for m in matches]
    if phrase:
        ranked = skill_choice.refine(question, available, ranked)
    for row in ranked[:limit] if phrase else ranked:
        name = row["name"]
        item = {"id": name, "title": row["title"]}
        if phrase:
            item["description"] = row["description"][:350]
        entries.append(item)
    return {"count": len(ranked), "skills": entries, **skill_choice.clarification(phrase, ranked)}


def connection_check(policy):
    # Use precisely the same visibility and availability checks as the catalogue.
    count = catalogue(policy)["count"]
    return {
        "status": "ok" if count else "empty",
        "skill_count": count,
        "message": ("Общий каталог Акметрона доступен. Попросите подобрать навык по вашей задаче."
                    if count else "Связь есть, но каталог пуст. Передайте номер проверки администратору."),
    }


def read(policy, skill, offset=0, version=""):
    if not isinstance(skill, str) or not SKILL.fullmatch(skill) or skill in policy["exclude"]:
        raise PermissionError("unavailable")
    if type(offset) is not int or offset < 0 or not isinstance(version, str):
        raise ValueError("invalid offset")
    row = next(_rows(policy, skill), None)
    if row is None or row.get("publication_state", "published") != "published":
        raise PermissionError("unavailable")
    if (offset or version) and version != row["version"]:
        raise ValueError("version changed")
    if skill.startswith("shared-"):
        content = row["content"]
        if not isinstance(content, str) or not isinstance(row["entry"], dict):
            raise ValueError("integrity")
        blob = content.encode("utf-8")
        spec = row["entry"]
        if len(blob) != spec["bytes"] or hashlib.sha256(blob).hexdigest() != spec["sha256"]:
            raise ValueError("integrity")
        content = skill_library._text(blob)
    else:
        content = corporate_skills.read_skill(skill, path=MAIN, actor=None)["content"]
    if offset >= len(content) or not content.strip():
        raise ValueError("invalid offset")
    end = offset + 8000
    result = {"id": skill, "title": row["title"], "version": row["version"],
              "offset": offset, "total_chars": len(content),
              "instruction_sha256": hashlib.sha256(content.encode("utf-8")).hexdigest(),
              "instruction": content[offset:end], "next_offset": end if end < len(content) else None}
    if row.get("files"):
        from gateway_mcp.services import skill_packages
        details = skill_packages.preflight(policy, row, content)
        if details["status"] != "incomplete" and len(row["files"]) > 1:
            result["inventory_sha256"] = skill_packages.pin(row)
        if len(row["files"]) > 1 or details["status"] != "manual":
            result["package"] = details
    return result


def guide(policy):
    from gateway_mcp.services.auth import resource_url
    return {
        "summary": policy["company"],
        "start": "Опишите задачу, выберите навык и попросите применить его к вашим материалам.",
        "scope": "Общий коннектор читает справку и инструкции. Он не выполняет операции от имени сотрудника.",
        "personal": "Для сделок и БЗ 2.0 подключите личный MCP через OAuth под своей учётной записью Битрикс24.",
        "personal_mcp": resource_url(),
    }
