"""Read the employee's published template as data. No model, source retrieval or KB writes."""
import os
import re
from datetime import timedelta, timezone
from uuid import UUID

import psycopg
from psycopg.types.json import Jsonb
from gateway_mcp.services import application_registry as reg, corporate_skills

FIELDS = {'access':'Где открыть и кому доступно', 'steps':'Действия сотрудника, каждое с новой строки',
          'result':'Как проверить результат', 'help':'Что делать при ошибке',
          'handoff':'Что важно следующему разработчику', 'tested':'Что проверили и когда'}
SECTIONS = ('Инструкция','Доступ и подготовка','Если что-то пошло не так',
            'Как продолжить разработку','История разработки и изменений')


def save(db, actor, form):
    if set(form)!={'action','id','revision',*FIELDS}:
        raise ValueError
    row = db.execute("""select * from registry_projects
        where id=%s and portal=%s and owner_subject=%s for update""",
        (UUID(form['id']),reg.PORTAL,actor.subject)).fetchone()
    if not row:
        raise PermissionError
    if str(row['revision'])!=form['revision']:
        raise reg.Conflict
    notes = {}
    for key in FIELDS:
        value = form[key].strip()
        if len(value)>480 or '\x00' in value or re.search(
            r'(?i)vibe_(?:api|session|app)_|bearer\s+\S+|(?:пароль|password|token|secret)\s*[:=]', value):
            raise ValueError
        notes[key]=value
    row = db.execute("""update registry_projects set revision=revision+1,offered_to=null,
        updated_at=clock_timestamp() where id=%s returning *""",(row['id'],)).fetchone()
    db.execute("""insert into registry_guide_inputs(project_id,owner_subject,project_revision,notes)
        values (%s,%s,%s,%s) on conflict (project_id) do update set owner_subject=excluded.owner_subject,
        project_revision=excluded.project_revision,notes=excluded.notes,updated_at=clock_timestamp()""",
        (row['id'],actor.subject,row['revision'],Jsonb(notes)))
    reg._record(db,actor,row,'guide')
    return row['id']


def _template(actor):
    skill=os.getenv('GATEWAY_REGISTRY_GUIDE_SKILL_ID','')
    if not re.fullmatch('shared-[0-9a-f]{32}',skill):
        return None
    doc=corporate_skills.read_skill(skill,actor=actor)
    template=corporate_skills.read_skill(skill,'references/templates.md',actor=actor)
    if (doc['skill']!=skill or doc['manifest_sha256']!=template['manifest_sha256']
            or 'akmetron-app-documentation' not in doc['content'][:500]):
        return None
    # Match the known structure only. Never copy arbitrary instructions, links or markup.
    lines=[line.strip() for line in template['content'].splitlines()]
    headings=[]
    for title in SECTIONS:
        match=next((x for x in lines if x in ('## '+title,'### '+title)),None)
        if not match:
            return None
        headings.append(match)
    return headings, doc['skill_version']


def _text(value):
    return re.sub(r'([\\*_<>{}\x60\[\]()#!|])',r'\\\1',' '.join(value.split()))


def prepare(db, actor, row, history):
    record=db.execute("""select notes,project_revision from registry_guide_inputs
        where project_id=%s and owner_subject=%s""",(row['id'],actor.subject)).fetchone()
    notes=record['notes'] if record else {}
    stale=bool(record and any(h['revision']>record['project_revision'] and h['action'] in ('save','accept')
                              for h in history))
    out=dict(notes=notes,stale=stale,missing=[v for k,v in FIELDS.items() if not notes.get(k)])
    try:
        template=_template(actor)
    except (PermissionError,RuntimeError,ValueError,KeyError,TypeError,OSError,psycopg.Error):
        template=None
    if not template:
        return out
    (instruction,access,error,handoff,log),version=template
    def field(key):
        return _text(notes.get(key) or 'Уточнить у владельца.')
    steps=[_text(x) for x in notes.get('steps','').splitlines() if x.strip()]
    source='Карточка '+str(row['id'])
    if row['linked_id']:
        source+=' · Вайбкод '+row['linked_id']
    lines=['# '+_text(row['title']), '', _text(row['purpose']), '',
           '**Источник.** '+source, '**Версия.** '+_text(row['version'])+' · '+reg.STAGES[row['stage']], '',
           instruction,'',access,'',field('access'),'','### Порядок работы','']
    if stale:
        lines.extend(['> Карточка изменилась. Перепроверьте шаги перед использованием.',''])
    lines.extend([f'{i}. {x}' for i,x in enumerate(steps,1)] or ['Уточнить порядок действий у владельца.'])
    lines.extend(['','**Результат.** '+field('result'),'',error,'',field('help'),'',
                  '**Проверено со слов владельца.** '+field('tested') if notes.get('tested') and not stale
                  else '**Проверка работы приложения не подтверждена.**',
                  '**Сопровождение.** '+_text(row['owner_name']),'',handoff,'',field('handoff'),'',log,'',
                  'События реестра. Даты выпуска уточняются отдельно.',''])
    for h in history:
        stamp=h['recorded_at'].astimezone(timezone(timedelta(hours=3))).strftime('%d.%m.%Y')
        lines.append(f"- {stamp} · {_text(h['snapshot']['version'])} · {reg.ACTIONS[h['action']]} · редакция {h['revision']}")
    return dict(out,markdown='\n'.join(lines),skill_version=version)
