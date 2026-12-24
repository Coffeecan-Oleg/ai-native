"""25 -> 26 -> 27 -> 28 -> 29 -> 30 -> 31 -> 32 -> 33 -> 34 -> 35 -> 36 on an explicitly isolated, synthetic test DB."""
import hashlib,json,os,shutil,tempfile
from pathlib import Path
from urllib.parse import urlsplit
from unittest.mock import patch

from psycopg import sql
from gateway_mcp.services import migrations


def main():
    if os.getenv('GATEWAY_TEST_ISOLATED')!='true' or urlsplit(migrations.database_url()).path!='/platforma_upgrade_test':
        raise RuntimeError('Refuse a non-isolated upgrade database')
    files=migrations.migration_files()
    if len(files)!=36 or files[-2].stem!='0035_skill_review_notes' or files[-1].stem!='0036_registry_author_notices':
        raise RuntimeError('Unexpected schema boundary')
    with tempfile.TemporaryDirectory() as temp:
        for path in files[:25]:shutil.copyfile(path,Path(temp)/path.name)
        with patch.dict(os.environ,{'GATEWAY_MIGRATIONS_DIR':temp}):
            initial=migrations.migrate_up()
            assert len(initial['status']['applied'])==25 and not initial['status']['pending']
    with migrations.connect() as conn:
        tables=[r['tablename'] for r in conn.execute("select tablename from pg_tables where schemaname='public' and tablename<>'schema_migrations' order by tablename")]
        for number in range(3):
            sid='shared-'+format(number+1,'032x');content=('Synthetic retained instruction '+str(number)).encode()
            digest=hashlib.sha256(content).hexdigest()
            conn.execute("""insert into platforma_shared_skills
                (skill_id,origin,title,title_key,description,version,author_subject,author_label,manifest)
                values (%s,'uploaded',%s,%s,'Synthetic only','1.0.0','copy-author','Copy author',%s::jsonb)""",
                (sid,'Copy skill '+str(number),'copy skill '+str(number),json.dumps({'SKILL.md':{'sha256':digest,'bytes':len(content)}})))
            conn.execute('insert into platforma_shared_skill_files values (%s,%s,%s,%s)',(sid,'SKILL.md',content,digest))
            conn.execute("insert into platforma_shared_skill_events(skill_id,revision,actor_subject,action) values (%s,1,'copy-author','uploaded')",(sid,))
    def snapshot():
        result={}
        with migrations.connect() as conn:
            for table in tables:
                rows=conn.execute(sql.SQL('select row_to_json(t)::text as data from {} t').format(sql.Identifier(table))).fetchall()
                data='\n'.join(sorted(r['data'] for r in rows)).encode()
                result[table]={'count':len(rows),'sha256':hashlib.sha256(data).hexdigest()}
        return result
    before=snapshot()
    with tempfile.TemporaryDirectory() as temp:
        for path in files[:26]:shutil.copyfile(path,Path(temp)/path.name)
        with patch.dict(os.environ,{'GATEWAY_MIGRATIONS_DIR':temp}):upgraded=migrations.migrate_up()
    after=snapshot()
    assert upgraded['applied']==['0026_skill_lifecycle'] and before==after
    with migrations.connect() as conn:
        assert conn.execute('select count(*) n from platforma_skill_workflows').fetchone()['n']==0
        # A legacy reader still sees exactly the old three publications.
        assert conn.execute("select count(*) n from platforma_shared_skills where origin='uploaded'").fetchone()['n']==3
        sid='shared-'+format(4,'032x');content='Synthetic private draft';raw=content.encode()
        manifest={'SKILL.md':{'sha256':hashlib.sha256(raw).hexdigest(),'bytes':len(raw)}}
        conn.execute("""insert into platforma_skill_workflows(skill_id,author_subject,author_label,stage,candidate_revision)
            values (%s,'copy-author','Copy author','draft',1)""",(sid,))
        conn.execute("""insert into platforma_skill_versions
            (skill_id,revision,title,title_key,description,version,manifest,files,fingerprint,created_by)
            values (%s,1,'Copy draft','copy draft','Synthetic only','1.0.0',%s::jsonb,%s::jsonb,%s,'copy-author')""",
            (sid,json.dumps(manifest),json.dumps({'SKILL.md':content}),hashlib.sha256(raw).hexdigest()))
        conn.execute("""insert into platforma_skill_workflow_events(skill_id,revision,actor_subject,action)
            values (%s,1,'copy-author','draft_created')""",(sid,))
        tables=[r['tablename'] for r in conn.execute("select tablename from pg_tables where schemaname='public' and tablename<>'schema_migrations' order by tablename")]
    before27=snapshot()
    with tempfile.TemporaryDirectory() as temp:
        for path in files[:27]:shutil.copyfile(path,Path(temp)/path.name)
        with patch.dict(os.environ,{'GATEWAY_MIGRATIONS_DIR':temp}):last=migrations.migrate_up()
    after27=snapshot()
    assert last['applied']==['0027_external_limits'] and before27==after27
    with migrations.connect() as conn:assert conn.execute('select count(*) n from gateway_external_limits').fetchone()['n']==0
    with migrations.connect() as conn:
        conn.execute("""insert into gateway_external_limits(integration,bucket,tat,blocked_until,updated_at)
            values ('unisender-readonly','global',clock_timestamp()+interval '1 minute',clock_timestamp()+interval '2 minutes',clock_timestamp())""")
        tables=[r['tablename'] for r in conn.execute("select tablename from pg_tables where schemaname='public' and tablename<>'schema_migrations' order by tablename")]
    before28=snapshot()
    with tempfile.TemporaryDirectory() as temp:
        for path in files[:28]:shutil.copyfile(path,Path(temp)/path.name)
        with patch.dict(os.environ,{'GATEWAY_MIGRATIONS_DIR':temp}):last=migrations.migrate_up()
    after28=snapshot()
    assert last['applied']==['0028_external_safety'] and before28==after28
    with migrations.connect() as conn:
        assert conn.execute('select count(*) n from gateway_external_calls').fetchone()['n']==0
        assert conn.execute('select count(*) n from gateway_external_circuits').fetchone()['n']==0
        schema27_tables=len(tables)
        tables=[r['tablename'] for r in conn.execute("select tablename from pg_tables where schemaname='public' and tablename<>'schema_migrations' order by tablename")]
    before29=snapshot()
    with tempfile.TemporaryDirectory() as temp:
        for path in files[:29]:shutil.copyfile(path,Path(temp)/path.name)
        with patch.dict(os.environ,{'GATEWAY_MIGRATIONS_DIR':temp}):last=migrations.migrate_up()
    after29=snapshot()
    assert last['applied']==['0029_activity_notifications'] and before29==after29
    assert len(last['status']['applied'])==29 and not last['status']['pending']
    with migrations.connect() as conn:
        settings=conn.execute('select enabled,categories,revision,interval_seconds from platforma_activity_settings where id=1').fetchone()
        assert settings=={'enabled':False,'categories':[],'revision':1,'interval_seconds':60}
        assert conn.execute('select count(*) n from platforma_activity_outbox').fetchone()['n']==0
        final_tables={r['tablename'] for r in conn.execute("select tablename from pg_tables where schemaname='public' and tablename<>'schema_migrations'")}
        assert final_tables-set(tables)=={'platforma_activity_settings','platforma_activity_outbox'}
    schema28_tables=len(tables)
    tables=sorted(final_tables)
    before30=snapshot()
    with tempfile.TemporaryDirectory() as temp:
        for path in files[:30]:shutil.copyfile(path,Path(temp)/path.name)
        with patch.dict(os.environ,{'GATEWAY_MIGRATIONS_DIR':temp}):
            last=migrations.migrate_up()
            assert migrations.migrate_up()['applied']==[]
    assert last['applied']==['0030_oauth_registered_clients'] and not last['status']['pending']
    assert before30==snapshot()
    with migrations.connect() as conn:
        assert conn.execute('select count(*) n from gateway_oauth_registered_clients').fetchone()['n']==0
        conn.execute("insert into assistant_skill_favorites(actor_subject,skill_pack,skill_id) "
                     "values ('demo-31','akmetron-corporate','meeting-protocol')")
    schema29_tables=len(tables)
    tables.append('gateway_oauth_registered_clients')
    before31=snapshot()
    with tempfile.TemporaryDirectory() as temp:
        for path in files[:31]:shutil.copyfile(path,Path(temp)/path.name)
        with patch.dict(os.environ,{'GATEWAY_MIGRATIONS_DIR':temp}):
            last=migrations.migrate_up()
            assert last['applied']==['0031_skill_workspace'] and not last['status']['pending']
            assert before31==snapshot() and migrations.migrate_up()['applied']==[]
    with migrations.connect() as conn:
        assert conn.execute('select count(*) n from platforma_skill_workspace').fetchone()['n']==0
        assert conn.execute("select count(*) n from assistant_skill_favorites where actor_subject='demo-31'").fetchone()['n']==1
    schema30_tables=len(tables)
    tables.append('platforma_skill_workspace')
    before32=snapshot()
    with tempfile.TemporaryDirectory() as temp:
        for path in files[:32]:shutil.copyfile(path,Path(temp)/path.name)
        with patch.dict(os.environ,{'GATEWAY_MIGRATIONS_DIR':temp}):
            last=migrations.migrate_up()
            assert last['applied']==['0032_external_mcp'] and not last['status']['pending']
            assert before32==snapshot() and migrations.migrate_up()['applied']==[]
    with migrations.connect() as conn:
        assert conn.execute('select count(*) n from platforma_external_mcp').fetchone()['n']==0
        assert conn.execute('select count(*) n from platforma_external_mcp_events').fetchone()['n']==0
    schema31_tables=len(tables)
    tables.extend(['platforma_external_mcp','platforma_external_mcp_events'])
    before33=snapshot()
    with tempfile.TemporaryDirectory() as temp:
        for path in files[:33]:shutil.copyfile(path,Path(temp)/path.name)
        with patch.dict(os.environ,{'GATEWAY_MIGRATIONS_DIR':temp}):
            last=migrations.migrate_up()
            assert last['applied']==['0033_application_registry'] and not last['status']['pending']
            assert snapshot()==before33 and migrations.migrate_up()['applied']==[]
    with migrations.connect() as conn:
        for name in ('registry_projects','registry_revisions','registry_observations'):
            assert not conn.execute(sql.SQL("select 1 from {}").format(sql.Identifier(name))).fetchall()
        conn.execute("""insert into registry_projects values (gen_random_uuid(),'demo','author','A','author','A',
            null,gen_random_uuid(),1,'Pilot','Example','1.0','live','unknown','demo-id','demo-id',now())""")
        conn.execute("insert into registry_observations (portal,source,outcome,items) values ('demo','vibecode:selected','ok','{}')")
    schema32_tables=len(tables)
    tables.extend(['registry_projects','registry_revisions','registry_observations'])
    before34=snapshot()
    with tempfile.TemporaryDirectory() as temp:
        for path in files[:34]: shutil.copyfile(path, Path(temp)/path.name)
        with patch.dict(os.environ, {'GATEWAY_MIGRATIONS_DIR':temp}):
            last=migrations.migrate_up()
            assert migrations.migrate_up()['applied']==[]
    assert last['applied']==['0034_registry_discovery'] and not last['status']['pending']
    assert snapshot()==before34
    with migrations.connect() as conn:
        for name in ('registry_discoveries','registry_discovery_events','registry_guide_inputs'):
            assert not conn.execute(sql.SQL("select 1 from {}").format(sql.Identifier(name))).fetchall()
    schema33_tables=len(tables)
    tables.extend(['registry_discoveries','registry_discovery_events','registry_guide_inputs'])
    before35=snapshot()
    with tempfile.TemporaryDirectory() as temp:
        for path in files[:35]: shutil.copyfile(path, Path(temp)/path.name)
        with patch.dict(os.environ, {'GATEWAY_MIGRATIONS_DIR':temp}):
            last=migrations.migrate_up()
            assert migrations.migrate_up()['applied']==[]
    assert last['applied']==['0035_skill_review_notes'] and not last['status']['pending']
    assert snapshot()==before35
    with migrations.connect() as conn:
        assert not conn.execute('select 1 from platforma_skill_review_notes').fetchall()
        conn.execute("""with old as (
            insert into registry_discoveries (id,portal,kind,external_id,title,reported_owner,recipient)
            values (gen_random_uuid(),'demo','app','old','Sample','Test','person') returning id)
            insert into registry_discovery_events (discovery_id,action,actor_subject,recipient)
            select id,'invite','admin','person' from old""")
    schema34_tables=len(tables)
    tables.append('platforma_skill_review_notes')
    before36=snapshot()
    last=migrations.migrate_up()
    assert last['applied']==['0036_registry_author_notices'] and not last['status']['pending']
    assert snapshot()==before36 and migrations.migrate_up()['applied']==[]
    with migrations.connect() as conn:
        assert not conn.execute('select 1 from registry_author_notices').fetchall()
    print(json.dumps({'successful':True,'from_migrations':25,'to_migrations':36,'dev_upgrade_from':35,
        'dev_upgrade_to':36,'schema35_tables_unchanged':len(tables),'schema34_tables_unchanged':schema34_tables,'schema33_tables_unchanged':schema33_tables,'schema32_tables_unchanged':schema32_tables,'schema31_tables_unchanged':schema31_tables,'schema30_tables_unchanged':schema30_tables,'schema29_tables_unchanged':schema29_tables,'schema27_tables_unchanged':schema27_tables,'schema28_tables_unchanged':schema28_tables,
        'activity_notifications_disabled':True,'activity_outbox_empty':True,'new_tables':1,'author_outbox_empty':True,
        'rate_state_retained':True,'private_draft_retained':True,
        'old_tables_unchanged':len(tables),'synthetic_publications_retained':3,
        'legacy_workflows_created':0,'idempotent':True,'production_data':False}))


if __name__=='__main__':main()
