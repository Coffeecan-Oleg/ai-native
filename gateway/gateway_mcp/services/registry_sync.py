"""Opt-in VibeCode collector for paged lists or a fixed pair of owned apps. Never use a user's chat credentials."""
from datetime import datetime, timezone
import hashlib
import hmac
import json
import os
from pathlib import Path
import re
import time

import httpx
from psycopg.types.json import Jsonb

from gateway_mcp.services import application_registry as registry, migrations

BASE = 'https://vibecode.bitrix24.tech/v1'
MAX_BODY = 2 * 1024 * 1024
MAX_PAGES = 100


class Rejected(Exception):
    pass


def _get(client, path, **params):
    with client.stream('GET', BASE + path, params=params) as response:
        if response.status_code != 200:
            raise Rejected('http_' + str(response.status_code))
        data = bytearray()
        for block in response.iter_bytes(chunk_size=16384):
            data.extend(block)
            if len(data) > MAX_BODY:
                raise Rejected('oversize')
        value = json.loads(data)
        if not isinstance(value, dict) or value.get('success') is not True:
            raise Rejected('response')
        return value


def _project(item, scope):
    key = registry.stable_id(item['id'])
    author = (item.get('author') or {}).get('name')
    version = (item.get('sources') or {}).get('latestVersionId')
    status = (item.get('server') or {}).get('status')
    if status not in (None, 'RUNNING', 'SLEEPING', 'STOPPED', 'PROVISIONING', 'ERROR'):
        raise Rejected('response')
    if version is not None and not re.fullmatch(r'v[0-9]{1,20}', version):
        raise Rejected('response')
    return key, dict(title=registry.label(item['name'], 240), scope=scope,
                     author=registry.label(author, 200) if author else '', version=version, status=status)


def _instant(value):
    if value is None:
        return None
    if not isinstance(value, str) or len(value) > 40:
        raise Rejected('response')
    stamp = datetime.fromisoformat(value)
    if stamp.tzinfo is None:
        raise Rejected('response')
    return stamp.astimezone(timezone.utc).isoformat()


def selected_ids():
    # An empty setting must never expand a pilot to all projects.
    try:
        keys = tuple(registry.stable_id(k.strip()) for k in os.environ.get('REGISTRY_VIBE_APP_IDS', '').split(','))
    except ValueError:
        raise Rejected('configuration') from None
    if len(keys) != 2 or len(set(keys)) != len(keys):
        raise Rejected('configuration')
    return keys


def _selected(client):
    result = {}
    for key in selected_ids():
        raw = _get(client, '/applications/' + key)['data']
        actual, item = _project(raw, 'mine')
        if actual != key or raw.get('viewerState') != 'owner':
            raise Rejected('application_mismatch')
        item.update(saved_at=_instant((raw.get('sources') or {}).get('latestSavedAt')),
                    deployed_at=_instant((raw.get('server') or {}).get('lastDeployedAt')))
        result[key] = item
    return result


def _pages(client, scope, deadline):
    sources = scope == 'sources'
    path, params = ('/me/sources', {}) if sources else ('/applications', {'scope':scope})
    total = limit = None
    received = 0
    for page in range(1, MAX_PAGES + 1):
        if time.monotonic() > deadline:
            raise Rejected('timeout')
        batch = _get(client, path, page=page, limit=100, **params)
        if page == 1:
            total, limit = batch['total'], batch['limit']
        rows = batch['data']
        if (any(type(batch[k]) is not int for k in ('total','page','limit'))
                or total < 0 or not 1 <= limit <= 100 or batch['page'] != page or batch['limit'] != limit
                or batch['total'] != total or batch.get('truncated', False if sources else None) is not False
                or not isinstance(rows, list) or len(rows) != min(limit, total - received)):
            raise Rejected('incomplete')
        yield from rows
        received += len(rows)
        if received == total:
            return
    raise Rejected('incomplete')


def _signals(client, items, deadline):
    # A row's app.id may refer to a legacy key, even if kind == server.
    # Only the typed ownerKey identifies a source. Never follow URLs from these records.
    by_server = {}
    for value in items.values():
        if value['server_id']:
            by_server.setdefault(value['server_id'], []).append(value)
    seen, signals = set(), {}
    for row in _pages(client, 'sources', deadline):
        kind = row['kind']
        key = registry.stable_id(row['ownerKey'])
        if kind not in ('server', 'legacy-app') or (kind, key) in seen:
            raise Rejected('source_identity')
        seen.add((kind, key))
        details = row['server' if kind == 'server' else 'app']
        if details['id'] != key:
            raise Rejected('source_identity')
        if kind == 'server':
            if type(details.get('deleted')) is not bool:
                raise Rejected('source_state')
            if details['deleted']:
                continue
        owner = (row.get('user') or {}).get('name')
        author = registry.label(owner, 200) if owner else ''
        matches = by_server.get(key, []) if kind == 'server' else []
        if matches:
            for entry in matches:
                entry['server_match'] = True
                entry['check_owner'] = bool(len(matches) > 1 or (author and author.casefold() != entry['author'].casefold()))
            continue
        signals[kind,key] = {'title':registry.label(row['title'],240), 'author':author,
                             'server_id':key if kind == 'server' else None}
    return signals


def collect(client, expected_owner, *, pinned=False, selected=False, names=None, inventory=False):
    if inventory and (not pinned or selected or names is not None):
        raise Rejected('configuration')
    me = _get(client, '/me')['data']
    uid = me['owner']['userId']
    if (me.get('type') != 'personal' or me.get('portal') != registry.PORTAL
            or me.get('accessMode') != 'READONLY' or not isinstance(me.get('scopes'), list)
            or set(me['scopes']) - {'vibe:feedback'} or not re.fullmatch(r'[1-9][0-9]{0,18}', expected_owner)
            or (uid is None and not pinned) or (uid is not None and str(uid) != expected_owner)):
        raise Rejected('identity')
    if selected and names is not None:
        raise Rejected('configuration')
    if selected:
        return _selected(client)
    if names is not None and (len(names) != 2 or len(set(names)) != 2 or
                              any(registry.label(n, 240) != n for n in names)):
        raise Rejected('configuration')
    # feed may be truncated. Disjoint mine + shared has no feed cap.
    items = {}
    deadline = time.monotonic() + 90
    for scope in (('mine',) if names is not None else ('mine', 'shared')):
        for item in _pages(client, scope, deadline):
            key, value = _project(item, scope)
            if key in items:
                raise Rejected('duplicate')
            if inventory:
                server, source = item.get('server') or {}, item.get('sources') or {}
                value.update(server_id=registry.stable_id(server['id']) if server else None,
                             saved_at=_instant(source.get('latestSavedAt')),
                             deployed_at=_instant(server.get('lastDeployedAt')))
            items[key] = value
    if inventory:
        return items, _signals(client, items, deadline)
    if names is not None:
        matches = {}
        for title in names:
            found = [(k,v) for k,v in items.items() if v['title'] == title]
            if len(found) != 1 or not found[0][1]['author']:
                raise Rejected('ambiguous_or_missing')
            k, v = found[0]
            matches[k] = {'title':v['title'], 'author':v['author']}
        return matches
    return items


def _fetch(*, selected=False, names=None, inventory=False):
    path = Path(os.environ.get('REGISTRY_VIBE_KEY_FILE', ''))
    owner = os.environ.get('GATEWAY_BITRIX_OWNER_USER_ID', '')
    if selected:
        selected_ids()  # Reject invalid configuration before opening a file or making requests.
    if not path.is_absolute() or not owner:
        raise Rejected('configuration')
    with path.open(encoding='ascii') as f:
        key = f.read(1025).strip()
    if not re.fullmatch(r'vibe_api_[!-~]{8,1000}', key):
        raise Rejected('configuration')
    pin = os.environ.get('REGISTRY_VIBE_KEY_SHA256', '')
    # An explicitly approved key can attest the source of a list, never a person.
    if pin and not hmac.compare_digest(hashlib.sha256(key.encode('ascii')).hexdigest(), pin):
        raise Rejected('identity')
    with httpx.Client(headers={'X-Api-Key': key}, timeout=10, trust_env=False,
                      follow_redirects=False) as client:
        return collect(client, owner, pinned=bool(pin), selected=selected, names=names, inventory=inventory)


def once(*, selected=False, inventory=False):
    from gateway_mcp.services import registry_discovery as discovery
    source = 'vibecode:selected' if selected else 'vibecode:mine+shared'
    if inventory:
        if selected:
            raise Rejected('configuration')
        source = discovery.SOURCE
    with migrations.connect() as db:
        # Worker lock is separate from the short publication lock taken by the UI.
        if not db.execute("select pg_try_advisory_xact_lock(hashtextextended('registry-read',0)) as ok").fetchone()['ok']:
            return {'outcome':'busy'}
        items = None
        try:
            if not selected and 'REGISTRY_VIBE_APP_IDS' in os.environ:
                raise Rejected('configuration')
            if inventory:
                items, signals = _fetch(inventory=True)
            else:
                items = _fetch(selected=True) if selected else _fetch()
            outcome = 'ok'
        except Rejected as error:
            outcome = str(error)
        except httpx.HTTPError:
            outcome = 'network'
        except OSError:
            outcome = 'configuration'
        except (ValueError, KeyError, TypeError, AttributeError, RecursionError):
            outcome = 'response'
        db.execute("select pg_advisory_xact_lock(hashtextextended('registry-snapshot',0))")
        if inventory and outcome == 'ok':
            discovery.reconcile(db, items, signals)
        db.execute('insert into registry_observations (portal,source,outcome,items) values (%s,%s,%s,%s)',
                   (registry.PORTAL, source, outcome, Jsonb(items) if items is not None else None))
        db.execute("""delete from registry_observations where portal=%s and id not in
            (select id from registry_observations where portal=%s order by id desc limit 30)
            and id <> coalesce((select max(id) from registry_observations
            where portal=%s and outcome='ok'),0)""", (registry.PORTAL,)*3)
        return {'outcome':outcome, 'count':len(items) if items is not None else None}


def run(minutes, *, selected=False, names=None, inventory=False):
    if inventory and (selected or names is not None):
        raise Rejected('configuration')
    if names is not None:
        try:
            if minutes or selected:
                raise Rejected('configuration')
            candidates = _fetch(names=names)
        except Rejected as exc:
            print(json.dumps({'outcome':str(exc)}))
            return 1
        except Exception:
            print(json.dumps({'outcome':'preview_failed'}))
            return 1
        print(json.dumps({'outcome':'preview', 'candidates':candidates}))
        return 0
    while True:
        try:
            result = once(inventory=True) if inventory else once(selected=selected)
        except Exception:
            # Do not expose HTTP bodies, headers, database URLs or connection errors to stdout.
            result = {'outcome':'internal_error'}
        print(json.dumps(result), flush=True)
        if not minutes:
            return 0 if result['outcome'] == 'ok' else 1
        time.sleep(minutes * 60)
