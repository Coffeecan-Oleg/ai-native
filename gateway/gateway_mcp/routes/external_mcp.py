"""Server rendered Bitrix administrator console. No credential fields or raw RPC."""
from asyncio import to_thread
from html import escape
from urllib.parse import parse_qs, urlsplit

from starlette.exceptions import HTTPException
from starlette.responses import HTMLResponse, PlainTextResponse, RedirectResponse

from gateway_mcp.config import public_url
from gateway_mcp.routes.activity_notifications import _check_csrf
from gateway_mcp.routes.admin_ui import admin_shell
from gateway_mcp.routes.platforma_onboarding import _csrf, _cookie, _hidden
from gateway_mcp.services import corporate_access, external_mcp as service
from gateway_mcp.web import login_redirect, web_actor

PATH = "/admin/external-mcp"
HEADERS = {"Cache-Control": "no-store", "Referrer-Policy": "same-origin", "X-Content-Type-Options": "nosniff"}
OUTCOMES = {
    "ok": "Успешно", "limit": "Лимит исчерпан", "started": "Запрос начат", "denied": "Нет доступа",
    "invalid_config": "Проверьте настройки на сервере", "missing_key": "Нет ключа на сервере",
    "no_tools": "Нет согласованных инструментов чтения", "protocol": "Неподдерживаемый ответ",
    "unavailable": "Нет ответа", "provider_error": "Ошибка поставщика", "oversize": "Ответ слишком велик",
    "bad_input": "Проверьте поля и список получателей", "conflict": "Обновите страницу",
    "check_first": "Сначала проверьте связь", "bad_limit": "Проверьте ограничения и стоимость запроса",
    "tool_changed": "Инструмент изменился",
}
ACTIONS = {"add": "Добавление", "disable": "Отключение", "enable": "Настройка доступа",
           "read": "Чтение", "check": "Проверка связи", "refused": "Отказ в чтении"}
CSS = """<style>
.content>.stack{grid-template-columns:minmax(0,1fr)}
.em{color:#152f50;min-width:0;line-height:1.55}.em h1,.em h2,.em h3,.em p{margin:0}
.em h1{font-size:clamp(23px,3vw,32px);line-height:1.2;letter-spacing:-.03em}.em h2{font-size:19px}
.em h3{font-size:15px;margin-bottom:12px}.em p,.em small{color:#50627a;font-size:14px;max-width:76ch}
.em p{margin-top:5px}.em form{margin:0}.em .row{display:flex;align-items:center;gap:12px;flex-wrap:wrap}
.em .spread{justify-content:space-between}.em .panel:not(.pad){padding:0}.em .panel{border:1px solid #d6e0ed;background:white;margin-top:18px;border-radius:14px;overflow:hidden}
.em .pad{padding:21px 24px}.em .strip{background:#edf4fe;border-bottom:1px solid #d6e0ed}
.em .status-tag{font-size:13px;font-weight:650;padding:4px 10px;background:#fff0d9;color:#754308;border-radius:6px}
.em .online{background:#d7f4ec;color:#006250}.em .flat{background:#eef1f6;color:#41546c}
.em .split{display:grid;grid-template-columns:minmax(0,1.3fr) minmax(0,1fr);gap:26px}
.em .limits{border-left:1px solid #dce5ed;padding-left:24px}.em .split label{display:block;color:#193453;font-size:14px;font-weight:600;margin:12px 0 0}
.em label.pick{display:flex;align-items:flex-start;gap:10px;cursor:pointer}.em .pick input{width:18px;min-height:18px;height:18px;margin:2px 0 0;accent-color:#1557b1}
.em .pick small{display:block;font-weight:400}.em input:not([type=checkbox]),.em select{margin-top:5px;max-width:100%;padding:10px 12px;border:1px solid #aebed3;border-radius:7px;min-height:42px;width:100%;background:#fff;font-size:15px;color:#162f51}
.em .foot{border-top:1px solid #dfe7f3;margin-top:18px;padding-top:16px}
.em .btn{min-height:42px;border-radius:7px;padding:10px 16px;background:#1656ad;color:white;border:1px solid transparent;font-size:14px;font-weight:600;cursor:pointer}
.em .btn:hover{background:#0d448a}.em .line{color:#124996;background:white;border-color:#bad1ef}
.em .stop{color:#9e291c;border-color:#f0b5ac;background:#fff}.em .line:hover,.em .stop:hover{background:#f4f7fb}
.em :focus-visible{outline:3px solid #1169c2;outline-offset:3px}.em .qty{font-variant-numeric:tabular-nums;font-weight:700}
.em progress{height:9px;display:block;width:100%;margin:8px 0 6px;accent-color:#08715a}
.em .note{background:#e5f6ef;color:#075c47;border-radius:9px;margin:14px 0 0;padding:12px}
.em .log{overflow:auto}.em .log table{min-width:610px;width:100%;font-size:13px}
.em .log td,.em .log th{text-align:left;padding:10px 14px;border:0;border-bottom:1px solid #e3eaf3;white-space:normal}
.em .log th{background:#f3f7fc;color:#414f68}.em strong,.em small,.em td,.em h2{overflow-wrap:anywhere}
.em details>summary{cursor:pointer;font-size:15px;font-weight:650}.em .add{margin-top:14px}.em .add select{width:auto;margin:0}
.em .pair{display:grid;grid-template-columns:1fr 1fr;gap:10px}
@media(max-width:800px){.em .split{grid-template-columns:1fr;gap:22px}.em .pad{padding:16px}.em .limits{border:0;padding:0}.em .row{gap:9px}.em .pair{grid-template-columns:1fr}.em .btn{white-space:normal}}
@media(max-width:700px){
.em .log table,.em .log tbody,.em .log tr{display:block;min-width:0;width:100%}.em .log thead{display:none}
.em .log tr{border-top:1px solid #d6e0ed;padding:9px 0}
.em .log td{display:grid;grid-template-columns:98px minmax(0,1fr);padding:4px 16px;gap:8px;border:0;text-align:left;width:auto}
.em .log td::before{color:#526984;font-weight:500}.em .log td:nth-child(1)::before{content:"Время МСК"}
.em .log td:nth-child(2)::before{content:"Сервер"}.em .log td:nth-child(3)::before{content:"Сотрудник"}
.em .log td:nth-child(4)::before{content:"Действие"}.em .log td:nth-child(5)::before{content:"Результат"}}
</style>"""


def _start(token, key, revision, action):
    return (f'<form method="post" action="{PATH}">' + _hidden("csrf", token) + _hidden("action", action)
            + _hidden("revision", str(revision)) + (_hidden("key", key) if key else ""))


def _panel(row, entry, token):
    key, rev, valid = row["id"], row["revision"], row["valid"]
    def form(action):
        return _start(token, key, rev, action)

    online = row["enabled"] and valid
    label = entry["label"] if entry else key
    state = "Доступ включён" if online else ("Отключён" if valid else "Нужна проверка")
    check = (form("check") + '<button class="btn line">Проверить связь</button></form>') if entry else ""
    stop = (form("disable") + '<button class="btn stop">Отключить</button></form>') if row["enabled"] else ""
    panel = f"""<section class="panel"><div class="row spread pad strip"><div>
      <div class="row"><h2>{escape(label)}</h2><span class="status-tag {'online' if online else 'flat' if valid else ''}">{state}</span></div>
      <small>{escape(urlsplit(entry['url']).hostname) if entry else 'Адрес убран из списка разрешённых'}{" · Последняя проверка " + row['checked_stamp'] + " МСК" if row['checked_stamp'] else ""}</small>
      </div><div class="row">{check}{stop}</div></div>"""
    if not valid:
        return panel + ('<div class="pad">Проверьте связь, чтобы выбрать доступные действия. '
                        'При неудачной проверке доступ закрывается.</div></section>')
    tools = "".join(
        f'<label class="pick"><input type="checkbox" name="tools" value="{escape(name)}"'
        f'{" checked" if name in row["tools"] else ""}><span>{escape(entry["tools"][name]["title"])}'
        f'<small>{escape(name)} · Поля для передачи — {escape(", ".join(entry["tools"][name]["fields"]) or "нет")}</small>'
        '</span></label>' for name in row["available"])
    return panel + form("enable") + f"""
      <div class="pad"><div class="split"><div><h3>Что можно читать</h3>{tools}
      <div class="foot"><h3>Кому разрешить</h3><small>Укажите хотя бы один список через запятую. Подойдёт совпадение в любом из двух.</small>
      <label>Сотрудники · ID Битрикс24<input name="employees" maxlength="1600" placeholder="Например, 114, 118" value="{escape(', '.join(row['employees']))}"></label>
      <label>Отделы · ID Битрикс24<input name="departments" maxlength="1600" placeholder="Только указанные отделы" value="{escape(', '.join(row['departments']))}"></label></div></div>
      <div class="limits"><h3>Расход за сегодня</h3>
      <div class="row spread"><strong class="qty">{row['used']} из {row['per_day']} запросов</strong><small>до 00:00 МСК</small></div>
      <progress aria-label="Доля суточного лимита" value="{min(row['used'],row['per_day'])}" max="{row['per_day']}"></progress>
      <small>Зарезервировано {row['spent']} коп. из {row['budget']} коп.</small>
      <div class="pair"><label>В минуту<input type="number" name="minute" value="{row['per_minute']}" min="1" max="60" required></label>
      <label>В сутки<input type="number" name="day" value="{row['per_day']}" min="1" max="10000" required></label></div>
      <label>Бюджет на день, коп.<input type="number" name="budget" value="{row['budget']}" min="{entry['kopecks']}" max="10000000" required></label>
      <p>Резерв на одну попытку — {entry['kopecks']} коп. Лимиты общие для сервера. Ошибки поставщика тоже расходуют лимит. Реальную сумму выставляет поставщик.</p>
      </div></div><div class="row spread foot"><small>Новые правила действуют со следующего запроса.</small>
      <button class="btn">{'Сохранить доступ' if online else 'Включить доступ'}</button></div></div></form></section>"""


def render(actor, data, token, result=""):
    catalog, rows, events = data
    options = "".join(f'<option value="{escape(key)}">{escape(entry["label"])}</option>'
                      for key, entry in catalog.items() if not any(r["id"] == key for r in rows))
    add = ""
    if options:
        add = (f'<details class="panel pad" {"open" if not rows else ""}><summary>Добавить сервер</summary>'
               + _start(token, "", 0, "add") +
               f'<div class="row add"><select name="key" aria-label="Разрешённый сервер">{options}</select>'
               '<button class="btn">Добавить отключённым</button></div></form></details>')
    if not catalog:
        add = ('<div class="panel pad"><h2>Пока нет разрешённых серверов</h2>'
               '<p>Для добавления согласуйте адрес и перечень операций с администратором инфраструктуры. '
               'Ключи хранятся на сервере. Вставлять их в браузер не требуется.</p></div>')
    history = "".join(
        f'<tr><td>{e["stamp"]}</td><td>{escape(catalog.get(e["server_id"],{}).get("label",e["server_id"]))}</td>'
        f'<td>№ {escape(e["actor_subject"].rsplit(":",1)[-1])}</td><td>{ACTIONS.get(e["action"],"Запрос")}'
        f' {escape(e["tool"])}</td><td>{OUTCOMES.get(e["outcome"],"Ошибка")}</td></tr>' for e in events)
    log = (f'<div class="log"><table><thead><tr><th>Время МСК</th><th>Сервер</th><th>Сотрудник</th>'
           f'<th>Действие</th><th>Результат</th></tr></thead><tbody>{history}</tbody></table></div>'
           if events else '<div class="pad">Пока нет событий.</div>')
    note = {"check": "Связь проверена. Сверьте права перед включением.", "add": "Сервер добавлен. Проверьте связь.",
            "disable": "Доступ отключён.", "enable": "Права сохранены."}.get(result, "")
    body = ('<div class="em"><h1>Внешние MCP-серверы</h1>'
            '<p>Здесь вы разрешаете сотрудникам читать данные через личное подключение. '
            'Общий каталог навыков работает отдельно.</p>'
            + (f'<div class="note" role="status">{note}</div>' if note else "") + add
            + "".join(_panel(row, catalog.get(row["id"]), token) for row in rows)
            + '<section class="panel"><div class="pad"><h2>Последние события</h2>'
            '<p>До 25 действий. Тексты запросов и ответов здесь не сохраняются.</p></div>' + log + '</section></div>')
    html = admin_shell(title="Внешние MCP-серверы", actor=actor, active="external-mcp",
                       body=body, shell_width="1160px", extra_head=CSS)
    return _cookie(HTMLResponse(html, headers=HEADERS), token)


async def _form(request, actor):
    url = urlsplit(public_url())
    if request.headers.get("origin") not in {None, url.scheme + "://" + url.netloc}:
        raise PermissionError()
    if request.headers.get("content-type", "").split(";")[0] != "application/x-www-form-urlencoded":
        raise ValueError()
    body = bytearray()
    async for part in request.stream():
        body.extend(part)
        if len(body) > 8192:
            raise ValueError()
    fields = parse_qs(body.decode(), keep_blank_values=True, max_num_fields=48, strict_parsing=True)
    if any(len(v) != 1 for k, v in fields.items() if k != "tools"):
        raise ValueError()
    form = {k: v if k == "tools" else v[0] for k, v in fields.items()}
    _check_csrf(request, actor, form)
    required = {"key", "revision", "action", "csrf"}
    if form.get("action") == "enable":
        required |= {"employees", "departments", "tools", "day", "minute", "budget"}
    if set(form) != required or form["action"] not in ("add", "enable", "disable", "check"):
        raise ValueError()
    return form


def register_external_admin(mcp):
    @mcp.custom_route(PATH, methods=["GET", "POST"], include_in_schema=False)
    async def external_admin(request):
        try:
            actor = web_actor(request)
            if actor is None and request.method == "GET":
                return login_redirect(PATH)
            if actor is None or not corporate_access.external_enabled():
                raise PermissionError()
            await to_thread(corporate_access.require_owner, actor)
            if request.method == "GET":
                return render(actor, await to_thread(service.overview, actor), _csrf(request, actor),
                              request.query_params.get("done"))
            form = await _form(request, actor)
            action, key, revision = form["action"], form["key"], int(form["revision"])
            if action == "check":
                await service.probe(actor, key, revision)
            else:
                await to_thread(service.change, actor, key, revision, action, form)
            return RedirectResponse(PATH + "?done=" + action, status_code=303, headers=HEADERS)
        except HTTPException:
            raise
        except PermissionError:
            return PlainTextResponse("Требуются права владельца Платформы.", status_code=403, headers=HEADERS)
        except service.Failure as exc:
            code = str(exc)
            status = 409 if code == "conflict" else 400
            return HTMLResponse('<html lang="ru"><meta charset="utf-8"><h2>' + OUTCOMES.get(code, "Ошибка связи")
                                + f'</h2><a href="{PATH}">Вернуться к подключениям</a></html>',
                                status_code=status, headers=HEADERS)
        except (ValueError, TypeError):
            return PlainTextResponse("Проверьте поля и выберите хотя бы одно действие.", status_code=400, headers=HEADERS)
        except Exception:
            return PlainTextResponse("Настройки временно недоступны.", status_code=503, headers=HEADERS)
