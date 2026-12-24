"""Application registry, available in the personal Bitrix panel only."""
from asyncio import to_thread
from html import escape
import secrets
from urllib.parse import parse_qs, urlencode
from uuid import uuid4

import psycopg
from starlette.requests import Request
from starlette.responses import HTMLResponse, RedirectResponse, Response

from gateway_mcp.config import public_url
from gateway_mcp.routes.admin_ui import admin_shell
from gateway_mcp.routes.platforma_onboarding import COOKIE, _cookie, _csrf, _hidden
from gateway_mcp.services import application_registry as svc, corporate_access
from gateway_mcp.services.auth import auth_enabled
from gateway_mcp.services import registry_discovery as discovery, registry_guide, registry_notices
from gateway_mcp.web import web_actor

PATH = '/platforma/applications'
CSS = """<style>
.reg{display:grid;gap:20px;min-width:0;overflow-wrap:anywhere;color:var(--ak-ink)}
.reg *{min-width:0}.reg h1,.reg h2,.reg h3,.reg p{margin:0}.reg h1{font-size:clamp(25px,3vw,34px);line-height:1.15}
.reg h2{font-size:20px;line-height:1.3}.reg p,.reg small,.reg time{color:var(--ak-note);line-height:1.55}
.reg small,.reg time{font-size:13px}.reg a{color:var(--ak-blue);font-weight:600}
.reg a.button{background:var(--ak-blue);color:white}.reg button{white-space:normal;line-height:1.25}
.r-bar,.r-pair,.r-nav,.r-status,.r-check,.r-filter{display:flex;align-items:center;gap:12px;flex-wrap:wrap}
.r-bar,.r-pair{justify-content:space-between}.r-bar>div{display:grid;gap:6px}
.r-nav{border-bottom:1px solid var(--ak-rule);gap:24px}.r-nav a{padding:10px 0;text-decoration:none;color:var(--ak-note)}
.r-nav a[aria-current]{color:var(--ak-blue);box-shadow:inset 0 -3px var(--ak-blue)}
.r-grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,324px),1fr));gap:16px}
.r-card{background:white;border:1px solid var(--ak-rule);border-radius:16px;padding:21px;display:grid;gap:14px;align-content:start}
.r-card h2 a{color:var(--ak-ink);text-decoration:none}.r-card h2 a:hover{text-decoration:underline}
.r-project{grid-template-rows:auto auto 1fr auto auto}.r-meta{border-top:1px solid var(--ak-rule);padding-top:12px}
.r-pill{font-size:13px;line-height:1.4;padding:5px 11px;font-weight:600;background:#edf2fa;color:#3e5576;border-radius:20px}
.r-live,.r-ok{background:#dff7ef;color:#11614e}.r-testing,.r-wait{background:#fff1d5;color:#8b4e08}
.r-building,.r-ready{background:#e5efff;color:#164db0}.r-notice{background:#eef6ff;border-color:#cddff8}
.r-filter input{flex:2 1 200px}.r-filter select{flex:1 1 160px}.reg label{display:grid;gap:6px;font-size:14px;font-weight:600}
.reg input,.reg select,.reg textarea{font:inherit;background:white;color:var(--ak-ink);padding:11px;border:1px solid #aebed3;border-radius:9px;width:100%}
.reg textarea{resize:vertical}.reg label.r-check{display:flex;flex-wrap:nowrap;align-items:flex-start;font-weight:400}
.reg input[type=checkbox]{width:19px;height:19px;margin:2px 0;min-height:0;flex-shrink:0}
.reg summary{cursor:pointer;color:var(--ak-blue);font-weight:600}.reg details[open] summary{margin-bottom:14px}
.r-stack{display:grid;gap:14px}.reg form>button{justify-self:start}.reg code{white-space:normal;word-break:break-all}
.r-kicker{font-weight:700;color:var(--ak-blue);font-size:12px;letter-spacing:.1em;text-transform:uppercase}
.reg a:focus-visible,.reg button:focus-visible{outline:3px solid #e08b14;outline-offset:3px}
@media(max-width:600px){.r-card{padding:16px}.reg .r-nav{gap:15px}.reg .r-nav a{font-size:14px}}
.reg .r-overview,.reg .r-request{background:linear-gradient(120deg,#f3f8ff,#fff 85%);border-color:#cddff8}
.r-numbers{display:grid;grid-template-columns:repeat(4,1fr);gap:12px}
.r-numbers>div{background:white;border:1px solid var(--ak-rule);border-radius:13px;display:grid;gap:3px;padding:14px}
.r-numbers strong{font-size:30px;color:var(--ak-blue);line-height:1.15}.r-numbers b{font-size:15px}
.r-numbers>div:last-child strong{color:#955507}.r-facets{display:flex;flex-wrap:wrap;gap:8px}
.reg .r-facets a{line-height:1.2;padding:8px 13px;border:1px solid var(--ak-rule);border-radius:20px;text-decoration:none;background:white;color:var(--ak-note);font-size:14px}
.reg .r-facets a[aria-current]{background:var(--ak-ink);color:white}.reg .r-hit{gap:12px}
.reg .r-request form:last-child button{background:white;color:var(--ak-blue);border:1px solid #c5d5ef}
.reg .r-request .r-grid{grid-template-columns:repeat(auto-fit,minmax(min(100%,210px),1fr))}
.reg .r-hit form button{background:#edf4ff;color:#174eaa;border:0}
.reg .r-hit details form button{background:var(--ak-blue);color:white}
.reg .r-guide textarea[readonly]{line-height:1.55;background:#f8faff}
@media(max-width:780px){.r-numbers{grid-template-columns:repeat(2,1fr)}.r-numbers>div{padding:10px}}
</style>"""


def e(value):
    return escape(str(value), quote=True)


def when(value):
    from datetime import timezone, timedelta
    return value.astimezone(timezone(timedelta(hours=3))).strftime('%d.%m.%Y · %H:%M МСК')


def url(**params):
    return PATH + '?' + e(urlencode(params))


def person(name, subject):
    return e(name) + ' · № ' + e(subject.rsplit(':', 1)[-1])


def badge(stage):
    return f'<span class="r-pill r-{e(stage)}">{e(svc.STAGES[stage])}</span>'


def options(items, selected):
    return ''.join(f'<option value="{e(k)}"'+(' selected' if k == selected else '')+f'>{e(v)}</option>'
                   for k,v in items.items())


def form(token, action, row, button, body=''):
    hidden = _hidden('csrf', token) + _hidden('action', action)
    if row:
        hidden += _hidden('id',row['id']) + _hidden('revision',row['revision'])
    return (f'<form class="r-stack" method="post" action="{PATH}/action">'+hidden+body+
            f'<button type="submit">{e(button)}</button></form>')


def check(text):
    return '<label class="r-check"><input name="confirm" type="checkbox" value="yes" required>'+e(text)+'</label>'


def edit(actor, token, row=None):
    v = row or dict(title='', purpose='', version='v1', stage='draft', origin='unknown', proposed_id='')
    locked = ' readonly' if v.get('linked_id') else ''
    body = f"""<label>Название приложения<input name="title" value="{e(v['title'])}" required maxlength="120"></label>
    <label>Для кого и какую задачу решает
    <textarea rows="4" name="purpose" maxlength="1200" required placeholder="Можно вставить описание из чата. Уберите ключи, пароли и данные клиентов.">{e(v['purpose'])}</textarea></label>
    <div class="r-grid"><label>Версия приложения<input name="version" value="{e(v['version'])}" maxlength="40" required></label>
    <label>Этап работы<select name="stage">{options(svc.STAGES,v['stage'])}</select></label>
    <label>Как создавали<select name="origin">{options(svc.ORIGINS,v['origin'])}</select></label>
    <label>ID приложения в Вайбкоде<input name="proposed_id" maxlength="128" value="{e(v['proposed_id'] or '')}"
    placeholder="Если известен" {locked}></label></div>
    <p>Этап и версия указываются со слов владельца. Сохранение не запускает выкладку и не меняет права.</p>"""
    if row:
        if locked:
            body += '<small>Для замены подтверждённого ID администратор должен снять связь.</small>'
        if row['offered_to']:
            body += '<small>Изменения отменят текущее предложение о передаче.</small>'
        return form(token, 'save', row, 'Сохранить изменения', body)
    body += _hidden('nonce',str(uuid4())) + check('Я, '+actor.login+' · № '+actor.subject.split(':')[-1]+
            ', подтверждаю авторство и беру ответственность за эту карточку.')
    return form(token, 'create', None, 'Зарегистрировать приложение', body)


BUCKETS = {'':'Все записи', 'new':'Новые', 'signals':'По сохранениям', 'waiting':'Ждём ответа',
           'review':'На проверке', 'linked':'Привязаны', 'missing':'Пропали из списка', 'ignored':'Отложены'}


def notice_label(row, channel):
    status = row.get('notice_status')
    if not status:
        return 'Запрос доступен только в личном кабинете.'
    if status == 'queued' and channel != 'ready':
        return 'Отправка приостановлена. Проверьте подключение Битрикс24.'
    if status == 'queued' and row.get('notice_retry'):
        return 'Битрикс24 ограничил отправку. Повторим позже.'
    return {
        'queued':'Личное сообщение в очереди. Запросы за две минуты придут вместе.',
        'sending':'Отправляем личное сообщение.',
        'sent':'Битрикс24 принял личное сообщение.',
        'unknown':'Доставка не подтверждена. Проверьте чат перед повторной отправкой.',
        'limited':'Битрикс24 ограничил отправку. Попытки исчерпаны.',
        'rejected':'Битрикс24 не принял сообщение. Проверьте служебное подключение.',
        'expired':'Истёк срок отправки. Запрос остался в личном кабинете.',
        'cancelled':'Отправка отменена. Проверьте доступ сотрудника.',
    }[status]


def inventory(data,token,query,state):
    stats = data['stats']
    channel = data.get('notice_channel','disabled')
    title = ('Сверка завершена' if data['active'] else 'Подтверждение приостановлено')
    status = (when(data['good']['observed_at']) if data['good'] and data['good']['source']=='vibecode:inventory'
              else 'Расширенная сверка ещё не завершена')
    out = f"""<section class="r-card r-overview"><div class="r-pair"><h2>Что нашёл Вайбкод</h2>
      <span class="r-pill {'r-ok' if data['active'] else 'r-wait'}">{title}</span></div>
      <small>Последние полные данные · {status}</small><div class="r-numbers">"""
    for key,label,description in [('apps','В витрине','Есть ID приложения'),('linked','Привязаны','Связь подтверждена'),
             ('bucket_new','Новые','Ждут назначения'),('bucket_signals','По сохранениям','Отдельные записи')]:
        out+=f'<div><strong>{stats[key]}</strong><b>{label}</b><small>{description}</small></div>'
    out+=f"""</div><p>Для {stats['matched']} приложений удалось сопоставить сервер. Сохранения проверяйте отдельно, среди них бывают дубли.
      Закрытые проекты без сохранений могут отсутствовать в обоих списках.</p></section>"""
    if not data['active']:
        last=data['last']
        message='Нет свежей полной выборки. Проверьте запуск расширенной сверки.'
        if last and last['outcome']!='ok':
            message+=' Последняя попытка · '+when(last['observed_at'])+' · '+e(last['outcome'])
        out+='<section class="r-card r-notice"><p>'+message+'</p></section>'
    out+=f"""<form action="{PATH}" class="r-filter" method="get">
        <input type="hidden" name="view" value="inventory">
        <input type="hidden" name="state" value="{e(state)}">
        <input aria-label="Поиск находок" name="q" type="search" maxlength="120" value="{e(query)}"
         placeholder="Название, владелец или ID"><button>Найти</button>
        <a href="{url(view='inventory')}">Сбросить</a></form><nav class="r-facets">"""
    for key,name in BUCKETS.items():
        total=stats['bucket_'+key] if key else sum(stats['bucket_'+k] for k in BUCKETS if k)
        active=' aria-current="page"' if key==state else ''
        out+=f'<a href="{url(view="inventory",state=key,q=query)}"{active}>{name} · {total}</a>'
    out+='</nav>'
    if not data['entries']:
        out+='<section class="r-card"><h2>Здесь пока нет записей</h2><p>Проверьте фильтр и время последней сверки.</p></section>'
    order=['review','new','waiting','signals','missing','linked','ignored']
    events={'invite':'Запрос авторства','claim':'Авторство подтверждено','reject':'Отказ сотрудника',
            'withdraw':'Запрос отозван','ignore':'Отложено','restore':'Возвращено','found':'Обнаружено',
            'missing':'Нет в выборке','changed':'Изменились сведения','returned':'Снова доступно'}
    if data['events']:
        out+='<details class="r-card"><summary>Последние события</summary>'
        for ev in data['events']:
            who='Сервис' if ev['actor_subject']=='registry-sync' else '№ '+e(ev['actor_subject'].split(':')[-1])
            target=' → № '+e(ev['recipient'].split(':')[-1]) if ev['recipient'] else ''
            out+=f'<p>{when(ev["recorded_at"])} · {who}{target} · {events.get(ev["action"],"Изменение")} · {e(ev["title"])}</p>'
        out+='</details>'
    out+='<div class="r-grid">'
    for r in sorted(data['entries'],key=lambda x:order.index(x['bucket'])):
        key=r['bucket']
        tag='r-ok' if key=='linked' else 'r-ready' if key=='new' else 'r-wait'
        out+=f"""<article class="r-card r-hit"><div class="r-pair"><span class="r-kicker">{discovery.KINDS[r['kind']]}</span>
            <span class="r-pill {tag}">{BUCKETS[key]}</span></div><h2>{e(r['title'])}</h2>
            <div><small>Владелец по данным источника</small><br><strong>{e(r['reported_owner'] or 'Не указан')}</strong></div>
            <small>Последний раз видели · {when(r['seen_at'])}</small>
            <details><summary>Сведения источника</summary><p>{discovery.KINDS[r['kind']]} · ID <code>{e(r['external_id'])}</code>
            <br>Впервые замечено · {when(r['first_seen'])}</p></details>"""
        if key=='signals':
            out+='<p>Возможное совпадение. Проверьте, есть ли действующая карточка. ID приложения не подтверждён.</p>'
        for warning in r['warnings']:
            out+='<p>'+e(warning)+'</p>'
        for p in r['related']:
            out+=f'<a href="{url(id=str(p["id"]))}">Открыть карточку · {e(p["title"])}</a>'
        if r['recipient']:
            out+='<p>'+notice_label(r,channel)+'</p>'
            out+=form(token,'withdraw',r,'Отозвать запрос',check('Отозвать запрос у сотрудника № '+r['recipient'].split(':')[-1]))
        elif r['dismissed']:
            out+=form(token,'restore',r,'Вернуть в работу',_hidden('confirm','yes'))
        elif not r['related']:
            if data['active'] and r['visible']:
                hint = 'Запрос появится только в личном кабинете.'
                if registry_notices.enabled():
                    hint = ('Сотруднику придёт личное сообщение в Битрикс24. Запросы за две минуты придут вместе.'
                            if channel == 'ready' else 'Сообщение останется в очереди до восстановления канала, максимум сутки.')
                out+='<details class="r-meta"><summary>Запросить подтверждение</summary><p>'+hint+'</p>'+form(token,'invite',r,
                    'Отправить запрос' if registry_notices.enabled() else 'Показать сотруднику','<label>Номер сотрудника в Битрикс24<input name="recipient" inputmode="numeric" required></label>'+
                    check('Проверил сотрудника. Ему можно показать название в личном кабинете.'))+'</details>'
            out+=form(token,'ignore',r,'Отложить',_hidden('confirm','yes'))
        out+='</article>'
    return out+'</div>'


def request_card(r,token):
    warning='Администратор затем сверит ID.' if r['kind']=='app' else 'Найдено сохранение. Позже потребуется уточнить ID приложения.'
    return f"""<section class="r-card r-request"><span class="r-kicker">Запрос от администратора</span>
      <h2>{e(r['title'])}</h2><p>Если вы автор, заполните поля и подтвердите создание карточки. {warning}
      Права в Вайбкоде сохранятся.</p>"""+form(token,'claim',r,
        'Подтвердить авторство',f"""<label>Для кого и какую задачу решает
        <textarea name="purpose" rows="2" required maxlength="1200"></textarea></label>
        <div class="r-grid"><label>Версия продукта<input name="version" required maxlength="40"></label>
        <label>Этап<select name="stage">{options(svc.STAGES,'draft')}</select></label>
        <label>Как создавали<select name="origin">{options(svc.ORIGINS,'unknown')}</select></label></div>"""+
        check('Я автор и беру ответственность за эту карточку.'))+form(token,'reject',r,'Это не моё приложение',
        _hidden('confirm','yes'))+'</section>'


def guide(row,data,token):
    text='<section class="r-card r-guide"><div class="r-pair"><h2>Инструкция для коллег</h2><span class="r-pill r-ready">Черновик</span></div>'
    if 'markdown' in data:
        text+=f"""<p>«Документация приложений Акметрон» · {e(data['skill_version'])}. Черновик составлен по карточке и истории.
          Код приложения не проверялся. Публикации в БЗ не было.</p>"""
        if data['stale']:
            text+='<p class="r-pill r-wait">Карточка изменилась. Перепроверьте инструкцию и сохраните её заново.</p>'
        if data['missing']:
            text+='<small>Осталось заполнить · '+e(' · '.join(data['missing']))+'</small>'
        text+='<textarea readonly aria-label="Черновик Markdown" rows="12">'+e(data['markdown'])+'</textarea>'
        text+=f'<a href="{url(id=str(row["id"]),download="guide",revision=row["revision"])}">Скачать черновик (.md)</a>'
    else:
        text+='<p>Шаблон навыка недоступен. Можно сохранить сведения и вернуться к черновику после восстановления доступа.</p>'
    fields=''.join(f'<label>{e(label)}<textarea rows="2" name="{key}" maxlength="480">{e(data["notes"].get(key,""))}</textarea></label>'
                   for key,label in registry_guide.FIELDS.items())
    notice='Сохранение отменит предложение о передаче. ' if row['offered_to'] else ''
    return text+'<details><summary>Дополнить инструкцию</summary><p>'+notice+'Не добавляйте пароли, ключи и данные клиентов.</p>'+form(
        token,'guide',row,'Сохранить сведения','<div class="r-grid">'+fields+'</div>')+'</details></section>'


def listing(data, query, stage, token):
    result = ''.join(request_card(r,token) for r in data.get('requests',()))
    for r in data['invitations']:
        result += (f'<section class="r-card r-notice"><h2>{e(r["title"])}</h2><p>{e(r["owner_name"])} предлагает '
                   'передать вам карточку. Проверьте проект с владельцем. Права в Вайбкоде останутся прежними.</p>'
                   '<div class="r-status">'+form(token,'accept',r,'Принять карточку')+
                   form(token,'decline',r,'Отказаться')+'</div></section>')
    result += f"""<form class="r-filter" action="{PATH}" method="get">
    <input aria-label="Поиск приложений" type="search" name="q" maxlength="120" value="{e(query)}" placeholder="Название, задача, владелец или версия">
    <select aria-label="Этап работы" name="stage"><option value="">Все этапы</option>{options(svc.STAGES,stage)}</select>
    <button>Найти</button><a href="{PATH}">Сбросить</a></form>"""
    rows = data['rows']
    if not rows and data.get('requests') and not query and not stage:
        return result
    if not rows:
        prompt = ('Измените запрос или сбросьте фильтр.' if query or stage else
                  'Добавьте первое приложение. Достаточно названия, назначения и версии. ID можно указать позже.')
        return result + f'<section class="r-card"><h2>Пока ничего не найдено</h2><p>{prompt}</p></section>'
    result += f'<small>Показано карточек · {len(rows)}</small><div class="r-grid">'
    for r in rows:
        state = 'ID подтверждён' if r['linked_id'] else 'Нужна сверка' if r['proposed_id'] else 'ID не указан'
        result += f"""<article class="r-card r-project">
        <div class="r-pair">{badge(r['stage'])}<small>Версия {e(r['version'])}</small></div>
        <h2><a href="{url(id=r['id'])}">{e(r['title'])}</a></h2><p>{e(r['purpose'])}</p>
        <div class="r-meta"><small>Владелец</small><br><strong>{e(r['owner_name'])}</strong></div>
        <div class="r-pair"><small>{state}</small><a href="{url(id=r['id'])}">Открыть →</a></div></article>"""
    return result + '</div>'


def remote_info(item):
    states = {'RUNNING':'сервер запущен','SLEEPING':'спящий режим','STOPPED':'сервер остановлен',
              'PROVISIONING':'идёт подготовка','ERROR':'ошибка сервера',None:'состояние неизвестно'}
    from datetime import datetime
    moments = ''
    for key, label in (('saved_at','Код сохранён'),('deployed_at','Последняя успешная выкладка')):
        if key in item:
            stamp = when(datetime.fromisoformat(item[key])) if item[key] else 'нет данных'
            moments += '<br>'+label+' · '+e(stamp)
    return ('Вайбкод · <strong>'+e(item['title'])+'</strong> · '+e(item['author'] or 'имя не указано')+
            ' · сохранение кода '+e(item['version'] or 'без номера')+' · '+e(states.get(item['status'],'состояние неизвестно'))+
            ' · '+('свои' if item['scope']=='mine' else 'доступные чужие')+moments)


def detail(actor, data, token):
    r = data['row']
    result = f"""<section class="r-card"><div class="r-pair">{badge(r['stage'])}
        <small>Версия {e(r['version'])} · Редакция {r['revision']}</small></div>
        <h2>{e(r['title'])}</h2><p>{e(r['purpose'])}</p>
        <div class="r-grid r-meta"><div><small>Автор при регистрации</small><br>{person(r['author_name'],r['author_subject'])}</div>
        <div><small>Владелец карточки</small><br>{person(r['owner_name'],r['owner_subject'])}</div></div>
        <p>{svc.ORIGINS[r['origin']]} · со слов владельца</p>
        <small>Вайбкод · {e(r['linked_id'] or r['proposed_id'] or 'ID не указан')} · {'связь подтверждена' if r['linked_id'] else 'связь не подтверждена'}</small>
        <small>Номер карточки · {r['id']}</small></section>"""
    if actor.subject == r['owner_subject']:
        if 'guide' in data:
            result += guide(r,data['guide'],token)
        result += '<details class="r-card"><summary>Изменить карточку</summary>'+edit(actor,token,r)+'</details>'
        if r['offered_to']:
            transfer = form(token,'cancel',r,'Отозвать предложение',
                            '<p>Ждём согласия сотрудника № '+e(r['offered_to'].split(':')[-1])+'.</p>')
        else:
            transfer = form(token,'offer',r,'Предложить передачу',
                            '<p>Проверьте номер. Получатель увидит название и ваше имя. После принятия вы потеряете доступ как владелец. Права на само приложение не изменятся.</p>'
                            '<label>Номер сотрудника в Битрикс24<input name="recipient" inputmode="numeric" maxlength="19" required></label>')
        result += '<details class="r-card"><summary>Передать карточку</summary>'+transfer+'</details>'
    if svc.admin(actor) and r['proposed_id']:
        result += '<section class="r-card r-notice"><h2>Связь с Вайбкодом</h2>'
        if data.get('match'):
            result += '<p>'+remote_info(data['match'])+'</p>'
        if r['linked_id']:
            result += form(token,'unlink',r,'Снять связь',check('Убрать подтверждение, сохранив заявленный ID.'))
        elif data.get('match'):
            result += form(token,'link',r,'Подтвердить связь',_hidden('observation',data['observation'])+
                           check('Сверил ID и владельца с источником. Это одно приложение.'))
        else:
            result += '<p>Для подтверждения нужен свежий успешный список с этим ID.</p>'
        result += '</section>'
    result += '<h2>История карточки</h2>'
    for h in data['history']:
        v = h['snapshot']
        check_id = (' · Сверка № '+e(v['observation']['id'])) if v.get('observation') else ''
        result += f"""<details class="r-card"><summary>№ {h['revision']} · {svc.ACTIONS[h['action']]}{check_id} · {e(v['version'])} · {when(h['recorded_at'])}</summary>
        <p>{person(h['actor_name'],h['actor_subject'])} · {svc.STAGES[v['stage']]}</p>
        <strong>{e(v['title'])}</strong><p>{e(v['purpose'])}</p>
        <small>Владелец · {person(v['owner_name'],v['owner_subject'])} · {svc.ORIGINS[v['origin']]} · ID {e(v['proposed_id'] or 'нет')} · {'подтверждён' if v['linked_id'] else 'без подтверждения'}</small></details>"""
    return result


def review(data):
    last, good = data['last'], data['good']
    text = '<section class="r-card r-notice"><h2>Что видит ключ Вайбкода</h2>'
    if not last:
        text += '<p>Сверка ещё не запускалась. Пока можно проверить заполнение карточек.</p>'
    elif not data['usable']:
        text += '<p role="alert">Сверка устарела или не завершилась. Подтверждение новых связей приостановлено.</p>'
        text += f'<small>Последняя попытка · {when(last["observed_at"])} · {e(last["outcome"])}</small>'
    if good:
        if good.get('source') == 'vibecode:selected':
            text += '<p>Сверяем только два выбранных приложения. Остальные карточки в эту проверку не входят.</p>'
        mine = sum(v['scope']=='mine' for v in good['items'].values())
        text += (f'<p><strong>Видно приложений · {len(good["items"])}</strong> · своих {mine} · доступных чужих '
                 f'{len(good["items"])-mine}</p><small>Последняя успешная сверка · {when(good["observed_at"])}</small>')
    text += ('<p>Ключ видит только свои и открытые ему приложения. Пропуск не означает удаление. '
             'Номер сохранения кода и версия работающего приложения могут различаться.</p></section>')
    if good and good.get('source') == 'vibecode:selected':
        text += '<h2>Выбранные приложения · '+('последняя сверка' if data['usable'] else 'прежние данные')+'</h2>'
        for item in good['items'].values():
            text += '<article class="r-card"><p>'+remote_info(item)+'</p></article>'
    text += f'<h2>Требуют проверки · {len(data["issues"])}</h2>'
    for row, key, remote, reasons in data['issues']:
        text += '<article class="r-card"><div class="r-status">'+''.join(
            f'<span class="r-pill r-wait">{e(reason)}</span>' for reason in reasons)+'</div>'
        if row:
            text += (f'<h2><a href="{url(id=row["id"])}">{e(row["title"])}</a></h2>'
                     f'<p>Реестр · {e(row["owner_name"])} · {e(row["version"])} · {svc.STAGES[row["stage"]]}</p>')
        if remote:
            text += '<p>'+remote_info(remote)+'</p>'
        if key:
            text += '<small>ID Вайбкода · <code>'+e(key)+'</code></small>'
        text += '</article>'
    return text


def page(actor, view, project, query, stage, data, token, state=''):
    manager = svc.admin(actor)
    note = 'Все карточки компании' if manager else 'Ваши приложения и предложения о передаче'
    body = f"""<div class="r-bar"><div><span class="r-kicker">Реестр компании</span><h1>Приложения</h1>
    <p>{note}</p></div><a class="button" href="{url(view='new')}">+ Добавить приложение</a></div>"""
    tabs = [('', 'Все карточки' if manager else 'Мои карточки')]
    tabs.append(('requests','Запросы авторства'))
    if manager:
        tabs.extend([('inventory','Обнаруженные приложения'),('review', 'Сверка с Вайбкодом')])
    body += '<nav class="r-nav">' + ''.join(
        '<a href="'+(url(view=v) if v else PATH)+'"'+(' aria-current="page"' if v==view and not project else '')+'>'+name+'</a>'
        for v,name in tabs)+'</nav>'
    if project:
        body += detail(actor,data,token)
    elif view == 'new':
        body += '<section class="r-card"><h2>Новое приложение</h2>'+edit(actor,token)+'</section>'
    elif view == 'review':
        body += review(data)
    elif view == 'inventory':
        body += inventory(data,token,query,state)
    elif view == 'requests':
        body += '<section class="r-card r-notice"><h2>Подтверждение авторства</h2>'
        if not data['active']:
            body += '<p>Ждём свежих данных из Вайбкода. Откройте ссылку позже.</p>'
        elif not data['requests']:
            body += '<p>У вас нет открытых запросов. Возможно, на них уже ответили или администратор их отозвал.</p>'
        else:
            body += '<p>Проверьте каждое приложение. Подтверждение создаст карточку на ваше имя в реестре компании.</p>'
        body += '</section>' + ''.join(request_card(r,token) for r in data['requests'])
    else:
        body += listing(data,query,stage,token)
    return admin_shell(title='Приложения',active='applications',actor=actor,extra_head=CSS,
                       body='<div class="reg">'+body+'</div>',training_reader=not manager,shell_width='1260px')


HEADERS = {'Cache-Control':'no-store','Referrer-Policy':'same-origin','X-Content-Type-Options':'nosniff',
           'X-Frame-Options':'DENY','Content-Security-Policy':"default-src 'none'; style-src 'self' 'unsafe-inline'; "
           "img-src 'self'; font-src 'self'; form-action 'self'; base-uri 'none'; frame-ancestors 'none'"}


async def _payload(request, actor):
    if request.headers.get('origin') != public_url():
        raise PermissionError
    if request.headers.get('content-type','').split(';')[0].strip().lower() != 'application/x-www-form-urlencoded':
        raise ValueError
    body = bytearray()
    async for chunk in request.stream():
        if len(body) + len(chunk) > 20000:
            raise ValueError
        body.extend(chunk)
    values = parse_qs(body.decode(),keep_blank_values=True,strict_parsing=True,max_num_fields=12,errors='strict')
    if any(len(v)!=1 for v in values.values()):
        raise ValueError
    supplied = values.pop('csrf',[''])[0]
    if (not supplied or not secrets.compare_digest(supplied,request.cookies.get(COOKIE,''))
            or not secrets.compare_digest(supplied,_csrf(request,actor))):
        raise PermissionError
    return {k:v[0] for k,v in values.items()}


async def handle(request: Request):
    if not corporate_access.enabled() or not auth_enabled() or request.headers.get('authorization'):
        return HTMLResponse('Нужен личный вход через Битрикс24.',403,headers=HEADERS)
    try:
        actor = await to_thread(web_actor, request)
        if (actor is None and request.method == 'GET' and request.url.path == PATH
                and list(request.query_params.multi_items()) == [('view','requests')]):
            return RedirectResponse('/auth/bitrix24/login?' + urlencode({'next':registry_notices.INBOX}),
                                    303,headers=HEADERS)
        actor = await to_thread(svc.employee,actor)
        if request.method == 'POST':
            action = await _payload(request,actor)
            key = await to_thread(svc.submit,actor,action)
            if action['action'] in ('invite','withdraw','ignore','restore'):
                return RedirectResponse(PATH+'?view=inventory',303,headers=HEADERS)
            return RedirectResponse(PATH+'?id='+str(key) if key else PATH,303,headers=HEADERS)
        p = request.query_params
        view, project, query, stage = (p.get(k,'') for k in ('view','id','q','stage'))
        state=p.get('state','')
        if state not in BUCKETS or (view and project):
            raise ValueError
        data = await to_thread(svc.read,actor,view=view,project=project,query=query,stage=stage,state=state)
        if 'download' in p:
            if p['download']!='guide' or not project:
                raise ValueError
            row=data['row']
            if actor.subject!=row['owner_subject'] or 'markdown' not in data.get('guide',{}):
                raise PermissionError
            if p.get('revision')!=str(row['revision']):
                raise svc.Conflict
            filename=f"application-{row['id']}-r{row['revision']}.md"
            return Response(data['guide']['markdown']+'\n',media_type='text/markdown; charset=utf-8',
                            headers={**HEADERS,'Content-Disposition':f'attachment; filename="{filename}"'})
        token = _csrf(request,actor)
        return _cookie(HTMLResponse(page(actor,view,project,query,stage,data,token,state),headers=HEADERS),token)
    except PermissionError:
        message,status = 'Нет доступа. Откройте Платформу под своей учётной записью Битрикс24.',403
    except svc.Conflict:
        message,status = 'Карточка или сверка изменилась. Откройте её заново и проверьте ID.',409
    except (ValueError, KeyError):
        message,status = 'Проверьте поля и подтвердите действие.',400
    except (psycopg.Error, RuntimeError):
        message,status = 'Реестр временно недоступен. Повторите попытку позже.',503
    return HTMLResponse(f'<p>{message}</p><a href="{PATH}">К приложениям</a>',status,headers=HEADERS)


def register_registry_routes(server):
    server.custom_route(PATH, methods=['GET'], include_in_schema=False)(handle)
    server.custom_route(PATH+'/action', methods=['POST'], include_in_schema=False)(handle)
