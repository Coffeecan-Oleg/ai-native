"""Task selection uses the real browser and MCP search paths with isolated catalogue data."""
import asyncio
from urllib.parse import urlencode
import os
import unittest
from unittest.mock import patch

from starlette.requests import Request

from gateway_mcp.routes import employee_tasks, platforma_skills
from gateway_mcp.services import bitrix_embed, corporate_skills
from gateway_mcp.services.policy import GatewayActor


def row(name, title, description='', **values):
    return {'name': name, 'title': title, 'description': description, 'version': '1.0',
            'origin': 'bundled', **values}


ROWS = [
    row('akmetron-quotation-check', 'Проверка комплектности ТКП'),
    row('meeting-protocol', 'Протоколы встреч'),
    row('akmetron-it-ticket', 'Оформление обращения в ИТ-поддержку'),
    row('uploaded-one', 'Сверка версий договоров', origin='uploaded'),
]
ENV = {'GATEWAY_CORPORATE_SKILLS_ENABLED':'true', 'GATEWAY_PLATFORMA_SKILL_LIBRARY_ENABLED':'true',
       'GATEWAY_LOGIN_PROVIDER':'bitrix24', 'GATEWAY_BRAND':'akmetron'}


class TaskTests(unittest.TestCase):
    def setUp(self):
        self.actor = GatewayActor(subject='test', scopes=('skills:read',))
        self.enterContext(patch.dict(os.environ, ENV))
        self.catalog = self.enterContext(patch.object(corporate_skills, 'list_skills',
                                             return_value={'skills': ROWS}))

    def search(self, query):
        return [s['name'] for s in corporate_skills.search_skills(self.actor, query, 3)['skills']]

    def test_examples_and_rewordings(self):
        pairs = [
            ('Перед отправкой поставщику сравни предложение с требованиями закупки и покажи, чего не хватает', ROWS[0]),
            ('Сверь требования закупки с ТКП и отметь пропуски', ROWS[0]),
            ('Проверь, указана ли в коммерческом предложении обязательная гарантия', ROWS[0]),
            ('Поставщик прислал предложение, сравни его с нашими условиями', ROWS[0]),
            ('Из обсуждения на совещании выпиши решения и поручения', ROWS[1]),
            ('Собери договорённости после встречи', ROWS[1]),
            ('Для техподдержки составь обращение про сбой почты', ROWS[2]),
            ('Помоги составить заявку в ИТ', ROWS[2]),
        ]
        for query, item in pairs:
            with self.subTest(query=query):
                self.assertEqual(self.search(query)[0], item['name'])
        self.catalog.assert_called_with(self.actor)

    def test_negative_and_identifier(self):
        for query in ('Гарантия на чайник', 'Закажи пиццу на дом', 'unknown-skill-17',
                      'Узнай ИНН поставщика по предложению', 'Переведи предложение поставщика на английский'):
            with self.subTest(query=query):
                self.assertEqual(self.search(query), [])
        self.assertEqual(self.search('meeting-protocol'), ['meeting-protocol'])
        self.assertEqual(self.search('Сверка версий договоров')[0], 'uploaded-one')

    def test_visibility_and_origin(self):
        self.catalog.return_value = {'skills': [dict(ROWS[0], publication_state='draft'),
                                    dict(ROWS[2], origin='uploaded', title='Другой материал')]}
        self.assertFalse(self.search('Сравни требования закупки с предложением'))
        self.assertFalse(self.search('Собери договорённости после встречи'))
        self.assertNotIn('пропуск', employee_tasks.handoff(self.catalog.return_value['skills'][1], 'example'))

    def test_entry_points(self):
        html = bitrix_embed.launch_page(self.actor).body.decode()
        self.assertIn('bitrix-frame-status', html)
        self.assertIn('Что нужно сделать?', html)
        self.assertIn('data-ak-workspace="home"', html)
        self.assertIn('Быстрый старт', html)
        self.assertIn('/platforma/skills?section=favorites', html)
        self.catalog.assert_not_called()
        self.assertIn('Проверить подключение моего ИИ', html)
        self.assertNotIn('/admin/users', html)
        self.assertNotIn('employee-task', employee_tasks.overview(GatewayActor(subject='test')))
        with patch.dict(os.environ, {'GATEWAY_CORPORATE_SKILLS_ENABLED':'false'}):
            self.assertNotIn('employee-task', employee_tasks.overview(self.actor))

    def test_shared_skill_prompt_names_the_connector_only_when_configured(self):
        for path in ('', 'fixture'):
            with patch.dict(os.environ, {'GATEWAY_COMPANY_MCP_POLICY_FILE':path}):
                prompt = employee_tasks.prompt_fields(ROWS[0])['prompt']
                self.assertEqual('Акметрон — общие навыки' in prompt, bool(path))
                self.assertEqual('company_skill_read' in prompt, bool(path))
                self.assertIn(ROWS[0]['name'], prompt)
                self.assertNotIn('gateway_access_profile', prompt)

    def test_catalogue_result_handoff_and_missing(self):
        for query, expected in [('Собери договорённости после встречи', 'meeting-protocol'),
                                ('Закажи пиццу', 'Совпадений пока нет')]:
            request = Request({'type':'http','query_string':urlencode({'task':query}).encode()})
            response = asyncio.run(platforma_skills._catalog(request, self.actor))
            html = response.body.decode()
            self.assertIn(expected, html)
            self.assertIn('Посмотреть полный каталог', html)
        detail = employee_tasks.handoff(ROWS[0], 'example')
        self.assertIn('Что подготовить', detail)
        self.assertIn('Как проверить ответ', detail)
        self.assertIn('Скопировать запрос', detail)
        self.assertIn('<script nonce="example">', detail)
        headers = platforma_skills._response(self.actor, detail, nonce='example').headers
        self.assertIn("script-src 'nonce-example'", headers['Content-Security-Policy'])
        self.assertNotIn("'unsafe-inline'", headers['Content-Security-Policy'].split('script-src')[1])
        self.assertNotIn('script-src', platforma_skills._response(self.actor, '').headers['Content-Security-Policy'])

    def test_no_scope_and_escaping(self):
        request = Request({'type':'http','query_string':b'task=test'})
        with self.assertRaises(PermissionError):
            asyncio.run(platforma_skills._catalog(request, GatewayActor(subject='no-read')))
        self.catalog.assert_not_called()
        self.catalog.return_value = {'skills': [row('a', '<img>', '<script>alert(1)</script>')]}
        html = self.catalogue(q='<script>alert(1)</script>')
        self.assertNotIn('<img>', html)
        self.assertIn('&lt;script&gt;', html)

    def test_rejects_mixed_duplicate_or_oversize_filter(self):
        for query in (b'task=x&task=y', b'task=x&q=y', b'task=' + b'a'*201):
            with self.subTest(query=query), self.assertRaises(ValueError):
                asyncio.run(platforma_skills._catalog(Request({'type':'http','query_string':query}), self.actor))


    def catalogue(self, **params):
        req = Request({'type':'http', 'query_string':urlencode(params).encode()})
        return asyncio.run(platforma_skills._catalog(req, self.actor)).body.decode()

    def test_permissions_before_counts_and_search(self):
        self.catalog.return_value = {'skills': ROWS + [
            row('hidden', 'Секрет', publication_state='draft'),
            row('old', 'Удалённый', publication_state='archived')]}
        html = self.catalogue()
        self.assertNotIn('Секрет', html)
        self.assertNotIn('Удалённый', html)
        self.assertEqual(html.count('class="ak-result"'), 4)
        self.assertIn('Все<span>4</span>', html)
        self.assertIn('Совпадений пока нет', self.catalogue(q='hidden'))
        self.catalog.assert_called_with(self.actor)

    def test_topics_source_author_and_layout(self):
        self.catalog.return_value = {'skills': ROWS + [
            row('shared-z', 'Заявка на закупку', origin='uploaded', is_author=True, author='Иванова')]}
        html = self.catalogue(category='purchase', layout='list', source='mine', q='Иванова')
        self.assertIn('<code>shared-z</code>', html)
        self.assertIn('Загрузка без проверки', html)
        self.assertEqual(html.count('class="ak-result"'), 1)
        self.assertIn('source=mine&amp;category=purchase&amp;layout=cards', html)
        self.assertIn('Совпадений пока нет', self.catalogue(source='bundled', q='Иванова'))
        self.assertIn('meeting-protocol', self.catalogue(q='meeting-protocol'))
        self.assertIn('Каталог навыков', self.catalogue(category='other'))

    def test_invalid_controls(self):
        for params in [dict(layout='table'),dict(category='<x>'),dict(source='private'),dict(path='SKILL.md')]:
            with self.subTest(params=params),self.assertRaises(ValueError):
                self.catalogue(**params)
        with self.assertRaises(PermissionError):
            asyncio.run(platforma_skills._catalog(Request({'type':'http','query_string':b''}),
                        GatewayActor(subject='limited',scopes=('skills:read',),tool_allowlist=())))

    def test_all_ten_scenarios_search_with_minimal_metadata(self):
        from gateway_mcp.services.employee_tasks import SCENARIOS, topic_for
        self.assertEqual(len(SCENARIOS),10)
        self.catalog.return_value = {'skills':[row(name, 'Тест') for name in SCENARIOS]}
        for name, example in SCENARIOS.items():
            with self.subTest(name=name):
                self.assertEqual(self.search(example.question)[0],name)
                self.assertNotEqual(topic_for(row(name,'Тест')), 'other')

    def test_uploaded_content_is_escaped_and_not_curated_by_id(self):
        from gateway_mcp.services.employee_tasks import scenario_for, topic_for
        item = row('meeting-protocol','</textarea><img src=x>',origin='uploaded')
        self.assertIsNone(scenario_for(item))
        self.assertEqual(topic_for(item),'other')
        html = employee_tasks.handoff(item, 'test')
        self.assertNotIn('<img src=x>',html)
        self.assertIn('&lt;/textarea&gt;',html)
        self.assertIn('Ничего не отправляй',html)

    def test_navigation_by_role(self):
        from gateway_mcp.routes.admin_ui import _navigation
        employee=_navigation(active='overview',is_admin=False)
        owner=_navigation(active='tasks',is_admin=True)
        self.assertNotIn('/admin/users',employee)
        self.assertIn('/admin?view=tasks',owner)
        self.assertIn('/admin/agents',owner)
        for nav in employee,owner:
            self.assertEqual(nav.count('aria-current="page"'),1)
            self.assertIn('/platforma/connection',nav)

    def test_private_card_cannot_be_opened(self):
        request = Request({'type':'http','query_string':b'id=secret'})
        with patch.object(platforma_skills.skill_library,'catalogue',return_value=[
                row('secret','Скрыт',publication_state='draft')]),patch.object(corporate_skills,'read_skill') as read:
            with self.assertRaises(ValueError):
                asyncio.run(platforma_skills._detail(request,self.actor))
            read.assert_not_called()

    def test_return_preserves_only_validated_filters(self):
        html=self.catalogue(q='протокол',category='docs',source='bundled',layout='list')
        self.assertIn('id=meeting-protocol&amp;source=bundled&amp;category=docs&amp;layout=list',html)
        for q in (b'id=x&category=secret', b'id=x&layout=l', b'id=x&id=y', b'id=x&next=https://example.com'):
            with self.assertRaises(ValueError):
                asyncio.run(platforma_skills._detail(Request({'type':'http','query_string':q}),self.actor))

    def test_copy_and_optional_help_share_only_the_response_nonce(self):
        from gateway_mcp.routes import in_app_help
        response = platforma_skills._response(self.actor, employee_tasks.handoff(ROWS[0], 'one'), nonce='one')
        with patch.object(in_app_help, 'enabled', return_value=True), patch.object(in_app_help, 'eligible', return_value=True):
            result=in_app_help.attach(response,self.actor,'card',nonce='one')
        html=result.body.decode()
        self.assertEqual(html.count('<script nonce="one">'),2)
        self.assertIn("script-src 'nonce-one'",result.headers['content-security-policy'])
        self.assertIn("frame-ancestors 'none'",result.headers['content-security-policy'])
        self.assertEqual(int(result.headers['content-length']),len(result.body))


class IntentTests(unittest.TestCase):
    def both(self, rows, query):
        from gateway_mcp.services import company_library

        ids = [r["name"] for r in corporate_skills.ranked_skills(rows, query)]
        with patch.object(company_library, "_rows", return_value=iter(rows)):
            result = company_library.catalogue({}, query)
        self.assertEqual(ids, [r["id"] for r in result["skills"]])
        return ids

    def test_domain_and_region_together(self):
        rows = [row("all", "Карта целевых заказчиков"),
                row("centre", "Карта целевых заказчиков — ЦФО"),
                row("east", "Карта целевых заказчиков — ДФО")]
        self.assertEqual(self.both(rows, "Кому предложить приборы в Туле"), ["centre"])
        self.assertEqual(self.both(rows, "Куда сбывать приборы во Владивостоке"), ["east"])
        self.assertEqual(self.both(rows, "Где искать заказчиков"), ["all"])
        self.assertEqual(self.both(rows, "Как добраться из Москвы во Владивосток"), [])

    def test_same_intent_in_both_catalogues(self):
        rows = [row("sales", "Анализ зависших сделок"),
                row("money", "Сверка УПД и оплат по выписке", origin="uploaded"),
                row("changes", "Сверка версий договоров"),
                row("brief", "Протоколы встреч")]
        for query, wanted in [
            ("Какие сделки давно стоят на месте", "sales"),
            ("Найди отгрузки, которые ещё не оплачены", "money"),
            ("Что поменяли в договоре", "changes"),
            ("Кто за что отвечает после совещания, какие поручения", "brief"),
        ]:
            with self.subTest(query=query):
                self.assertEqual(self.both(rows, query), [wanted])
        for query in ["Как оплатить парковку", "Уточни ИНН поставщика по договору",
                      "Как изменился договор 48219", "missing-skill-999"]:
            self.assertEqual(self.both(rows, query), [])

    def test_draft_and_private_rows_never_leak_from_intent(self):
        from gateway_mcp.services import company_library
        rows = [row("private", "Протоколы встреч", files={"SKILL.md": {}}),
                row("draft", "Протоколы встреч", publication_state="draft", files={"SKILL.md": {}})]
        query = "Собери поручения после переговоров"
        self.assertEqual(self.both(rows, query), ["private"])
        with patch.object(corporate_skills, "enabled", return_value=True), patch.object(
                corporate_skills, "list_skills", return_value={"skills": rows}):
            policy = {"exclude": ["private"], "bundled": True, "owner_publications": False}
            for phrase in [query, "", "private", "Протоколы встреч"]:
                self.assertEqual(company_library.catalogue(policy, phrase), {"count": 0, "skills": []})

    def test_prefer_single_exact_id_and_title(self):
        rows = [row("another", "Уточнение", "proposal-demo"),
                row("proposal-demo", "Проверка комплектности ТКП")]
        for query in ["proposal-demo", "Проверка комплектности ТКП"]:
            self.assertEqual(self.both(rows, query)[0], "proposal-demo")

    def test_browser_task_and_author(self):
        rows = [row("manager", "Оценка качества менеджеров", author="Ольга")]
        for query in ["Ольга", "Как менеджер провёл разговор"]:
            self.assertEqual(corporate_skills.ranked_skills(rows, query, match_author=True), rows)
