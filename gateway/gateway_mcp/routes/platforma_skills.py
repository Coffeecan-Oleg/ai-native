"""Personal browser upload/rename; MCP remains read-only for shared materials."""
from asyncio import to_thread
from html import escape
import hashlib
import json
import secrets
from urllib.parse import parse_qs, urlencode, urlsplit
from uuid import uuid4

from starlette.datastructures import UploadFile
from starlette.exceptions import HTTPException
from starlette.requests import Request
from starlette.responses import HTMLResponse, JSONResponse, PlainTextResponse, RedirectResponse, Response

from gateway_mcp.config import public_url
from gateway_mcp.routes.admin_ui import admin_shell
from gateway_mcp.routes import employee_tasks as workspace
from gateway_mcp.services import corporate_access, skill_workspace, skill_packages
from gateway_mcp.services.auth import auth_enabled
from gateway_mcp.services.employee_tasks import TOPICS, scenario_for, topic_for
from gateway_mcp.services.policy import has_scope
from gateway_mcp.routes.platforma_onboarding import COOKIE, _csrf, _cookie, _hidden
from gateway_mcp.services import corporate_skills, platforma_onboarding as onboarding, skill_library, skill_lifecycle
from gateway_mcp.services.observability import audit_event
from gateway_mcp.web import login_redirect, web_actor

PATH = '/platforma/skills'
MAX_BODY = skill_library.MAX_PACKAGE + 16384
CSS = '''<style>
.stack{grid-template-columns:minmax(0,1fr)}.stack>*{min-width:0}
.skills-head{display:flex;align-items:center;justify-content:space-between;gap:20px;flex-wrap:wrap}
.skill-code{overflow-wrap:anywhere;white-space:normal}
.skill-form{max-width:760px}.skill-form label{display:block;margin:20px 0}.skill-form input:not([type=checkbox]),.skill-form textarea{width:100%;box-sizing:border-box}
.skill-form .skill-check{display:flex;gap:12px;align-items:flex-start}.skill-check input{width:20px;min-height:20px;flex:none}
.skill-material{white-space:pre-wrap;overflow-wrap:anywhere;max-height:600px;overflow:auto;line-height:1.6;padding:20px;background:var(--color-surface-muted);border:1px solid var(--color-border);border-radius:8px}
.skill-files{display:flex;gap:12px;flex-wrap:wrap;margin:20px 0}.skill-call{width:100%;box-sizing:border-box;min-height:80px}
.skill-warning{padding:16px;border-left:4px solid var(--color-accent);background:var(--color-surface-muted);line-height:1.6;margin:20px 0}
.skill-acceptance details{margin-top:16px;padding:16px;border:1px solid var(--color-border);border-radius:8px}.skill-acceptance summary{font-weight:600;cursor:pointer;line-height:1.5}.skill-acceptance textarea{min-height:160px}
@media(max-width:560px){.skill-form form,.skill-form input[type=file]{min-width:0;max-width:100%}}
</style>'''


def e(value):
    return escape(str(value), quote=True)


def url(endpoint=PATH, **params):
    return endpoint + ('?' + urlencode(params) if params else '')


def _response(actor, body, status=200, *, nonce=None, active='skill-library'):
    styles = CSS if corporate_access.enabled() else CSS + workspace.STYLES
    result = HTMLResponse(admin_shell(title='Каталог навыков', active=active, actor=actor,
        body=body, extra_head=styles, training_reader=not onboarding.is_owner(actor), shell_width='1320px'), status_code=status)
    result.headers.update({'Cache-Control':'no-store','Referrer-Policy':'same-origin','X-Frame-Options':'DENY',
        'X-Content-Type-Options':'nosniff', 'Content-Security-Policy':"default-src 'none'; style-src 'self' 'unsafe-inline'; img-src 'self'; font-src 'self'; form-action 'self'; frame-ancestors 'none'; base-uri 'none'"})
    if nonce:
        result.headers['Content-Security-Policy'] += f"; script-src 'nonce-{nonce}'"
    return result


async def _actor(request):
    if not skill_library.enabled() or not corporate_skills.enabled():
        raise HTTPException(404)
    actor = web_actor(request)
    if actor is not None:
        if actor.tool_allowlist is not None:
            raise PermissionError('Browser session required')
        await to_thread(skill_library.authorize, actor)
        if onboarding.is_owner(actor):
            await to_thread(onboarding.require_owner, actor)
    return actor


async def _handle(request, operation):
    actor = None
    try:
        actor = await _actor(request)
        if actor is None:
            return login_redirect(PATH)
        response = await operation(request, actor)
        if request.method == 'GET':
            from gateway_mcp.routes.in_app_help import SECTIONS, attach
            return attach(response, actor, SECTIONS.get(request.url.path), nonce=getattr(response, 'copy_nonce', None))
        return response
    except HTTPException as exc:
        return PlainTextResponse('Раздел недоступен. Проверь статус доступа: /join',status_code=exc.status_code)
    except PermissionError:
        if skill_lifecycle.enabled():
            if actor is None:
                return PlainTextResponse('Нужен действующий корпоративный вход.',status_code=403)
            return _response(actor,'<h1>Действие недоступно</h1><p>Нужен действующий корпоративный вход. Черновики доступны автору и владельцу; публикация и архив — владельцу.</p><a href="/join">Мой доступ</a>',403)
        if actor:
            return _response(actor,'<h1>Действие недоступно</h1><p>Нужно действующее одобрение владельца. Переименовывать можно свои загрузки; владелец может переименовать любой навык.</p><a href="/join">Статус доступа</a>',403)
        return PlainTextResponse('Нужно действующее одобрение владельца: /join',status_code=403)
    except (ValueError, TypeError, KeyError) as exc:
        return _response(actor,'<h1>Проверь данные</h1><p>' + e(str(exc)) + '</p><a class="button secondary" href="' + PATH + '">Вернуться в каталог</a>',409)
    except Exception as exc:
        audit_event(event='skill_library_error',actor=actor,system='skill-library',status='error',error=type(exc).__name__)
        return PlainTextResponse('Каталог временно недоступен. Обнови страницу позже.',status_code=503)


async def _body(request):
    origin = request.headers.get('origin')
    base = urlsplit(public_url())
    if origin and origin != base.scheme + '://' + base.netloc:
        raise PermissionError('Origin mismatch')
    raw = bytearray()
    async for chunk in request.stream():
        if len(raw) + len(chunk) > MAX_BODY:
            raise ValueError('Загрузка слишком большая. Допустимо до 2 МиБ.')
        raw.extend(chunk)
    return bytes(raw)


def _check_csrf(request, actor, form):
    supplied = form.get('csrf')
    if not isinstance(supplied,str) or not supplied or not secrets.compare_digest(supplied, request.cookies.get(COOKIE,'')) or not secrets.compare_digest(supplied,_csrf(request,actor)):
        raise PermissionError('CSRF mismatch')


def _bundled():
    return corporate_skills.list_skills()['skills']


async def _catalog(request, actor):
    from gateway_mcp.services import skill_activity
    params = request.query_params
    if (set(params) - {'task', 'q', 'source', 'category', 'layout', 'section'}
            or len(params.multi_items()) != len(params) or 'task' in params and 'q' in params):
        raise ValueError('Некорректный фильтр.')
    query = params.get('task', params.get('q', '')).strip()
    source = params.get('source', 'all')
    category = params.get('category', 'all')
    layout = params.get('layout', 'cards')
    section = params.get('section', 'all')
    if (section not in {'all', 'favorites', 'recent'} or len(query) > 200 or source not in {'all', 'mine', 'uploaded', 'bundled'}
            or category not in {'all', *TOPICS} or layout not in {'cards', 'list'}):
        raise ValueError('Некорректный фильтр.')
    if actor.tool_allowlist is not None or not has_scope(actor, 'skills:read'):
        raise PermissionError('Browser catalogue access required')
    rows = (await to_thread(corporate_skills.list_skills, actor))['skills']
    if section != 'all':
        if not auth_enabled() or 'authorization' in request.headers:
            raise PermissionError
        state = await to_thread(skill_workspace.read, actor, rows)
        visible = skill_workspace.published(rows)
        rows = [visible[k] for k in state[section]]
    body = await to_thread(workspace.catalogue, rows, query, source, category, layout,
                           lifecycle=skill_lifecycle.enabled(), activity=skill_activity.enabled(),
                           owner=onboarding.is_owner(actor), section=section)
    return _response(actor, body, active='skill-library' if section == 'all' else section)


async def _upload_page(request, actor):
    token = _csrf(request,actor)
    body='<h1>Загрузить навык</h1><p>Укажи понятное название и выбери файл. '+('Сначала будет создан черновик, доступный только автору и владельцу.' if skill_lifecycle.enabled() else 'После загрузки навык появится в общем каталоге и MCP.')+'</p>'
    body+='<section class="panel skill-form"><form method="post" enctype="multipart/form-data" action="'+PATH+'/upload">'+_hidden('csrf',token)+_hidden('upload_key',str(uuid4()))
    body+='<label>Понятное название<input name="title" minlength="2" maxlength="120" required placeholder="Например: Разбор заявки техподдержки"></label><label>Файл навыка<input type="file" name="file" accept=".md,.zip" required></label>'
    body+='<p class="small">Markdown UTF-8 или ZIP с одним SKILL.md в корне или в одной папке навыка. В ZIP — до 32 текстовых файлов, каждый до 128 КиБ, всего до 2 МиБ. Бинарные файлы не поддерживаются. До 10 загрузок на автора.</p>'
    consent=('Понимаю, что черновик видят автор и владелец, а опубликованный навык — сотрудники с доступом к Платформе. Материал разрешён к такому использованию, не содержит паролей, ключей или запрещённых к передаче сведений.' if skill_lifecycle.enabled() else 'Понимаю, что файлы будут доступны одобренным участникам песочницы. В них нет паролей, ключей, личных или реальных корпоративных данных.')
    body+='<label class="skill-check"><input type="checkbox" name="shared" value="yes" required><span>'+consent+'</span></label><button>'+('Создать черновик' if skill_lifecycle.enabled() else 'Загрузить в общий каталог')+'</button> <a class="button secondary" href="'+PATH+'">Отмена</a></form></section>'
    return _cookie(_response(actor,body),token)


async def _upload(request, actor):
    raw = await _body(request)
    async def receive():
        return {'type':'http.request','body':raw,'more_body':False}
    replay = Request(request.scope,receive)
    try:
        async with replay.form(max_files=1,max_fields=4,max_part_size=16384) as form:
            if set(form) != {'csrf','upload_key','title','shared','file'} or any(len(form.getlist(k))!=1 for k in form):
                raise ValueError('Некорректная форма загрузки.')
            _check_csrf(request,actor,form)
            if form['shared']!='yes' or not isinstance(form['title'],str) or not isinstance(form['upload_key'],str):
                raise ValueError('Подтверди загрузку в общий каталог.')
            item=form['file']
            if not isinstance(item,UploadFile):
                raise ValueError('Выбери файл навыка.')
            content=await item.read(skill_library.MAX_PACKAGE+1)
            operation=skill_lifecycle.create_draft if skill_lifecycle.enabled() else skill_library.upload
            result=await to_thread(operation,actor,title=form['title'],filename=item.filename or '',content=content,upload_key=form['upload_key'],bundled=_bundled())
    except HTTPException:
        raise ValueError('Не удалось прочитать форму. Выбери один файл до 2 МиБ и обнови страницу.') from None
    audit_event(event='skill_library_uploaded',actor=actor,system='skill-library',status='ok',arguments={'skill_id':result['name'],'revision':result['revision'],'replayed':result['replayed']})
    return RedirectResponse(url(PATH+'/manage' if skill_lifecycle.enabled() else PATH+'/view',id=result['name']),status_code=303)


async def _detail(request, actor):
    params = request.query_params
    if (set(params) - {'id','path','category','source','layout','section'} or len(params.multi_items()) != len(params)
            or params.get('section','all') not in {'all','favorites','recent'}
            or params.get('category','all') not in {'all', *TOPICS}
            or params.get('source','all') not in {'all','mine','uploaded','bundled'}
            or params.get('layout','cards') not in {'list','cards'}):
        raise ValueError('Некорректный адрес карточки.')
    if actor.tool_allowlist is not None or not has_scope(actor, 'skills:read'):
        raise PermissionError('Browser catalogue access required')
    back = {k:params[k] for k in ('category','source','layout','section') if k in params}
    identifier=request.query_params.get('id','')
    path=request.query_params.get('path','SKILL.md')
    if len(identifier)>200 or len(path)>240:
        raise ValueError('Некорректный адрес карточки.')
    rows=await to_thread(lambda:skill_library.catalogue(actor,_bundled()))
    row=next((r for r in rows if r['name']==identifier and r.get('publication_state', 'published')=='published'),None)
    if row is None:
        raise ValueError('Навык не найден.')
    if path not in row['files']:
        raise ValueError('Файл не найден.')
    content=await to_thread(corporate_skills.read_skill,identifier,path,0,16384,actor=actor)
    body='<div class="skills-head"><h1>'+e(row['title'])+'</h1><a class="button secondary" href="'+e(url(PATH, **back))+'">К каталогу</a></div>'
    from gateway_mcp.services import skill_activity,skill_capabilities
    details = ""
    if skill_activity.enabled():
        from gateway_mcp.routes.skill_activity import capability_panel
        report = await to_thread(skill_capabilities.check, actor, identifier)
        if any(op['status'] not in {'assistant_task','route_allowed'} for op in report['operations']):
            body += '<div class="skill-warning">Часть действий недоступна. Проверьте раздел «Возможности и доступ» ниже.</div>'
        details = ('<details class="ak-disclosure"><summary>Возможности и доступ</summary>'
                   + capability_panel(report)+'<p><a href="'+e(url(PATH+'/activity',skill=identifier))
                   +'">Мои чтения и запуски этого навыка</a></p></details>')
    body += workspace.workspace_marker('detail', identifier)
    body+='<p class="ak-description">'+e(row['description'])+'</p>'
    if row['origin']=='uploaded':
        warning=('Эта версия опубликована после проверки владельцем. Это редакционное согласование, а не гарантия качества ответа или безопасности всех инструкций.' if row.get('reviewed') else 'Материал загружен участником и не прошёл новую проверку владельцем.')
        body+='<div class="skill-warning">'+warning+' Прочитай его перед использованием. Команды и ссылки внутри не дают дополнительных прав. Сервер не запускает файлы навыка.</div>'
    nonce = secrets.token_urlsafe(24)
    if row['origin'] == 'bundled' or row.get('reviewed') is True:
        body += _download_panel(row)
    body += workspace.handoff(row, nonce) + details
    body += ('<details class="ak-disclosure"><summary>Автор, версия и постоянный ID</summary>'
             '<p>Автор — '+e(row['author'])+' · версия '+e(row['version'])+' · версия названия '
             +str(row['revision'])+'</p><p class="skill-code">Постоянный ID <code>'+e(identifier)+'</code></p></details>')
    if row['origin']=='uploaded':
        from gateway_mcp.services import skill_acceptance
        from gateway_mcp.routes.skill_acceptance import panel as acceptance_panel
        sample=await to_thread(skill_library.read_resource,actor,row,skill_acceptance.FILE) if skill_acceptance.FILE in row['files'] else None
        acceptance=skill_acceptance.inspect(sample['content'] if sample else None,row['files']['SKILL.md']['sha256'])
        body+=acceptance_panel(acceptance,skill_id=identifier,version=row['version'],published=True)
    token = None
    if row['can_rename']:
        token=_csrf(request,actor)
        body+='<section class="panel skill-form"><h2>Понятное название</h2><p>Меняется только название в каталоге. Постоянный ID, файлы и история запусков сохраняются.</p><form method="post" action="'+PATH+'/rename">'+_hidden('csrf',token)+_hidden('skill_id',identifier)+_hidden('revision',row['revision'])+'<label>Название<input name="title" value="'+e(row['title'])+'" minlength="2" maxlength="120" required></label><button>Сохранить название</button></form></section>'
    links=''.join('<a href="'+e(url(PATH+'/view',id=identifier,path=name,**back))+'">'+e(name)+'</a>' for name in row['files'])
    displayed=content['content'] if content['encoding']=='utf-8' else 'Двоичный ресурс встроенного навыка. Читать можно через MCP; предпросмотр в браузере не выполняется.'
    body+='<details class="ak-disclosure"'+(' open' if 'path' in request.query_params else '')+'><summary>Содержимое навыка и файлы</summary><nav class="skill-files">'+links+'</nav><p class="small skill-code">SHA256: '+e(content['sha256'])+'</p><pre class="skill-material">'+e(displayed)+'</pre></details>'
    if skill_lifecycle.enabled() and row['origin']=='uploaded' and (row['is_author'] or onboarding.is_owner(actor)):
        token = token or _csrf(request, actor)
        if row.get('managed'):
            body+='<section class="panel"><a class="button" href="'+e(url(PATH+'/manage',id=identifier))+'">Управлять версиями</a></section>'
        else:
            body+='<section class="panel skill-form"><h2>Управление версиями</h2><p>Этот материал опубликован до введения проверки. Сохраните текущую публикацию в истории, чтобы готовить новые версии. Содержимое и доступ сотрудников при этом не изменятся.</p><form method="post" action="'+PATH+'/manage/action">'+_hidden('csrf',token)+_hidden('skill_id',identifier)+_hidden('revision',row['revision'])+_hidden('action','adopt')+'<button>Управлять версиями</button></form></section>'
    response = _response(actor, body, nonce=nonce)
    response.headers['Content-Security-Policy'] += "; connect-src 'self'"
    response.copy_nonce = nonce
    return _cookie(response, token) if token else response


async def _rename(request, actor):
    raw=await _body(request)
    if len(raw)>4096 or request.headers.get('content-type','').split(';')[0]!='application/x-www-form-urlencoded':
        raise ValueError('Некорректная форма названия.')
    values=parse_qs(raw.decode('utf-8'),keep_blank_values=True,max_num_fields=5)
    if set(values)!={'csrf','skill_id','revision','title'} or any(len(v)!=1 for v in values.values()):
        raise ValueError('Некорректная форма названия.')
    form={k:v[0] for k,v in values.items()}
    _check_csrf(request,actor,form)
    result=await to_thread(skill_library.rename,actor,skill_id=form['skill_id'],title=form['title'],expected_revision=int(form['revision']),bundled=_bundled())
    audit_event(event='skill_library_renamed',actor=actor,system='skill-library',status='ok',arguments={'skill_id':result['name'],'revision':result['revision']})
    return RedirectResponse(url(PATH+'/view',id=result['name']),status_code=303)


def _personal_items(rows):
    # No uploaded prompts, file contents, authors or search terms in the workspace payload.
    result = []
    for key, row in skill_workspace.published(rows).items():
        slug = topic_for(row)
        item = dict(id=key, title=row['title'], slug=slug, topic=TOPICS[slug][0])
        if row['origin'] == 'bundled':
            item.update(workspace.prompt_fields(row))
            scenario = scenario_for(row)
            if scenario:
                item['action'] = scenario.action
                item['outcome'] = workspace.OUTCOMES.get(key, scenario.materials)
        result.append(item)
    return result


async def _personal(request):
    from gateway_mcp.routes.in_app_help import _unique
    headers = {'Cache-Control': 'private, no-store', 'X-Content-Type-Options': 'nosniff',
               'Cross-Origin-Resource-Policy': 'same-origin'}

    def reply(data, status=200):
        return JSONResponse(data, status_code=status, headers=headers)

    try:
        if (not corporate_access.enabled() or not auth_enabled() or request.query_params
                or 'authorization' in request.headers or request.headers.getlist('x-platforma-workspace') != ['1']
                or request.headers.get('sec-fetch-site', 'same-origin') != 'same-origin'):
            raise PermissionError
        actor = await _actor(request)
        if not actor:
            raise PermissionError
        if request.method == 'POST':
            base = urlsplit(public_url())
            if request.headers.getlist('origin') != [base.scheme + '://' + base.netloc]:
                raise PermissionError
            if request.headers.getlist('content-type') != ['application/json']:
                raise ValueError
            raw = bytearray()
            async for chunk in request.stream():
                if len(raw) + len(chunk) > 2048:
                    raise ValueError
                raw.extend(chunk)
            form = json.loads(raw.decode('utf-8'), object_pairs_hook=_unique)
            if not isinstance(form, dict) or set(form) != {'action', 'ids', 'csrf'}:
                raise ValueError
            _check_csrf(request, actor, form)
        rows = (await to_thread(corporate_skills.list_skills, actor))['skills']
        if request.method == 'POST':
            await to_thread(skill_workspace.save, actor, rows, form['action'], form['ids'])
            return reply({'saved': True})
        state = await to_thread(skill_workspace.read, actor, rows)
        token = _csrf(request, actor)
        return _cookie(reply(dict(state, items=_personal_items(rows), csrf=token)), token)
    except (HTTPException, PermissionError):
        return reply({'error': 'access'}, 403)
    except (TypeError, ValueError, RecursionError):
        return reply({'error': 'invalid'}, 400)
    except Exception:
        return reply({'error': 'unavailable'}, 503)


def _download_panel(row):
    files = row['files']
    if not files or any('sha256' not in spec or 'bytes' not in spec for spec in files.values()):
        return ''
    link = url(PATH+'/download', id=row['name'], pin=skill_packages.pin(row))
    prep = ''.join('<li>'+e(note)+'</li>' for note in skill_packages.needs(row))
    return ('<section class="panel ak-package"><h2>Файлы навыка</h2>'
            '<p>Версия '+e(row['version'])+' · Файлов в архиве — '+str(len(files))+'</p>'
            + ('<strong>Что понадобится</strong><ul>'+prep+'</ul>' if prep else '') +
            '<p>Если помощник может получить пакет через MCP, скачивать его вручную не нужно. '
            'Для работы на компьютере распакуйте ZIP целиком. Проверьте скрипты перед запуском.</p>'
            '<a class="button secondary" id="ak-zip" download="'+e(row['name'])+'.zip" href="'+e(link)+'">Скачать ZIP</a> '
            '<span role="status" id="ak-zip-state"></span></section>')


async def _download(request):
    headers = {'Cache-Control':'private, no-store', 'X-Content-Type-Options':'nosniff',
               'Referrer-Policy':'no-referrer', 'Cross-Origin-Resource-Policy':'same-origin'}
    try:
        if ('authorization' in request.headers or
                request.headers.get('sec-fetch-site', 'same-origin') not in ('same-origin', 'none')):
            raise PermissionError
        actor = await _actor(request)
        if actor is None or actor.tool_allowlist is not None or not has_scope(actor, 'skills:read'):
            raise PermissionError
        params = request.query_params
        if set(params) != {'id','pin'} or len(params.multi_items()) != 2:
            raise PermissionError
        def build():
            rows = skill_library.catalogue(actor, _bundled())
            row = next((r for r in rows if r['name'] == params['id']), None)
            if not row or skill_packages.pin(row) != params['pin']:
                raise PermissionError
            data = skill_packages.archive(row, actor=actor)
            audit_event(event='skill_package_download', actor=actor, system='skill-library',
                        status='ok', arguments={'skill_id':row['name'],'version':row['version']})
            return data
        blob = await to_thread(build)
        headers.update({'Content-Disposition':'attachment; filename="'+params['id']+'.zip"',
                        'X-Package-SHA256':hashlib.sha256(blob).hexdigest()})
        return Response(blob, headers=headers, media_type='application/zip')
    except (HTTPException, PermissionError):
        return PlainTextResponse('Проверьте вход и откройте актуальную карточку.',status_code=403,headers=headers)
    except Exception:
        return PlainTextResponse('Пакет не прошёл проверку или недоступен.',status_code=409,headers=headers)


def register_platforma_skill_routes(mcp):
    @mcp.custom_route(PATH+'/download',methods=['GET'],include_in_schema=False)
    async def skill_download(request):
        return await _download(request)

    @mcp.custom_route(PATH+'/personal',methods=['GET','POST'],include_in_schema=False)
    async def skill_personal(request):
        return await _personal(request)

    @mcp.custom_route(PATH,methods=['GET'],include_in_schema=False)
    async def skill_catalog(request):
        return await _handle(request,_catalog)

    @mcp.custom_route(PATH+'/upload',methods=['GET','POST'],include_in_schema=False)
    async def skill_upload(request):
        return await _handle(request,_upload_page if request.method=='GET' else _upload)

    @mcp.custom_route(PATH+'/view',methods=['GET'],include_in_schema=False)
    async def skill_detail(request):
        return await _handle(request,_detail)

    @mcp.custom_route(PATH+'/rename',methods=['POST'],include_in_schema=False)
    async def skill_rename(request):
        return await _handle(request,_rename)
