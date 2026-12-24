"""One private, non-authorizing reminder per burst of registry invitations."""
import os

from gateway_mcp.services import activity_delivery, bitrix_identity

INBOX = '/platforma/applications?view=requests'
ORIGIN = 'https://platforma.akmetron.ru'
LOCK = 163728947


def enabled():
    return os.getenv('GATEWAY_REGISTRY_AUTHOR_NOTICES', '').lower() in {'1', 'true'}


def allowed(subject):
    """Recipients need not have visited Gateway yet. Only use the verified portal and local denials."""
    from gateway_mcp.services.storage import list_active_scope_grants
    try:
        member, uid = bitrix_identity.parse_subject(subject)
        if bitrix_identity.settings()['member_id'] != member:
            return False
    except PermissionError:
        return False
    if (subject == os.getenv('GATEWAY_KNOWLEDGE_GUIDE_SUBJECT')
            or uid in os.getenv('GATEWAY_BITRIX_DENIED_USER_IDS', '').split(',')):
        return False
    return not any(g['effect'] == 'deny' and g['scope'] in {'*', 'skills:read'}
                   for g in list_active_scope_grants([('user', subject)]))


def message(count):
    # No title, external ID, per-user URL, token or untrusted markup in chat previews.
    if count == 1:
        intro = 'Проверьте, вы ли создали приложение.'
    else:
        intro = f'Проверьте, какие приложения создали вы. Новых запросов — {count}.'
    return ('Платформа Акметрон · Подтверждение авторства\n\n' + intro +
            ' Если приложение ваше, заполните карточку и подтвердите авторство. '
            'Если нет, выберите «Это не моё приложение».\n\n'
            'Открыть мои запросы\n' + ORIGIN + INBOX)


def _claim(db):
    from gateway_mcp.services import registry_discovery
    # Serialize claims only. No transaction or registry lock during the HTTP call.
    if not db.execute('select pg_try_advisory_xact_lock(%s) as ok', (LOCK,)).fetchone()['ok']:
        return 'busy', None, []
    db.execute("""update registry_author_notices set status='unknown',updated_at=now()
                  where status='sending' and updated_at < now() - interval '2 minutes'""")
    db.execute("""update registry_author_notices n set status=case
                     when e.recorded_at < now()-interval '24 hours' then 'expired'
                     else 'cancelled' end, updated_at=now()
                  from registry_discovery_events e join registry_discoveries d on d.id=e.discovery_id
                  where n.event_id=e.event_id and n.status='queued' and
                    (e.recorded_at < now()-interval '24 hours' or e.action<>'invite'
                     or e.recipient is null or d.recipient is distinct from e.recipient
                     or d.portal<>%s or not d.visible or d.dismissed or d.project_id is not null
                     or d.revision<>n.discovery_revision)""", (bitrix_identity.PORTAL,))
    first = db.execute("""select e.recipient from registry_author_notices n
                          join registry_discovery_events e using(event_id)
                          where n.status='queued' and n.ready_at<=now()
                          order by n.ready_at,n.event_id limit 1""").fetchone()
    if not first:
        return 'idle', None, []
    if not registry_discovery.current(db):
        return 'stale', None, []
    subject = first['recipient']
    permitted = allowed(subject)
    # Include the person's new requests during the initial two-minute window.
    # A previous 429 must respect its own backoff.
    rows = db.execute("""select n.event_id from registry_author_notices n
        join registry_discovery_events e using(event_id)
        join registry_discoveries d on d.id=e.discovery_id
        where n.status='queued' and (n.attempts=0 or n.ready_at<=now())
          and e.action='invite' and e.recipient=%s and d.recipient=e.recipient
          and d.revision=n.discovery_revision and d.portal=%s and d.visible
          and not d.dismissed and d.project_id is null
        order by n.event_id for update of d,n""", (subject,bitrix_identity.PORTAL)).fetchall()
    ids = [row['event_id'] for row in rows]
    if not ids:
        return 'idle', None, []
    if not permitted:
        db.execute("""update registry_author_notices set status='cancelled',updated_at=now()
                      where event_id=any(%s)""", (ids,))
        return 'cancelled', None, []
    db.execute("""update registry_author_notices set status='sending',attempts=attempts+1,
                  updated_at=now() where event_id=any(%s)""", (ids,))
    return 'sending', bitrix_identity.parse_subject(subject)[1], ids


def _finish(db, ids, result):
    outcome = result.get('outcome') if isinstance(result,dict) else None
    receipt = result.get('message_id') if outcome == 'sent' else None
    if type(receipt) is int and 0 < receipt < 2**63:
        status = 'sent'
    else:
        receipt = None
        status = 'limited' if outcome == 'rate_limited' else 'rejected' if outcome == 'rejected' else 'unknown'
    db.execute("""update registry_author_notices set updated_at=now(),message_id=%s,
           status=case when %s='limited' and attempts<3 then 'queued' else %s end,
           ready_at=now()+case when attempts=1 then interval '1 minute' else interval '5 minutes' end
           where event_id=any(%s) and status='sending'""", (receipt,status,status,ids))
    return status


def channel():
    from gateway_mcp.config import public_url
    from gateway_mcp.services.auth import auth_enabled
    if not enabled() or not auth_enabled() or not bitrix_identity.enabled():
        return 'disabled'
    if public_url() != ORIGIN:
        return 'wrong_origin'
    try:
        if not bitrix_identity.settings()['member_id']:
            return 'portal_not_pinned'
        activity_delivery.credential_url()
    except Exception:
        return 'credential_unavailable'
    return 'ready'


def run_once():
    from gateway_mcp.services.platforma_onboarding import _db
    ready = channel()
    if ready != 'ready':
        return ready
    with _db() as db:
        status, user_id, ids = _claim(db)
    if status != 'sending':
        return status
    try:
        result = activity_delivery.send_personal(user_id, message(len(ids)))
    except Exception:
        result = {'outcome':'unknown'}
    with _db() as db:
        return _finish(db, ids, result)


def start():
    return activity_delivery.start_worker(tick=run_once, name='registry-author-notices', interval=10)
