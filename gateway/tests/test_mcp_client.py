"""Display-only application hints. No dependencies on persistent configuration."""
from types import SimpleNamespace as NS
import unittest
from unittest.mock import patch

from gateway_mcp.services import mcp_client as client, auth


class ApplicationNameTests(unittest.TestCase):
    def resolve(self, info=None, *, hint=None, agent='', meta=None):
        ctx = NS(session=NS(client_params=NS(clientInfo=info)), meta=meta,
                 request=NS(headers={'user-agent': agent}))
        mcp = NS(get_context=lambda: NS(request_context=ctx))
        with patch('mcp.server.auth.middleware.auth_context.get_access_token',
                   return_value=NS(claims={'mcp_client': hint})):
            return client.current(mcp)

    def test_exact_callbacks_precede_registered_name(self):
        for callback, app in [
            ('https://chatgpt.com/connector_platform_oauth_redirect', 'chatgpt'),
            ('https://chatgpt.com/connector/oauth/synthetic-app_123', 'chatgpt'),
            ('https://claude.ai/api/mcp/auth_callback', 'claude'),
            ('https://vibecode.bitrix24.tech/api/connectors/mcp-servers/oauth/callback', 'bitrix-cowork'),
        ]:
            with self.subTest(app=app):
                self.assertEqual(client.oauth_hint({'client_name': 'Cursor'}, callback),
                                 {'name': app, 'source': 'oauth'})
                self.assertEqual(client.oauth_hint({'redirect_uris': [callback]}),
                                 {'name': app, 'source': 'registered_uri'})

    def test_unknown_callback_does_not_identify_a_service(self):
        for uri in ('http://chatgpt.com/connector/oauth/sample', 'https://chatgpt.com/other',
                    'https://example.invalid/connector/oauth/chatgpt', 'http://localhost:9000/callback',
                    'https://claude.ai/api/mcp/auth_callback?x=sample', 'https://chatgpt.com/connector/oauth/'):
            self.assertEqual(client.oauth_hint({}, uri), {})
        self.assertEqual(client.oauth_hint({'client_name': 'GigaCowork'}, 'http://localhost/cb'),
                         {'name': 'gigacowork', 'source': 'registration'})

    def test_allowlisted_products_and_titles(self):
        for raw, label in [('Claude Code', 'Claude Code'), ('Claude Desktop', 'Claude'),
                           ('GigaCode', 'GigaCode'), ('Cursor', 'Cursor'), ('OpenClaw', 'OpenClaw'),
                           ('CODEX_CLI_RS', 'Codex'), ('OpenCode', 'OpenCode'), ('vscode', 'VS Code')]:
            with self.subTest(app=raw):
                info = NS(name='mcp-client', title=raw, version='1.2.3')
                self.assertEqual(client.display(self.resolve(info))[0], label + ' 1.2.3')
        meta = NS(model_extra={'io.modelcontextprotocol/clientInfo': {'name': 'Claude Code'}})
        self.assertEqual(client.display(self.resolve(meta=meta))[0], 'Claude Code')

    def test_arbitrary_text_and_browser_names_are_not_recorded(self):
        for name in ['Employee <private@example.invalid>', 'ChatGPT-sample', 'my-codex', ['codex'], None]:
            value = self.resolve({'name': name, 'version': '2.0'}, agent='Mozilla/5.0 (ChatGPT)')
            self.assertEqual(value, {'name': 'unknown', 'version': ''})
        self.assertEqual(self.resolve({'name': 'cursor', 'version': '1.2 private'}), {'name': 'cursor', 'version': ''})
        self.assertEqual(client.agent_hint('Codex/4.5.6 extra'), {})
        self.assertEqual(client.safe_hint({'name': 'cursor', 'source': 'oauth', 'extra': 'private'}),
                         {'name': 'cursor', 'source': 'oauth'})

    def test_different_signals_never_mix_products_and_versions(self):
        direct = NS(name='Codex', version='3.0')
        oauth = {'name': 'chatgpt', 'source': 'oauth'}
        self.assertEqual(self.resolve(direct, hint=oauth), dict(oauth, version=''))
        self.assertEqual(self.resolve(NS(name='ChatGPT', version='4'), hint=oauth), dict(oauth, version='4'))
        weaker = {'name': 'claude', 'source': 'registration'}
        self.assertEqual(self.resolve(direct, hint=weaker), {'name': 'codex', 'version': '3.0'})
        self.assertEqual(self.resolve(agent='generic/1')['name'], 'unknown')

    def test_no_hint_for_web_or_historical_events_without_data(self):
        self.assertEqual(client.journal_text({}), ('—', ''))
        self.assertEqual(client.journal_text({'mcp_client': None}), ('—', ''))
        self.assertEqual(client.journal_text({'mcp_client': {'name': 'codex', 'version': '2'}})[0], 'Codex 2')
        for raw in [[], None, {'name': 'unknown'}, {'name': []}, {'name': 'claude', 'source': 'private'}]:
            self.assertEqual(client.display(raw)[0], 'Не определено')
        self.assertEqual(client.current()['name'], 'unknown')

    def test_refresh_never_contacts_external_metadata_or_fails_for_missing_registration(self):
        with patch.object(auth, 'decode_oauth_client', side_effect=ValueError) as lookup:
            self.assertEqual(auth._refresh_client_hint({}, 'https://client.example/metadata'), {})
            self.assertEqual(auth._refresh_client_hint({'mcp_client': {}}, 'gateway-client.sample'), {})
            lookup.assert_not_called()
            self.assertEqual(auth._refresh_client_hint({}, 'gateway-client.sample'), {})
            lookup.assert_called_once()
