"""Immutable, bounded reads of the five bundled corporate skills. No execution."""
import base64
import hashlib
import json
import os
from pathlib import Path, PurePosixPath

ROOT = Path(__file__).resolve().parents[1] / 'corporate_skills'


def enabled():
    return os.getenv('GATEWAY_CORPORATE_SKILLS_ENABLED', '').casefold() == 'true'


def _catalog():
    if not enabled():
        raise PermissionError('Corporate skill pack is disabled')
    catalog = json.loads((ROOT / 'catalog.json').read_text(encoding='utf-8'))
    if catalog.get('schema') != 1 or catalog.get('pack') != 'akmetron-corporate':
        raise ValueError('Invalid corporate skill manifest')
    return catalog


def list_skills(actor=None):
    data = _catalog()
    rows = [{k: row[k] for k in ('name', 'title', 'version', 'description')}
            | {'files': row['files']} for row in data['skills']]
    from gateway_mcp.services import skill_library
    if skill_library.enabled() and actor is not None:
        rows = skill_library.catalogue(actor, rows)
    return {'ok': True, 'pack': data['pack'], 'version': data['version'],
            'skills': rows,
            'execution': 'client-side only; this MCP never executes the skill'}


def ranked_skills(rows, query, *, match_author=False):
    from gateway_mcp.services import skill_choice, skill_intents
    from gateway_mcp.services.employee_tasks import scenario_for, task_words
    from gateway_mcp.services.text_search import SearchQuery
    question = SearchQuery(query)
    rows = list(rows)
    words = task_words(question)
    hints = skill_intents.intents(question)
    results = []
    for skill in rows:
        if skill.get('publication_state', 'published') != 'published':
            continue
        score = skill_intents.score(question, skill, hints)
        if match_author:
            # Browser search preserves literal substrings including the visible author.
            attrs = (skill['title'], skill['name'], skill['description'], str(skill.get('author', '')))
            if any(question.text in v.casefold().replace('ё', 'е') for v in attrs):
                score = max(score, 20)
        scenario = scenario_for(skill)
        if scenario and scenario.matches(words):
            score = max(score, 60)
        if score:
            results.append((score, skill))
    results.sort(key=lambda row: (-row[0], row[1]['name']))
    return skill_choice.refine(question, rows, [skill for _, skill in results])


def search_skills(actor, query, limit):
    from gateway_mcp.services.skill_choice import clarification
    results = ranked_skills(list_skills(actor)['skills'], query)
    fields = ('name', 'title', 'description', 'version', 'origin', 'publication_state',
              'trust', 'reviewed', 'review_notice')
    hits = [{key: skill[key] for key in fields if key in skill}
            for skill in results[:max(1, min(limit, 50))]]
    return {'ok': True, 'count': len(hits), 'skills': hits, **clarification(query, results)}


def read_skill(skill, path='SKILL.md', offset=0, limit=16384, *, actor=None):
    catalog = _catalog()
    from gateway_mcp.services import skill_library
    rows = list_skills(actor)['skills']
    row = next((s for s in rows if s['name'] == skill), None)
    if row is None and isinstance(skill, str):
        candidates = [s for s in rows if skill_library.title_key(s['title']) == skill_library.title_key(skill)]
        if len(candidates) == 1:
            row = candidates[0]
    if row is None:
        raise PermissionError('Unknown corporate skill')
    skill = row['name']
    if row.get('origin') == 'uploaded':
        return skill_library.read_resource(actor, row, path, offset, limit) | _version(row,catalog['pack'])
    if not isinstance(path, str) or not path or '\\' in path or ':' in path:
        raise PermissionError('Resource path is not allowed')
    relative = PurePosixPath(path)
    if relative.is_absolute() or '..' in relative.parts or relative.as_posix() != path or path not in row['files']:
        raise PermissionError('Resource path is not allowed')
    if type(offset) is not int or offset < 0 or type(limit) is not int or not 1 <= limit <= 24576:
        raise ValueError('Invalid chunk bounds')
    base = (ROOT / row['name']).resolve()
    target = base.joinpath(*relative.parts)
    if target.is_symlink() or not target.resolve().is_relative_to(base):
        raise PermissionError('Resource path is not allowed')
    spec = row['files'][path]
    if not 0 <= spec['bytes'] <= 1024 * 1024 or target.stat().st_size != spec['bytes']:
        raise ValueError('Corporate resource size mismatch')
    blob = target.read_bytes()
    if hashlib.sha256(blob).hexdigest() != spec['sha256']:
        raise ValueError('Corporate resource hash mismatch')
    if offset > len(blob):
        raise ValueError('Offset exceeds resource length')
    result = {'ok': True, 'skill': skill, 'path': path, 'total_bytes': len(blob),
              'sha256': spec['sha256'], 'read_only': True} | _version(row,catalog['pack'])
    if target.suffix in {'.md', '.yaml', '.css', '.html', '.js', '.py', '.svg'} or path == 'LICENSE':
        if offset or len(blob) > 131072:
            raise ValueError('Text resources must be read in full and within 128 KiB')
        return result | {'encoding': 'utf-8', 'content': blob.decode('utf-8'), 'next_offset': None}
    chunk = blob[offset:offset + limit]
    end = offset + len(chunk)
    return result | {'encoding': 'base64', 'offset': offset, 'content': base64.b64encode(chunk).decode('ascii'),
                     'next_offset': end if end < len(blob) else None}


def _version(row,pack):
    from gateway_mcp.services.skill_capabilities import manifest_hash
    return {'skill_version':row['version'],'skill_pack':'platforma-shared' if row.get('origin')=='uploaded' else pack,
            'manifest_sha256':manifest_hash(row)}
