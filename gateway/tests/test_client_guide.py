"""Employee setup recipes, personal OAuth and a distinct shared skills path."""
from html import unescape
import os
import unittest
from unittest.mock import patch

from gateway_mcp.routes import client_guide as clients, corporate_ui, platforma_guide


class ClientGuideTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.dict(os.environ, {'GATEWAY_LOGIN_PROVIDER':'bitrix24',
                                                 'GATEWAY_PUBLIC_URL':'https://gateway.example.invalid/'}))
        self.guide = corporate_ui.guide_body()
        self.plain = platforma_guide.content()['documents']['memo']

    def test_clients_discoverable_with_no_javascript(self):
        self.assertIn('Частые вопросы', self.guide)
        self.assertIn('Проверить подключение', self.guide)
        keys = [r[0] for r in clients.recipes()]
        self.assertEqual(len(keys), len(set(keys)))
        self.assertTrue({'chatgpt','chatgpt-desktop','cowork','cowork-personal','claude','claude-code','codex','vscode','other'} <= set(keys))
        for key, name, surface, title, steps, note in clients.recipes():
            self.assertIn('href="#connect-'+key+'"', self.guide)
            self.assertIn('value="connect-'+key+'"', self.guide)
            self.assertEqual(self.guide.count('id="connect-'+key+'"'), 1)
            for value in (title, *steps, note):
                self.assertIn(value, unescape(self.guide))
                self.assertIn(value, self.plain)
            if key in clients.SOURCES:
                self.assertIn(clients.SOURCES[key], self.plain)

    def test_shared_has_its_own_check_and_no_personal_server(self):
        part = self.guide.split('<article id="connect-cowork">')[1].split('</article>')[0]
        self.assertNotIn('gateway_access_profile', part)
        self.assertNotIn('https://gateway.example.invalid/mcp', part)
        self.assertIn('company_skill_list', part)
        self.assertIn('gateway_access_profile', self.guide)
        self.assertNotIn('/company/mcp', self.guide)

    def test_urls_commands_and_recovery(self):
        for text in (unescape(self.guide), self.plain):
            for expected in ('claude mcp add --transport http --scope user platforma https://gateway.example.invalid/mcp',
                             'codex mcp add platforma --url https://gateway.example.invalid/mcp',
                             'codex mcp login platforma','akmetron.bitrix24.ru','OAuth','5 минут',
                             'Продолжить без черновиков','Подтверждение недействительно'):
                self.assertIn(expected, text)
            self.assertNotIn('invalid//mcp', text)

    def test_escaped_address(self):
        with patch.object(clients,'public_url',return_value='https://gateway.example.invalid/<x>'):
            self.assertNotIn('<x>', clients.render())
            self.assertIn('&lt;x&gt;/mcp', clients.render())
