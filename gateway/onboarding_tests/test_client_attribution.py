"""Exercise display-only attribution through the actual token, MCP and PostgreSQL boundary."""
import asyncio
import base64
import hashlib
import json
import time
from urllib.parse import parse_qs, urlsplit
from unittest.mock import patch

import jwt
import test_skill_drafts as fixtures
from gateway_mcp.routes import admin_audit, connection_diagnostics as view
from gateway_mcp.services import auth, bitrix_identity, connection_diagnostics as checks, storage_audit
from gateway_mcp.services.storage_core import _connect

CHAT = 'https://chatgpt.com/connector/oauth/synthetic-return'
CLAUDE = 'https://claude.ai/api/mcp/auth_callback'
RESOURCE = fixtures.BASE + '/mcp'


class ApplicationAttribution(fixtures.DraftFixture):
    connect = fixtures.DraftProtocolTests.connect
    rpc = fixtures.DraftProtocolTests.rpc
    decide = fixtures.DraftProtocolTests.decide

    def setUp(self):
        super().setUp()
        self.http = self.enterContext(fixtures.TestClient(
            self.mcp_test_server().streamable_http_app(), base_url=fixtures.BASE))
        self.seq = 1

    def issue(self, callback, *, name='MCP Client', uris=None):
        client = auth.register_oauth_client({
            'client_name': name, 'redirect_uris': uris or [callback]})['client_id']
        verifier = 'synthetic-' + 'v' * 50
        challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip('=')
        with patch.object(bitrix_identity, 'authorize_url', side_effect=lambda state: state):
            handle = asyncio.run(auth.build_oauth_authorization_redirect({
                'response_type': 'code', 'client_id': client, 'redirect_uri': callback,
                'code_challenge': challenge, 'code_challenge_method': 'S256', 'resource': RESOURCE}))
        # Exercise the actual browser callback and optional draft-consent handoff.
        # Only the external employee service is replaced by the synthetic fixture.
        self.http.cookies.set(bitrix_identity.FLOW_COOKIE, handle, domain='gateway.example.invalid', path='/')
        form = self.http.get('/auth/bitrix24/callback', params={
            'state': handle, 'domain': bitrix_identity.PORTAL,
            'member_id': fixtures.MEMBER, 'code': 'demo'}, follow_redirects=False)
        reply = self.decide(form, 'skip')
        self.assertEqual(reply.status_code, 303)
        self.assertEqual(reply.headers['location'].split('?')[0], callback)
        code = parse_qs(urlsplit(reply.headers['location']).query)['code'][0]
        tokens = auth.exchange_mcp_authorization_code(
            code=code, client_id=client, redirect_uri=callback, code_verifier=verifier, resource=RESOURCE)
        self.assertNotIn('skills:draft', tokens['scope'].split())
        return client, tokens

    def renew(self, client, tokens):
        updated = auth.exchange_mcp_refresh_token(
            refresh_token=tokens['refresh_token'], client_id=client, resource=RESOURCE)
        self.assertEqual(set(tokens['scope'].split()), set(updated['scope'].split()))
        return updated

    def legacy(self, uris):
        now = int(time.time())
        client = auth.OAUTH_CLIENT_ID_PREFIX + jwt.encode({
            'typ': 'gateway_oauth_client', 'iat': now, 'exp': now + 600,
            'metadata': {'client_name': 'ChatGPT', 'redirect_uris': uris}
        }, auth.jwt_secret(), algorithm='HS256')
        tokens = auth._issue_oauth_tokens(actor=self.browser, client_id=client, resource=RESOURCE)
        # Reproduce a pre-upgrade refresh row in the disposable test database only.
        with _connect() as conn:
            changed = conn.execute("update gateway_oauth_refresh_tokens set actor_payload="
                                   "actor_payload-'mcp_client' where token_hash=%s",
                                   (auth._oauth_token_hash(tokens['refresh_token']),))
            self.assertEqual(changed.rowcount, 1)
        return self.renew(client, tokens)

    def verify_call(self, tokens, expected, label, agent=None):
        self.assertIn('gateway_access_profile', self.connect(tokens))
        if agent:
            self.headers['User-Agent'] = agent
        mark = checks.new_mark()
        response = self.rpc('tools/call', {'name': 'gateway_access_profile', 'arguments': {'diagnostic_id': mark}})
        self.assertFalse(response.get('isError'), response['content'][0]['text'][:150])
        check = json.loads(response['content'][0]['text'])['connection_check']
        self.assertTrue(check['recorded'])
        self.assertEqual(check['application'], label)
        result = checks.read_probe(self.browser, mark)
        self.assertIsNone(checks.read_probe(self.b, mark))
        self.assertEqual(result['gateway_request_id'], check['gateway_request_id'])
        self.assertEqual(result['client'], expected)
        rows = storage_audit.list_audit_events(actor_subject=self.browser.subject,
            gateway_request_id=check['gateway_request_id'], include_payload=False)
        self.assertCountEqual([row['event'] for row in rows], ['connection_check', 'tool_call'])
        for row in rows:
            self.assertEqual(row['mcp_client'], expected)
            self.assertFalse(row.get('payload'))
        page = view._render(self.browser, mark, result)
        report = view._report_text(mark, result)
        journal = admin_audit._event_rows(rows)
        for text in [page, report, journal]:
            self.assertIn(label, text)
            self.assertIn(check['application_source'], text)
            self.assertNotIn('synthetic-return', text)
            self.assertNotIn(tokens['access_token'], text)
        return result, rows, page, report, journal

    def test_selected_redirect_persists_on_refresh_without_carrying_over_between_clients(self):
        client, chat = self.issue(CHAT, uris=[CLAUDE, CHAT])
        _, claude = self.issue(CLAUDE, uris=[CHAT, CLAUDE])
        self.verify_call(chat, {'name': 'chatgpt', 'source': 'oauth', 'version': ''}, 'ChatGPT')
        self.verify_call(claude, {'name': 'claude', 'source': 'oauth', 'version': ''}, 'Claude')
        self.verify_call(self.renew(client, chat), {'name': 'chatgpt', 'source': 'oauth', 'version': ''}, 'ChatGPT')

    def test_old_login_recovers_only_unique_callback_on_refresh(self):
        self.verify_call(self.legacy([CHAT]), {'name': 'chatgpt', 'source': 'registered_uri', 'version': ''}, 'ChatGPT')
        self.verify_call(self.legacy([CHAT, CLAUDE]), {'name': 'unknown', 'version': ''}, 'Не определено')

    def test_unknown_then_known_product_with_same_access(self):
        _, tokens = self.issue('https://client.example/oauth/return', name='not a known client')
        self.verify_call(tokens, {'name': 'unknown', 'version': ''}, 'Не определено')
        self.verify_call(tokens, {'name': 'codex', 'source': 'agent', 'version': '2.1'}, 'Codex 2.1', 'Codex/2.1')
