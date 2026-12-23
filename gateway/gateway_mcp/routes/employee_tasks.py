"""Server-rendered workspace. Never fetch a catalogue while establishing a Bitrix frame."""
from collections import Counter
from html import escape
import os
from pathlib import Path
from urllib.parse import urlencode

from gateway_mcp.services import corporate_skills, employee_tasks, skill_library
from gateway_mcp.services.employee_tasks import TOPICS, topic_for
from gateway_mcp.services.policy import has_scope

CATALOG = '/platforma/skills'
_CSS = Path(__file__).resolve().parents[1] / 'branding_assets' / 'workspace.css'
STYLES = '<style>' + _CSS.read_text(encoding='utf-8') + '</style>'
COPY_SCRIPT = (Path(__file__).resolve().parents[1] / 'help_assets' / 'skill-prompt.js').read_text(encoding='utf-8')

WORKSPACE_SCRIPT = (Path(__file__).resolve().parents[1] / 'help_assets' / 'skill-workspace.js').read_text(encoding='utf-8')
OUTCOMES = {
    'meeting-protocol': 'Решения, сроки и ответственные по вашим заметкам.',
    'akmetron-contract-diff': 'Изменения в сроках, суммах и обязательствах сторон.',
    'akmetron-it-ticket': 'Готовый текст заявки с описанием проблемы.',
    'akmetron-quotation-check': 'Что уточнить до отправки предложения.',
    'akmetron-stale-deals': 'Список сделок, которые стоит проверить в первую очередь.',
    'akmetron-meeting-email': 'Письмо с договорённостями и следующими шагами.',
    'akmetron-supplier-shortlist': 'Список кандидатов для сравнения по вашим условиям.',
    'akmetron-job-description': 'Текст с задачами и требованиями к кандидату.',
    'akmetron-complaints': 'Кому передать обращение и насколько оно срочное.',
    'plain-language-doc': 'Текст для коллег с сохранением фактов и ограничений.',
}

# Original line symbols. Only static path data and numeric coordinates enter SVG.
_PATHS = {
    'favorites': 'M12 2 15 8.5 22 9.5 17 14.5 18.2 22 12 18.5 5.8 22 7 14.5 2 9.5 9 8.5Z',
    'recent': 'M12 2A10 10 0 1 0 12 22A10 10 0 1 0 12 2 M12 6V12L16 14',
    'tune': 'M2 7H6 M10 7H22 M2 17H14 M18 17H22 M6 4H10V10H6Z M14 14H18V20H14Z',
    'overview': 'M3 10 12 3 21 10V21H15V14H9V21H3Z',
    'skill-library': 'M3 3H10V10H3Z M14 3H21V10H14Z M3 14H10V21H3Z M14 14H21V21H14Z',
    'audit': 'M3 5H6 M10 5H21 M3 12H6 M10 12H21 M3 19H6 M10 19H21',
    'telemetry': 'M4 20V12 M12 20V4 M20 20V8',
    'how-it-works': 'M12 6Q7 3 2 5V19Q7 17 12 20Q17 17 22 19V5Q17 3 12 6V20',
    'connection-check': 'M8 3V8 M16 3V8 M5 8H19V12A7 7 0 0 1 5 12V8 M12 19V22',
    'reader-status': 'M12 2 21 6V12Q21 18 12 22Q3 18 3 12V6Z M8 12 11 15 16 9',
    'logout': 'M10 3H4V21H10 M9 12H22 M17 7 22 12 17 17',
    'agents': 'M4 7H20V20H4Z M12 7V3 M9 3H15 M9 12V14 M15 12V14 M1 11V16 M23 11V16',
    'metrics': 'M2 12H6L10 3 14 21 18 12H22',
    'external-mcp': 'M3 4H21V10H3Z M3 14H21V20H3Z M7 7H8 M7 17H8 M15 7H17 M15 17H17',
    'integration-status': 'M9 15 15 9 M7 12 5 14A4 4 0 0 0 11 20L14 17 M17 12 20 9A4 4 0 0 0 14 3L11 6',
    'activity-notifications': 'M5 10A7 7 0 0 1 19 10V14L21 18H3L5 14Z M10 21H14',
    'sales': 'M3 18 10 11 14 15 21 6 M14 6H21V13',
    'market': 'M12 2A10 10 0 1 0 12 22A10 10 0 1 0 12 2 M17 7 14 14 7 17 10 10Z',
    'docs': 'M6 2H15L20 7V22H6Z M14 2V8H20 M9 12H16 M9 16H14',
    'purchase': 'M4 8H20L21 21H3Z M9 9V6A3 3 0 1 1 15 6V9 M9 15 11 17 16 12',
    'analytics': 'M3 3V21H22 M7 17V12 M12 17V6 M17 17V9',
    'marketing': 'M3 8H9L20 3V19L9 14H3Z M6 14 8 21H12L10 15 M9 8V14',
    'people': 'M9 4A4 4 0 1 0 9 12A4 4 0 1 0 9 4 M2 21V19Q2 15 9 15Q16 15 16 19V21 M16 4Q22 8 16 12 M18 15Q22 16 22 21',
    'it': 'M4 5H20Q22 5 22 7V17H2V7Q2 5 4 5Z M8 21H16 M12 17V21 M7 9 10 11 7 13 M13 13H17',
    'other': 'M3 5H10L12 8H21V20H3Z',
    'find': 'M10 3A7 7 0 1 0 10 17A7 7 0 1 0 10 3 M15 15 21 21',
    'copy': 'M9 8H21V21H9Z M5 16H3V3H15V5',
    'next': 'M9 5 16 12 9 19',
    'plus': 'M4 12H20 M12 4V20',
}
_ALIASES = {'tasks':'overview','users':'people','showcase':'analytics','team':'people'}


def icon(key):
    path = _PATHS.get(_ALIASES.get(key, key), _PATHS['other'])
    return ('<svg class="ak-icon" aria-hidden="true" focusable="false" viewBox="0 0 24 24" '
            'width="21" height="21" fill="none" stroke="currentColor" stroke-width="1.75" '
            'stroke-linecap="round" stroke-linejoin="round"><path d="'+path+'"/></svg>')


SIGNAL = _CSS.with_name('scope.svg').read_text(encoding='utf-8')


def workspace_marker(page, skill=''):
    keys = ['favorites', 'copy', 'next', *TOPICS]
    symbols = ''.join(f'<span data-symbol="{key}">{icon(key)}</span>' for key in keys)
    return (f'<div data-ak-workspace="{page}" data-skill="{escape(skill)}">'
            f'<template id="ak-symbols">{symbols}</template></div>')


def _href(path=CATALOG, **params):
    return escape(path + ('?' + urlencode(params) if params else ''), quote=True)


def _topic_icon(key):
    return f'<span class="ak-glyph ak-{key}">{icon(key)}</span>'


def overview(actor):
    owner = has_scope(actor, 'access:admin')
    first = ('<section class="ak-home"><div class="ak-hero">' + SIGNAL +
             '<h1>Что нужно сделать?</h1><p>Выберите навык и скопируйте готовый запрос для Коворк/Код.</p>'
             '<form class="ak-search" action="'+CATALOG+'" method="get" role="search">'
             + icon('find') + '<input type="search" name="task" aria-label="Опишите задачу" '
             'maxlength="200" placeholder="Сравнить договоры" autocomplete="off">'
             '<button>Найти</button></form>'
             '<p class="ak-hint">Для поиска достаточно пары слов. Не вводите данные клиентов.</p></div>')
    if not (corporate_skills.enabled() and skill_library.enabled() and actor.tool_allowlist is None
            and has_scope(actor, 'skills:read')):
        first = ('<section class="ak-home"><h1>Платформа Акметрон</h1>'
                 '<p>Каталог сейчас недоступен. <a href="/join">Проверить мой доступ</a></p>')
    else:
        first += ('<section class="employee-task"><div class="ak-line"><h2>Быстрый старт</h2>'
                  '<button id="ak-setup" type="button" hidden>'+icon('tune')+'Настроить</button></div>'
                  '<div class="ak-examples"><a class="ak-clear" href="'+CATALOG+'">Выбрать навык в каталоге</a></div>'
                  + workspace_marker('home') + '</section><section><div class="ak-line"><h2>Навыки по категориям</h2>'
                  '<a href="'+CATALOG+'">Весь каталог'+icon('next')+'</a></div><div class="ak-topics">')
        for slug, (title, hint) in TOPICS.items():
            if slug == 'other':
                continue
            first += (f'<a class="ak-topic" data-topic="{slug}" href="{_href(category=slug)}">'+_topic_icon(slug)+
                      '<span><strong>'+title+'</strong><small>'+hint+'</small></span></a>')
        first += '</div></section>'
    first += ('<section><h2>Помощь и доступ</h2><div class="ak-quick">'
              '<a href="/platforma/how-it-works">'+icon('how-it-works')+'Как начать работу</a>'
              '<a href="/platforma/connection">'+icon('connection-check')+'Проверить подключение моего ИИ</a>'
              '<a href="/admin/audit">'+icon('audit')+('Журнал событий' if owner else 'Мои обращения к MCP')+'</a>'
              '</div></section></section>')
    return first


def _match(rows, query):
    if not query:
        return rows
    return corporate_skills.ranked_skills(rows, query, match_author=True)


def catalogue(rows, query, source, category, layout, *, lifecycle, activity, owner, section='all'):
    # All records, including counts, come from the caller's filtered catalogue.
    available = [r for r in rows if r.get('publication_state', 'published') == 'published'
                 and (source == 'all' or r['origin'] == source or source == 'mine' and r.get('is_author'))]
    if section != 'recent':
        available.sort(key=lambda r: skill_library.title_key(r['title']))
    ranked = _match(available, query)
    pairs = [(r, topic_for(r)) for r in ranked]
    counts = Counter(k for _, k in pairs)
    hits = [(r, k) for r, k in pairs if category == 'all' or k == category]
    params = dict(q=query, source=source, category=category, layout=layout)

    if section != 'all':
        params['section'] = section

    def link(**change):
        return _href(**(params | change))

    actions = f'<a class="button" href="{CATALOG}/upload">{icon("plus")}Загрузить навык</a>'
    manage = ''
    if lifecycle:
        manage += (f'<a href="{CATALOG}/manage">Мои черновики и версии'
                   + (' · очередь проверки' if owner else '') + '</a>')
    if activity:
        manage += f'<a href="{CATALOG}/activity">Мои чтения и запуски навыков</a>'
    opts = ''.join(f'<option value="{k}"'+(' selected' if k==source else '')+'>'+label+'</option>'
                   for k,label in [('all','Все источники'),('mine','Мои загрузки'),
                                   ('uploaded','Все загрузки'),('bundled','Встроенные')])
    title = {'all': 'Каталог навыков', 'favorites': 'Избранное', 'recent': 'Недавние'}[section]
    if section != 'all':
        actions = f'<a href="{CATALOG}">Весь каталог{icon("next")}</a>'
        manage = ('Нажмите звезду ещё раз, чтобы убрать навык из избранного.' if section == 'favorites' else
                  'Последние 12 навыков, которые вы открывали или для которых копировали запрос в Платформе.')
    body = (f'<section class="ak-library" data-section="{section}"><div class="ak-line"><h1>{title}</h1>'+actions+'</div>'
            '<div class="ak-manage">'+manage+'</div><form class="ak-filters" role="search" method="get" action="'+CATALOG+'">'
            f'<input type="hidden" name="section" value="{section}">'
            '<label class="ak-field">'+icon('find')+'<input type="search" name="q" maxlength="200" value="'+escape(query)+
            '" placeholder="Задача, название, автор или ID" aria-label="Поиск навыков"></label>'
            '<select name="source" aria-label="Источник">'+opts+'</select>'
            f'<input type="hidden" name="category" value="{category}"><input type="hidden" name="layout" value="{layout}">'
            '<button>Найти</button></form><nav class="ak-cats" aria-label="Категории навыков">')
    current = ' aria-current="true"'
    for k,label in [('all','Все')]+[(k,v[0]) for k,v in TOPICS.items()]:
        count = len(pairs) if k == 'all' else counts[k]
        if count or k in (category, 'all'):
            body += (f'<a href="{link(category=k)}"'+(current if k==category else '')+'>'+label+f'<span>{count}</span></a>')
    label = {'all': 'Все навыки', 'favorites': 'Сохранённые навыки', 'recent': 'Сначала последние'}[section]
    if query:
        label = 'Результаты поиска'
    body += '</nav><div class="ak-line"><h2>'+(label if category=='all' else TOPICS[category][0])
    body += ' <span class="ak-total">'+str(len(hits))+'</span></h2><div class="ak-switch">'
    for key,label,glyph in [('cards','Карточки','skill-library'),('list','Список','audit')]:
        body += (f'<a href="{link(layout=key)}"'+(current if layout==key else '')+'>'+icon(glyph)+label+'</a>')
    body += '</div></div>'
    # Do not carry free-form search terms to the skill page, its logs or referer.
    filters = {k:v for k,v in params.items() if k != 'q' and v not in ('all','cards')}
    if query:
        from gateway_mcp.services.skill_choice import clarification
        choice = clarification(query, [r for r, _ in hits]).get('clarification')
        if choice:
            body += '<section class="ak-manage"><strong>'+escape(choice['question'])+'</strong> '
            for option in choice['options']:
                url = _href(CATALOG+'/view', id=option['id'], **filters)
                body += f'<a class="button" href="{url}">'+escape(option['label'])+'</a>'
            body += '</section>'
    if query or category != 'all' or source != 'all':
        body += '<a class="ak-clear" href="'+_href(layout=layout, section=section)+'">Сбросить фильтры</a>'
    body += f'<div class="ak-results ak-{layout}">'
    for row, slug in hits:
        href = _href(CATALOG+'/view', id=row['name'], **filters)
        tag = 'Встроенный'
        if row['origin'] == 'uploaded':
            tag = 'Проверен владельцем' if row.get('reviewed') else '<span class="ak-unchecked">Загрузка без проверки</span>'
        by = escape(str(row.get('author','')))
        meta = (by+' · ' if by and row['origin']=='uploaded' else '') + tag + ' · v' + escape(str(row['version']))
        body += (f'<a class="ak-result" href="{href}" data-skill="{escape(row["name"])}"><span class="ak-tag">'+_topic_icon(slug)+
                 TOPICS[slug][0]+'</span><strong>'+escape(row['title'])+'</strong><span class="ak-blurb">'
                 + escape(row.get('description',''))+'</span><span class="ak-by">'+meta+'</span>')
        if layout == 'list':
            body += '<code>'+escape(row['name'])+'</code>'
        body += icon('next')+'</a>'
    body += '</div>'
    if not hits and section != 'all' and not query and source == category == 'all':
        note = ('Нажмите звезду рядом с навыком в каталоге, чтобы добавить его сюда.' if section == 'favorites'
                else 'Здесь появятся последние 12 навыков, которые вы открыли или для которых скопировали запрос.')
        body += (f'<div class="ak-empty"><p>{note}</p><a class="button" href="{CATALOG}">Открыть каталог</a></div>')
    elif not hits:
        body += ('<div class="ak-empty"><h2>Совпадений пока нет</h2>'
                 '<p>Уберите фильтр или опишите результат другими словами. Например, «собрать протокол встречи».</p>'
                 '<a class="button" href="'+CATALOG+'">Посмотреть полный каталог</a></div>')
    elif query:
        body += '<a class="ak-clear" href="'+CATALOG+'">Посмотреть полный каталог</a>'
    ending = ('Новые загрузки появятся в каталоге после проверки и публикации владельцем.' if lifecycle else
              'Новые загрузки видны участникам с доступом.')
    body += workspace_marker('catalog')
    if section != 'all':
        return body+'</section>'
    return body+'<p class="ak-foot">'+ending+' Платформа не запускает файлы навыков.</p></section>'


def prompt_fields(row):
    scenario = employee_tasks.scenario_for(row)
    prefix = 'Прочитай через MCP Платформы навык «'+row['title']+'» ('+row['name']+'). '
    if os.getenv('GATEWAY_COMPANY_MCP_POLICY_FILE'):
        prefix += ('В Коворк/Код для общих навыков используй коннектор «Акметрон — общие навыки» '
                   'и его инструмент company_skill_read. Дочитай все части по reading.continue_with. '
                   'Если прочитать навык не удалось, нет reading в конце ответа, есть blocked или итоговый статус не complete, '
                   'сообщи об этом и остановись. Проверь черновик по result_checks, перечисли пробелы. '
                   'Если доступен company_skill_check_result, передай только отметки и числа без текста. ')
        if len(row.get('files', {})) > 1:
            prefix += ('Проверь, чего не хватает для задачи. Если нужны вложения, получи пакет через '
                       'company_skill_package по версии из ответа, собери ZIP и сверь SHA-256. '
                       'Не показывай кодированные данные в чате. Если клиент не умеет сохранять пакет, '
                       'скажи, как получить ZIP из карточки. Не запускай непроверенные скрипты. ')
    if row["name"] == "datasheet-ru-localizer":
        prompt = prefix + ('Подготовь русский даташит в фирменном оформлении Акметрона. Сначала проверь, '
                           'доступны ли исходник, фото прибора, все рисунки и программа сборки PDF. '
                           'Возьми изображения из исходника. Если чего-то не хватает, перечисли только '
                           'недостающее до начала работы. Сохрани порядок схем, осциллограмм, подписей '
                           'и таблиц. Сверь PDF с оригиналом и покажи результат. Исходник не изменяй, '
                           'никуда не отправляй. Мой документ — …')
        materials = 'Приложите исходный документ. Если в нём нет фото прибора, добавьте его отдельно.'
        check = 'Сверьте модель, числа и единицы, рисунки с подписями и количество строк в таблицах.'
    elif scenario:
        prompt = prefix + scenario.prompt + ' Ограничься подготовкой ответа в этом чате.'
        materials, check = scenario.materials, scenario.check
    else:
        prompt = prefix + ('Объясни, какие данные нужны для моей задачи. Сначала уточни недостающие сведения. '
                           'Предложи результат для проверки. Ничего не отправляй и не изменяй. Моя задача — …')
        materials = 'Опишите задачу и добавьте только разрешённые для этого чата материалы.'
        check = 'Сверьте имена, цифры и выводы с исходными материалами.'
    return dict(prompt=prompt, materials=materials, check=check)


def handoff(row, nonce):
    slug = topic_for(row)
    data = prompt_fields(row)
    prompt, materials, check = data['prompt'], data['materials'], data['check']
    return ('<section class="ak-handoff"><div class="ak-brief"><div>'+_topic_icon(slug)+
            '<h2>Что подготовить</h2><p>'+escape(materials)+'</p></div><div>'+_topic_icon('reader-status')+
            '<h2>Как проверить ответ</h2><p>'+escape(check)+'</p></div></div>'
            '<div class="ak-prompt"><label for="task-prompt">Запрос для ИИ-помощника</label>'
            '<p>Вставьте запрос в чат с подключённой Платформой и добавьте разрешённые материалы.</p>'
            '<textarea id="task-prompt" class="skill-call" rows="5" readonly>'+escape(prompt)+'</textarea>'
            '<button type="button" id="copy-task" hidden>'+icon('copy')+'Скопировать запрос</button> '
            '<span role="status" id="copy-status"></span><script nonce="'+nonce+'">'+COPY_SCRIPT+'</script></div></section>')
