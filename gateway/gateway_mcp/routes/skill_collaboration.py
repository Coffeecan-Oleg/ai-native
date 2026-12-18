"""Personal browser actions shared by the library and Agora. No MCP write tool."""
from asyncio import to_thread
from difflib import unified_diff
from html import escape
from urllib.parse import parse_qsl
from uuid import uuid4

from starlette.responses import RedirectResponse, PlainTextResponse

from gateway_mcp.routes import platforma_skills as ui
from gateway_mcp.routes.connection_diagnostics import _time
from gateway_mcp.routes.platforma_onboarding import _csrf, _hidden, _cookie
from gateway_mcp.services import skill_collaboration as service, skill_lifecycle
from gateway_mcp.services.auth import auth_enabled
from gateway_mcp.services.observability import audit_event

PATH = ui.PATH + '/collaborate'
TABS = {'idea': 'Предложить улучшение', 'edit': 'Доработать навык',
        'fork': 'Создать свою версию', 'history': 'История изменений', 'rate': 'Оценить навык'}
STATUS = {'pending': 'На проверке', 'declined': 'Отклонено', 'withdrawn': 'Отозвано',
          'published': 'Опубликовано'}
CSS = """<style>
.sc{max-width:1080px;min-width:0;color:#192f4c;overflow-wrap:anywhere;line-height:1.55}
.sc h1,.sc h2{line-height:1.23;margin:12px 0}.sc h2{font-size:22px}
.sc-top,.sc-nav,.sc-row,.sc-votes{display:flex;flex-wrap:wrap;align-items:center;gap:8px 18px}
.sc-top{justify-content:space-between;font-size:15px}.sc .sc-note,.sc-note{color:#455d74;font-size:15px}
.sc-nav{margin:16px 0 24px;border-bottom:1px solid #d1deee;gap:0 20px}
.sc-nav a{font-size:15px;color:#245589;padding:10px 0;text-decoration:none;border-bottom:3px solid transparent}
.sc-nav a:hover,.sc-nav a[aria-current]{color:#154fac;border-color:#1959b8}
.sc-nav a[aria-current]{font-weight:700}
.sc a:focus-visible,.sc-nav a:focus-visible,.sc :is(input,textarea,button,summary):focus-visible{outline:3px solid #1959b8;outline-offset:3px}
.sc .sc-main{max-width:820px}.sc .sc-main p{max-width:74ch}
.sc textarea,.sc input[type=text]{min-width:0;width:100%;margin:7px 0 17px;border-radius:8px;padding:13px;font:inherit;color:#192f4c;background:white;border:1px solid #829bb1;box-sizing:border-box}
.sc textarea{resize:vertical;min-height:110px}.sc .sc-editor{min-height:330px;font-size:16px;line-height:1.55}
.sc label{display:block;color:#192f4c;line-height:1.5}.sc label.sc-check{display:flex;align-items:flex-start;gap:10px;margin:17px 0}
.sc :is(input[type=checkbox],input[type=radio]){width:19px;height:19px;min-height:19px;margin:3px 0;flex:none;accent-color:#1959b8}
.sc .sc-votes label{cursor:pointer;display:flex;align-items:center;gap:9px;padding:10px 15px;border:1px solid #b9c9de;border-radius:8px}
.sc-votes label:has(input:checked){background:#e8f1ff;outline:2px solid #1959b8}
.sc fieldset{margin:22px 0;padding:0;border:0;min-width:0}
.sc legend{font-weight:650;margin-bottom:12px}
.sc .sc-inset{border-left:4px solid #1959b8;background:#edf5ff;margin:18px 0;padding:12px 17px}
.sc .sc-alert{border-color:#a44c22;background:#fff3e7}
.sc .sc-event{padding:18px 0 18px 20px;position:relative;border-left:2px solid #c6d9ef;margin-left:7px}
.sc-event:before{content:'';position:absolute;top:26px;left:-7px;width:12px;height:12px;border-radius:100%;background:#1959b8}
.sc-event p{margin:4px 0}.sc details{margin:18px 0}.sc summary{cursor:pointer;color:#1959b8;font-weight:600}
.sc .sc-diff{border:1px solid #d1deee;border-radius:10px;overflow:auto;max-height:530px;margin:18px 0;background:white}
.sc-diff div{padding:6px 14px;white-space:pre-wrap;overflow-wrap:anywhere}
.sc-diff .plus{background:#e6f7ef;color:#135b46}.sc-diff .minus{background:#fff0eb;color:#86372d}
.sc .sc-prose{white-space:pre-wrap;max-height:420px;overflow:auto}.sc .sc-feedback{border-top:1px solid #d1deee;padding:15px 0}
.sc .sc-feedback p{margin:6px 0}.sc form{margin:15px 0}
.sc .button{white-space:normal;max-width:100%;height:auto}.sc .sc-aside{font-size:14px;color:#455d74}
@media(max-width:620px){.sc-nav{display:grid;grid-template-columns:1fr 1fr;gap:0 6px}.sc-nav a{font-size:14px}.sc .sc-votes label{padding:9px}.sc .sc-votes{gap:7px}.sc .sc-editor{min-height:225px}}
</style>"""


def href(**kwargs):
    return ui.e(ui.url(PATH, **kwargs))


def menu(row, tab=''):
    links = []
    for key, title in TABS.items():
        current = ' aria-current="page"' if key == tab else ''
        target = href(id=row['name'], tab=key, version=row['version'])
        links.append(f'<a href="{target}"{current}>{title}</a>')
    return '<nav class="sc-nav" aria-label="Совместная работа">' + ''.join(links) + '</nav>'


def _start(v, token, op):
    fields = dict(csrf=token, id=v['row']['name'], base=v['base'], op=op)
    return f'<form method="post" action="{PATH}">' + ''.join(_hidden(k, x) for k, x in fields.items())


def _check(name, text):
    return f'<label class="sc-check"><input type="checkbox" name="{name}" value="yes" required><span>{text}</span></label>'


def _end(label, secondary=False):
    style = 'button secondary' if secondary else 'button'
    return f'<button type="submit" class="{style}">{label}</button></form>'


def _text(name, caption, value='', size=1200, editor=False):
    css = 'sc-editor' if editor else 'sc-short'
    return (f'<label><strong>{caption}</strong><textarea name="{name}" class="{css}" '
            f'required minlength="4" maxlength="{size}">\n{escape(value)}</textarea></label>')


def _diff(before, after):
    a, b = before.splitlines(), after.splitlines()
    # Bound worst-case diff work on long line-oriented inputs. Never elide the candidate.
    if len(a) * len(b) > 2_000_000:
        return ('<p>Большой текст. Сравните обе редакции целиком.</p>'
                '<details><summary>Было</summary><p class="sc-prose">' + escape(before) + '</p></details>'
                '<details open><summary>Станет</summary><p class="sc-prose">' + escape(after) + '</p></details>')
    rows = []
    for line in list(unified_diff(a, b, lineterm='', n=2))[2:]:
        if line.startswith('@@'):
            if rows:
                rows.append('<div>…</div>')
            continue
        css = {'+': 'plus', '-': 'minus'}.get(line[:1], '')
        rows.append(f'<div class="{css}">{escape(line)}</div>')
    return ('<div class="sc-diff" aria-label="Сравнение текста">' + ''.join(rows) + '</div>'
            '<details><summary>Весь предложенный текст</summary><p class="sc-prose">' + escape(after) + '</p></details>')


def _history(v):
    row = v['row']
    html = '<h2>История изменений</h2>'
    if v['origin']:
        src = v['origin']
        html += (f'<p>Самостоятельный вариант. <a href="{href(id=src["source_id"],tab="history")}">'
                 f'Исходный навык</a> · версия {ui.e(src["source_version"])}</p>')
    html += (f'<p>Сейчас доступна версия <strong>{ui.e(row["version"])}</strong>. '
             'Здесь показаны совместные правки, опубликованные после запуска раздела.</p>')
    for change in v['changes']:
        url = href(id=row['name'], tab='edit', restore=change['id'], version=row['version'])
        html += (f'<article class="sc-event"><strong>Версия {ui.e(change["version"])}</strong> · '
                 f'{_time(change["published_at"])}<p>{ui.e(change["decision_note"])}</p>'
                 f'<p class="sc-note">Правка — {ui.e(change["author_label"])}. '
                 f'Публикация — {ui.e(change["decision_label"])}.</p>'
                 f'<a href="{url}">Предложить возврат текста {ui.e(change["base_version"])}</a></article>')
    if not v['changes']:
        html += '<p class="sc-inset">Совместных публикаций пока нет. Первую правку можно предложить во вкладке «Доработать навык».</p>'
    return html + '<p class="sc-note">Возврат текста проходит проверку и создаёт новую версию. Остальные файлы сохраняются.</p>'


def _rate(v, token, saved):
    r = v['stats']
    note = (f'Средняя оценка {r["average"]} из 5. Голосов — {r["votes"]}.' if r['votes']
            else 'У этой версии пока нет оценок.')
    html = '<h2>Помог ли навык решить задачу?</h2>'
    if saved and r['mine']:
        html += '<p class="sc-inset" role="status">Спасибо! Ваша оценка сохранена.</p>'
    html += f'<p>{note} Повторная оценка заменит предыдущую.</p>'
    html += _start(v, token, 'rate') + '<fieldset><legend>1 — совсем не помог, 5 — задачу удалось решить</legend><div class="sc-votes">'
    for n in range(1, 6):
        checked = ' checked' if r['mine'] == n else ''
        html += f'<label><input type="radio" name="score" value="{n}" required{checked}>{n}</label>'
    return html + '</div></fieldset>' + _end('Обновить оценку' if r['mine'] else 'Оценить навык')


def _editor(v, token, tab, idea=''):
    row, previous = v['row'], v['previous']
    body = previous['body'] if previous else v['body']
    if tab == 'idea' and not idea:
        return ('<h2>Что можно улучшить?</h2><p>Опишите задачу своими словами. Помощник подготовит дополнение к инструкции по шаблону. '
                'Вы сможете его поправить до отправки.</p>' + _start(v, token, 'suggest') +
                _text('summary', 'Ваше предложение') +
                '<p class="sc-note">Например, «Показывать изменения сроков оплаты, штрафов и гарантий отдельной таблицей». '
                'Текст обрабатывается здесь, без отправки в языковую модель.</p>' + _end('Подготовить правку'))
    if tab == 'fork':
        html = ('<h2>Создать свою версию</h2><p>Ваш вариант получит собственное название и останется в черновиках. '
                'Оригинал сохранится. Для публикации потребуется проверка владельца.</p>' +
                _start(v, token, 'fork') + _hidden('nonce', uuid4()) +
                '<label>Название вашего варианта<input type="text" name="title" minlength="2" maxlength="120" required></label>')
        if v['omitted']:
            html += (f'<details><summary>Файлы, которые нельзя перенести ({len(v["omitted"])})</summary><ul>' +
                     ''.join('<li>' + escape(path) + '</li>' for path in v['omitted']) + '</ul></details>' +
                     _check('text_only', 'Создать вариант только с поддерживаемыми текстовыми файлами. Я проверю ссылки на исключённые материалы.'))
        return (html + _text('body','Текст инструкции', body, 131072, True) +
                _check('ack','Текст можно передать владельцу. В нём нет паролей и личных данных.') + _end('Создать черновик'))
    kind = 'restore' if previous else 'idea' if idea else 'edit'
    summary = f'Вернуть текст версии {previous["base_version"]}' if previous else idea
    html = '<h2>Проверьте предложенное дополнение</h2>' if idea else '<h2>Доработать навык</h2>'
    if idea:
        body = service.suggest(body, idea)
        html += _diff(v['body'], body)
    html += ('<p>Изменения попадут в общий каталог только после проверки. Заголовок и файлы сохранятся.</p>' +
             _start(v, token, 'submit') + _hidden('kind',kind) +
             _text('summary','Что изменится и зачем', summary) + _text('body','Текст инструкции', body, 131072, True))
    return (html + _check('ack','Я проверил правку. Автор и владелец увидят её в разделе «Предложения».') +
            _end('Отправить на проверку'))


def _review(v, token):
    p = v['proposal']
    html = (f'<h2>{STATUS[p["status"]]}</h2><p class="sc-note">{ui.e(p["author_label"])} · '
            f'{_time(p["submitted_at"])} · версия {ui.e(p["base_version"])}</p>'
            f'<p class="sc-inset">{ui.e(p["summary"])}</p>')
    if p['status'] != 'pending':
        html += f'<p>{ui.e(p["decision_label"])} · {_time(p["decided_at"])}</p>'
        if p['decision_note']:
            html += f'<p>{ui.e(p["decision_note"])}</p>'
        if p['status'] == 'published':
            html += f'<a href="{href(id=v["row"]["name"],tab="history")}">Посмотреть историю изменений</a>'
        return html
    if not v['check']:
        html += ('<p class="sc-inset sc-alert">' + service.STALE +
                 '</p><details><summary>Предложенный текст</summary><p class="sc-prose">' +
                 escape(p['instruction']) + '</p></details>')
    else:
        html += ('<h3>Что поменяется</h3><p class="sc-note">Минус — убранные строки. Плюс — добавленные.</p>' +
                 _diff(v['body'], p['instruction']))
        check = v['check']
        html += (f'<h3>Проверка материалов</h3><p>Проверено текстовых файлов — {check["files"]}. '
                 f'Требуют внимания — {check["attention_count"]}.</p>'
                 '<p class="sc-note">Проверяем формат, ссылки и признаки секретов. '
                 'Смысл инструкции и результат на вымышленном примере проверяет владелец.</p>')
        if v['omitted']:
            html += f'<p>Ещё {len(v["omitted"])} файлов остаются в исходном комплекте без изменений. Проверьте их вручную.</p>'
        if check['issues']:
            from gateway_mcp.routes.skill_lifecycle import _review_panel
            panel = _review_panel(check | {'snapshot_revision': 'предложения'}, v['row']['name'], proposal=True)
            html += '<details><summary>Подробности проверки</summary>' + panel + '</details>'
    ident = _hidden('proposal', p['id'])
    if v['owner']:
        if v['check']:
            html += '<p class="sc-inset">После публикации сотрудники получат новую инструкцию по прежнему адресу. Права на сервисы останутся прежними. Если изменится состав доступных операций, проверьте его отдельно.</p>'
            html += (_start(v, token, 'publish') + ident +
                     _text('note', 'Что изменилось для коллег? Этот текст увидят все в истории.', size=500) +
                     _check('ack', 'Я проверил инструкцию, безопасность и результат на примере. Версию можно открыть коллегам.'))
            if v['check']['attention_count']:
                html += _check('issues', 'Замечания проверены вручную. Все необходимые файлы доступны.')
            html += _end('Опубликовать версию ' + ui.e(v['check']['version']))
        html += ('<details><summary>Отклонить с пояснением</summary>' +
                 _start(v, token, 'decline') + ident + _text('note', 'Почему правка не подошла', size=500) +
                 _end('Отклонить', True) + '</details>')
    else:
        html += '<p>Предложение доступно автору навыка и владельцу Платформы. До решения действует прежний текст.</p>'
    if p['author_subject'] == v['subject']:
        html += _start(v, token, 'withdraw') + ident + _end('Отозвать предложение', True)
    return html


def _inbox(items, page):
    body = (f'<section class="sc"><a href="{ui.PATH}">К каталогу</a><h1>Предложения</h1>'
            '<p>Здесь собраны ваши предложения и правки к вашим навыкам. Сначала показаны ожидающие решения.</p>')
    if not items:
        body += '<p class="sc-inset">Предложений пока нет. Откройте любой навык и нажмите «Предложить улучшение».</p>'
    for item in items[:50]:
        link = href(id=item['skill_id'], proposal=item['id'])
        body += (f'<article class="sc-feedback"><strong><a href="{link}">{ui.e(item["title"])}</a></strong> · '
                 f'{STATUS[item["status"]]}<p>{ui.e(item["summary"])}</p>'
                 f'<span class="sc-note">{ui.e(item["author_label"])} · {_time(item["submitted_at"])}</span></article>')
    if page > 1:
        body += f'<a href="{href(page=page-1)}">Предыдущая страница</a> '
    if len(items) > 50:
        body += f'<a href="{href(page=page+1)}">Следующая страница</a>'
    return body + '</section>'


def render(v, token, tab, *, idea='', version='', saved=False):
    row = v['row']
    url = ui.e(ui.url(ui.PATH + '/view', id=row['name']))
    body = (f'<section class="sc"><div class="sc-top"><a href="{url}">К карточке навыка</a>'
            f'<a href="{PATH}">Предложения</a></div><h1>{ui.e(row["title"])}</h1>'
            f'<span class="sc-note">Действующая версия {ui.e(row["version"])}</span>' +
            menu(row, '' if v['proposal'] else tab) + '<div class="sc-main">')
    if version and version != row['version']:
        body += '<p class="sc-inset sc-alert">Навык уже обновился. Здесь открыта свежая версия. Обновите каталог в Агоре.</p>'
    if v['proposal']:
        body += _review(v, token)
    elif tab == 'history':
        body += _history(v)
    elif tab == 'rate':
        body += _rate(v, token, saved)
    else:
        body += _editor(v, token, tab, idea)
    return body + '</div></section>'


async def page(request, actor):
    if not auth_enabled() or 'authorization' in request.headers:
        raise PermissionError
    token = _csrf(request, actor)
    if request.method == 'POST':
        if request.headers.get('content-type','').split(';')[0] != 'application/x-www-form-urlencoded':
            raise PermissionError
        raw = await ui._body(request)
        pairs = parse_qsl(raw.decode(), keep_blank_values=True, strict_parsing=True,
                          max_num_fields=14, errors='strict')
        form = dict(pairs)
        if len(pairs) != len(form) or request.query_params:
            raise ValueError('Некорректная форма.')
        ui._check_csrf(request, actor, form)
        key = form['id']
        if form['op'] == 'suggest':
            v = await to_thread(service.view, actor, key)
            if form['base'] != v['base']:
                raise ValueError(service.STALE)
            if not form['summary'].strip():
                raise ValueError('Опишите идею.')
            return _cookie(ui._response(actor, CSS + render(v, token, 'idea', idea=form['summary'])), token)
        result = await to_thread(service.act, actor, key, form)
        audit_event(event='skill_collaboration', actor=actor, system='skill-library', status='ok',
                    arguments={'skill_id': key, 'action': form['op']})
        target = (ui.url(ui.PATH + '/manage', id=result['draft']) if 'draft' in result
                  else ui.url(PATH, id=key, **result))
        return RedirectResponse(target, status_code=303)
    q = request.query_params
    if not q or list(q.multi_items()) == [('page', q.get('page'))]:
        number = int(q.get('page','1'))
        body = _inbox(await to_thread(service.inbox, actor, page=number), number)
    else:
        tab = q.get('tab', 'idea')
        if (set(q) - {'id','tab','version','proposal','restore','saved'}
                or len(q.multi_items()) != len(q) or tab not in TABS
                or ('restore' in q and tab != 'edit')):
            raise ValueError('Некорректный адрес предложения.')
        v = await to_thread(service.view, actor, q['id'], proposal=q.get('proposal'),
                            restore=q.get('restore'), fork=tab == 'fork')
        body = render(v, token, tab, version=q.get('version'), saved=q.get('saved') == 'yes')
    return _cookie(ui._response(actor, CSS + body), token)


def register(mcp):
    @mcp.custom_route(PATH, methods=['GET', 'POST'], include_in_schema=False)
    async def skill_collaboration(request):
        if not skill_lifecycle.enabled():
            return PlainTextResponse('Not found', status_code=404)
        return await ui._handle(request, page)
