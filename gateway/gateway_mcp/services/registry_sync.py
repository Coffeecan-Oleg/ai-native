"""Opt-in collector for the two paged VibeCode lists. Never use a user's chat credentials."""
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


def collect(client, expected_owner, *, pinned=False):
    me = _get(client, '/me')['data']
    uid = me['owner']['userId']
    if (me.get('type') != 'personal' or me.get('portal') != registry.PORTAL
            or me.get('accessMode') != 'READONLY' or not isinstance(me.get('scopes'), list)
            or set(me['scopes']) - {'vibe:feedback'} or not re.fullmatch(r'[1-9][0-9]{0,18}', expected_owner)
            or (uid is None and not pinned) or (uid is not None and str(uid) != expected_owner)):
        raise Rejected('identity')
    # feed may be truncated. Disjoint mine + shared has no feed cap.
    items = {}
    deadline = time.monotonic() + 90
    for scope in ('mine', 'shared'):
        total = limit = None
        received = 0
        for page in range(1, MAX_PAGES + 1):
            if time.monotonic() > deadline:
                raise Rejected('timeout')
            batch = _get(client, '/applications', scope=scope, page=page, limit=100)
            if page == 1:
                total, limit = batch['total'], batch['limit']
            rows = batch['data']
            if (any(type(batch[k]) is not int for k in ('total','page','limit'))
                    or not 1 <= limit <= 100 or batch['page'] != page or batch['limit'] != limit
                    or batch['total'] != total or batch.get('truncated') is not False
                    or not isinstance(rows, list) or len(rows) != min(limit, total - received)):
                raise Rejected('incomplete')
            for item in rows:
                key, value = _project(item, scope)
                if key in items:
                    raise Rejected('duplicate')
                items[key] = value
            received += len(rows)
            if received == total:
                break
        else:
            raise Rejected('incomplete')
    return items


def _fetch():
    path = Path(os.environ.get('REGISTRY_VIBE_KEY_FILE', ''))
    owner = os.environ.get('GATEWAY_BITRIX_OWNER_USER_ID', '')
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
        return collect(client, owner, pinned=bool(pin))


def once():
    with migrations.connect() as db:
        # Worker lock is separate from the short publication lock taken by the UI.
        if not db.execute("select pg_try_advisory_xact_lock(hashtextextended('registry-read',0)) as ok").fetchone()['ok']:
            return {'outcome':'busy'}
        items = None
        try:
            items = _fetch()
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
        db.execute('insert into registry_observations (portal,outcome,items) values (%s,%s,%s)',
                   (registry.PORTAL, outcome, Jsonb(items) if items is not None else None))
        db.execute("""delete from registry_observations where portal=%s and id not in
            (select id from registry_observations where portal=%s order by id desc limit 30)
            and id <> coalesce((select max(id) from registry_observations
            where portal=%s and outcome='ok'),0)""", (registry.PORTAL,)*3)
        return {'outcome':outcome, 'count':len(items) if items is not None else None}


def run(minutes):
    while True:
        try:
            result = once()
        except Exception:
            # Do not expose HTTP bodies, headers, database URLs or connection errors to stdout.
            result = {'outcome':'internal_error'}
        print(json.dumps(result), flush=True)
        if not minutes:
            return 0 if result['outcome'] == 'ok' else 1
        time.sleep(minutes * 60)
