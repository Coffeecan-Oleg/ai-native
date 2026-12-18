"""Run from check-lifecycle-upgrade on the disposable PostgreSQL copy only."""
import os
from contextlib import nullcontext
from unittest.mock import patch
from urllib.parse import urlsplit
from uuid import uuid4

from gateway_mcp.services import (bitrix_identity, company_library, corporate_access, corporate_skills,
    migrations, skill_collaboration as service, skill_library, skill_lifecycle, storage)


def check():
    if (os.getenv('GATEWAY_TEST_ISOLATED') != 'true'
            or urlsplit(migrations.database_url()).path != '/platforma_upgrade_test'):
        raise RuntimeError('Refuse a non-isolated collaboration database')
    member = 'c' * 32

    def employee(subject):
        _, uid = bitrix_identity.parse_subject(subject)
        return {'subject': subject, 'user_id': uid, 'member_id': member, 'name': 'Test ' + uid}

    env = dict(GATEWAY_LOGIN_PROVIDER='bitrix24', GATEWAY_BITRIX_MEMBER_ID=member,
               GATEWAY_BITRIX_OWNER_USER_ID='33', GATEWAY_PLATFORMA_SKILL_LIBRARY_ENABLED='true',
               GATEWAY_CORPORATE_SKILLS_ENABLED='true')
    with (migrations.connect() as conn, conn.transaction(force_rollback=True),
          patch.dict(os.environ, env), patch.object(storage, 'list_active_scope_grants', return_value=[]),
          patch.object(bitrix_identity, 'current_employee', side_effect=employee),
          patch.object(skill_library, '_db', side_effect=lambda: nullcontext(conn))):
        peer, other, owner = [corporate_access.fresh_actor(f'bitrix24:{member}:{u}') for u in (11, 22, 33)]
        key = 'meeting-protocol'
        v = service.view(peer, key)
        draft = dict(op='submit', kind='idea', ack='yes', summary='Separate the deadlines',
                     body=v['body'] + '\n\nCheck deadlines.\n', base=v['base'])
        proposal = service.act(peer, key, draft)
        assert not service.inbox(other) and service.inbox(owner, total=True) == 1
        assert service.view(other, key)['body'] == v['body']
        decision = dict(proposal, op='publish', ack='yes', issues='yes', base=v['base'], note='Show deadlines')
        for operation in (lambda: service.act(peer, key, decision), lambda: service.view(other, key, **proposal)):
            try:
                operation()
            except PermissionError:
                continue
            raise AssertionError('Private proposal access or approval not blocked')
        service.act(owner, key, decision)
        updated = service.view(other, key)
        assert updated['body'].endswith('Check deadlines.\n')
        assert updated['changes'][0]['author_label'] == peer.login
        policy = dict(bundled=True, owner_publications=False, exclude=[])
        assert company_library.read(policy, key)['version'] == v['row']['version']
        assert company_library.read(dict(policy, owner_publications=True), key)['version'] == updated['row']['version']
        for score in ('3', '5'):
            service.act(other, key, dict(op='rate', score=score, base=updated['base']))
        assert service.view(peer, key)['stats'] == {'votes': 1, 'average': 5, 'mine': None}
        try:
            service.act(other, key, draft)
        except ValueError as exc:
            assert str(exc) == service.STALE
        else:
            raise AssertionError('Accepted obsolete version')
        fork = service.act(peer, key, dict(op='fork', title='Team copy', text_only='yes', ack='yes',
                                          nonce=str(uuid4()), body=updated['body'], base=updated['base']))
        child = fork['draft']
        assert skill_lifecycle.detail(peer, child)['workflow']['stage'] == 'draft'
        assert child not in {s['name'] for s in corporate_skills.list_skills(other)['skills']}
        for index, (actor, action) in enumerate(((peer, 'submit'), (owner, 'publish')), 1):
            skill_lifecycle.transition(actor, skill_id=child, expected_revision=index, action=action,
                                       bundled=corporate_skills.list_skills()['skills'], review_ack=True)
        copy = service.view(other, child)
        assert copy['origin']['source_id'] == key
        edit = service.act(other, child, dict(draft, kind='edit', base=copy['base'], body=copy['body']+'New section.'))
        assert service.inbox(peer, total=True) == 1
        service.act(owner, child, dict(decision, base=copy['base'], **edit))
        assert skill_lifecycle.detail(peer, child)['workflow']['author_subject'] == peer.subject
        assert 'New section.' in corporate_skills.read_skill(child, actor=peer)['content']
        assert 'New section.' not in corporate_skills.read_skill(key, actor=peer)['content']
    return True
