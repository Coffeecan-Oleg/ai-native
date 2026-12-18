import hashlib
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from gateway_mcp.routes import skill_collaboration as ui
from gateway_mcp.services import skill_collaboration as service
from gateway_mcp.services import skill_editions, corporate_skills


class CollaborationTest(TestCase):
    def test_suggestion_is_editable_text(self):
        idea = 'Показать изменения сроков оплаты, штрафов и гарантий таблицей.'
        result = service.suggest('Сравни две редакции.', idea)
        self.assertIn('| Условие | Было | Стало | Что проверить |', result)
        self.assertTrue(result.startswith('Сравни две редакции.'))
        self.assertIn('ориентир', service.suggest('Основной текст', 'Нужен ориентир по срокам'))

    def test_rejects_empty_ideas_and_secret_shapes(self):
        for value in ('\t', 'a'*1201, 'token=synthetic1234', '-----BEGIN PRIVATE KEY-----'):
            with self.assertRaises(ValueError):
                service.suggest('Исходная инструкция', value)

    def test_textarea_and_diff_escape_markup(self):
        text = '</textarea><script>alert(1)</script>'
        for html in (ui._diff('original', text), ui._text('body','Правка',text)):
            self.assertNotIn('<script>', html)
            self.assertIn('&lt;script&gt;', html)

    def test_stable_digest_and_changed_asset(self):
        one = dict(name='example',title='Title',version='1.0',files={'a':{'sha256':'1'},'b':{'sha256':'2'}})
        same = one | {'files': dict(reversed(list(one['files'].items())))}
        self.assertEqual(skill_editions.digest(one), skill_editions.digest(same))
        self.assertNotEqual(skill_editions.digest(one), skill_editions.digest(one | {'files': {'a':{'sha256':'1'}}}))

    def test_preserves_header_and_line_breaks(self):
        header, body = service.split('---\r\nname: test\r\n---\r\n# Title\r\n')
        self.assertEqual(header, '---\nname: test\n---\n')
        self.assertEqual(body, '# Title\n')
        self.assertEqual(service.next_version('1.0.9'), '1.0.10')
        self.assertEqual(service.next_version('custom-r2'), 'custom-r3')

    def test_links_match_agora(self):
        item = ui.menu({'name':'example', 'version':'2.0.1'})
        for tab in ('idea','edit','fork','history','rate'):
            self.assertIn(f'/platforma/skills/collaborate?id=example&amp;tab={tab}&amp;version=2.0.1', item)

    def test_pinned_design_assets_round_trip(self):
        for suffix in ('css', 'html'):
            with TemporaryDirectory() as directory, patch.object(corporate_skills, 'ROOT', Path(directory)):
                expected = b'first\r\nsecond\r\n'
                path = 'example.' + suffix
                folder = Path(directory) / 'fixture'
                folder.mkdir()
                spec = dict(bytes=len(expected), sha256=hashlib.sha256(expected).hexdigest())
                row = dict(name='fixture', version='1.0', files={path: spec})
                (folder / path).write_bytes(b'first\nsecond\n')
                self.assertEqual(corporate_skills._read_bundle(row, 'pack', path)['content'].encode(), expected)
                (folder / path).write_bytes(b'other\nsecond\n')
                with self.assertRaisesRegex(ValueError, 'hash mismatch'):
                    corporate_skills._read_bundle(row, 'pack', path)

    def test_api_actor_denied_before_database(self):
        with patch.object(service.skill_workspace, 'require_employee', side_effect=PermissionError), \
                patch.object(service.library, '_db') as db:
            with self.assertRaises(PermissionError):
                service.act(None, 'example', {'op':'publish'})
            db.assert_not_called()
