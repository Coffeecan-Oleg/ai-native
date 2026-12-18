"""Versioned main file for a bundled skill. The files shipped with Gateway stay immutable."""
import hashlib
import json

from gateway_mcp.services import skill_library as library


def digest(row):
    fields = [row['name'], row['version'], row['title'],
              {k: v['sha256'] for k, v in row['files'].items()}]
    return hashlib.sha256(json.dumps(fields, sort_keys=True).encode()).hexdigest()


def published(rows):
    # No drafts, ideas, employee data or text are needed to list the catalogue.
    with library._db() as conn, conn.cursor() as cur:
        cur.execute("""select distinct on (skill_id) skill_id,version,bundle_hash,
                       entry_hash,octet_length(instruction) as size
                       from platforma_skill_editions where bundle_hash is not null
                       order by skill_id, id desc""")
        latest = {r['skill_id']: r for r in cur.fetchall()}
    result = []
    for row in rows:
        edit = latest.get(row['name'])
        if edit and edit['bundle_hash'] == digest(row):
            entry = {'sha256': edit['entry_hash'], 'bytes': edit['size'], 'encoding': 'utf-8'}
            row = row | {'version': edit['version'], 'files': row['files'] | {'SKILL.md': entry},
                         'reviewed': True, 'trust': 'user_uploaded_owner_reviewed',
                         'publication_state': 'published'}
        result.append(row)
    return result


def read_main(row):
    with library._db() as conn, conn.cursor() as cur:
        cur.execute("""select instruction from platforma_skill_editions
                       where skill_id=%s and version=%s and bundle_hash is not null""",
                    (row['name'], row['version']))
        item = cur.fetchone()
    if not item:
        raise ValueError('Версия изменилась. Откройте карточку заново.')
    blob = item['instruction'].encode('utf-8')
    spec = row['files']['SKILL.md']
    if hashlib.sha256(blob).hexdigest() != spec['sha256'] or len(blob) != spec['bytes']:
        raise ValueError('Контрольная сумма редакции не совпадает.')
    return library._text(blob)
