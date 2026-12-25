"""Synthetic users on a disposable DB, real protocol and owner browser forms."""
import base64
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
import hashlib
import io
import json
import os
import re
from unittest.mock import patch
from urllib.parse import urlsplit, parse_qs
from zipfile import ZipFile

from starlette.testclient import TestClient
from test_skill_library import SkillLibraryFixture

from gateway_mcp.routes import skill_draft_consent as consent
from gateway_mcp.services import auth, bitrix_identity as identity, corporate_access as access
from gateway_mcp.services import company_connector, company_library, corporate_skills, storage
from gateway_mcp.services import skill_drafts as drafts, skill_lifecycle as life
from gateway_mcp.services.storage_core import _connect

MEMBER = 'a' * 32
AUTHOR = 'bitrix24:' + MEMBER + ':42'
OWNER = 'bitrix24:' + MEMBER + ':3318'
OTHER = 'bitrix24:' + MEMBER + ':58'
BASE = 'https://gateway.example.invalid'
CLIENT = 'local-test-app'
CALLBACK = 'https://client.example.invalid/callback'
MATERIAL = {'title':'Поручения после встречи', 'markdown':
            '# Поручения\nИз учебных заметок составь список решений, исполнителей и сроков.'}
POLICY = {'exclude': [], 'bundled': False, 'owner_publications': True}


def employee(subject):
    return {'subject':subject,'name':'Учебный автор','member_id':MEMBER,
            'user_id':subject.split(':')[-1],'verified_at':0}


def package(files):
    stream = io.BytesIO()
    with ZipFile(stream,'w') as archive:
        for path, text in files.items():
            archive.writestr(path, text)
    return base64.b64encode(stream.getvalue()).decode()


class DraftFixture(SkillLibraryFixture):
    def setUp(self):
        super().setUp()
        with _connect() as conn:
            conn.execute('truncate platforma_skill_workflows,platforma_skill_versions,'
                         'platforma_skill_workflow_events,platforma_skill_review_notes restart identity cascade')
        self.enterContext(patch.dict(os.environ, {
            'GATEWAY_LOGIN_PROVIDER':'bitrix24', 'GATEWAY_BITRIX_PORTAL':'akmetron.bitrix24.ru',
            'GATEWAY_BITRIX_CLIENT_ID':'local.synthetic.12345678',
            'GATEWAY_BITRIX_CLIENT_SECRET':'synthetic-application-secret',
            'GATEWAY_BITRIX_MEMBER_ID':MEMBER, 'GATEWAY_BITRIX_OWNER_USER_ID':'3318',
            'GATEWAY_SKILL_DRAFTS_MCP':'true','GATEWAY_MCP_OAUTH_SCOPES':'',
            'GATEWAY_MCP_OAUTH_TOOLS':'','GATEWAY_SUPPORTED_SCOPES':'',
            'GATEWAY_BITRIX_DENIED_USER_IDS':'','GATEWAY_KNOWLEDGE_GUIDE_SUBJECT':''}))
        self.enterContext(patch.object(identity,'current_employee',side_effect=employee))
        self.enterContext(patch.object(identity,'complete_login',return_value=employee(AUTHOR)))
        self.browser = access.fresh_actor(AUTHOR)
        self.admin = access.fresh_actor(OWNER)
        self.a = self.actor(AUTHOR)
        self.b = self.actor(OTHER)

    def actor(self, subject):
        return access.delegated(access.fresh_actor(subject,ceiling=['skills:read','skills:draft']))

    def saved(self, material=MATERIAL):
        check = drafts.check(self.a, **material)
        return drafts.save(self.a, **material, check_id=check['check_id'], confirmed=True)

    def count_rows(self):
        with _connect() as conn:
            return conn.execute('select count(*) n from platforma_skill_workflows').fetchone()['n']


class PersonalDraftTests(DraftFixture):
    def test_check_is_inert_and_catches_incomplete_or_sensitive_material(self):
        r = drafts.check(self.a, **MATERIAL)
        self.assertFalse(r['saved'])
        for bad in [{'markdown':''}, {'markdown':'---\nname: test\n---\nhi'},
                    {'markdown':'[Форма](missing.md)'}, {'markdown':'a'*131073},
                    {'markdown':'token: Bearer abcdef1234567890'}, {'markdown':'api_key = "private-example"'},
                    {'zip_base64':'!'}, {'zip_base64':package({'../SKILL.md':'a'})},
                    {'zip_base64':package({'SKILL.md':'a','other/SKILL.md':'b'})},
                    {'zip_base64':package({'SKILL.md':'a','requirements.json':'{}'})},
                    {'zip_base64':package({'SKILL.md':'a','assets/data.txt':'\x00'})}]:
            with self.subTest(keys=list(bad)), self.assertRaises(ValueError) as err:
                drafts.check(self.a, title=MATERIAL['title'], **bad)
            self.assertNotIn('private-example', str(err.exception))
        self.assertEqual(self.count_rows(),0)

    def test_preview_binding_confirmation_and_duplicate_handling(self):
        check_id = drafts.check(self.a, **MATERIAL)['check_id']
        for author, text, ack in [(self.a, 'changed', True), (self.a, MATERIAL['markdown'], False),
                                  (self.b, MATERIAL['markdown'], True)]:
            with self.assertRaises(ValueError):
                drafts.save(author, title=MATERIAL['title'], markdown=text, check_id=check_id, confirmed=ack)
        self.assertEqual(self.count_rows(),0)
        first = self.saved()
        second = self.saved()
        self.assertTrue(second['replayed'])
        self.assertEqual(first['skill_id'],second['skill_id'])
        self.assertEqual(self.count_rows(),1)
        with self.assertRaises(ValueError):
            drafts.check(self.b, **MATERIAL)
        with self.assertRaises(ValueError):
            drafts.check(self.a, title=self.bundled[0]['title'], markdown='Example')

    def test_personal_scope_author_and_live_revocation(self):
        sid = self.saved()['skill_id']
        for actor in (self.b,self.actor(OWNER)):
            self.assertEqual(drafts.status(actor)['items'],[])
            with self.assertRaises(PermissionError):
                drafts.status(actor,skill_id=sid,path='SKILL.md')
            with self.assertRaises(PermissionError):
                drafts.check(actor,skill_id=sid,revision=1,title='Мой материал',markdown='Text')
            with self.assertRaises(PermissionError):
                drafts.submit(actor,skill_id=sid,revision=1,confirmed=True)
        for actor in (self.browser,access.delegated(self.browser),replace(self.a,tool_allowlist=())):
            with self.assertRaises(PermissionError):
                drafts.status(actor)
        for scope in ('skills:draft','skills:read','*'):
            with patch.object(storage,'list_active_scope_grants',return_value=[{'effect':'deny','scope':scope}]):
                with self.assertRaises(PermissionError):
                    drafts.status(self.a)
        for env in ({'GATEWAY_KNOWLEDGE_GUIDE_SUBJECT':AUTHOR},{'GATEWAY_SKILL_DRAFTS_MCP':'false'},
                    {'GATEWAY_BITRIX_DENIED_USER_IDS':'42'}):
            with patch.dict(os.environ,env),self.assertRaises(PermissionError):
                drafts.status(self.a)
        self.assertEqual(drafts.status(self.a,skill_id=sid)['revision'],1)

    def test_owner_only_transitions_cannot_be_delegated(self):
        sid = self.saved()['skill_id']
        with self.assertRaises(ValueError):
            drafts.submit(self.a,skill_id=sid,revision=1,confirmed=False)
        drafts.submit(self.a,skill_id=sid,revision=1,confirmed=True)
        for action in ('publish','archive','restore','request_changes'):
            with self.assertRaises(PermissionError):
                life.transition(self.actor(OWNER),skill_id=sid,expected_revision=2,action=action,
                                bundled=[],via_mcp=True,review_ack=True)
        with self.assertRaises(ValueError):
            drafts.check(self.a, **MATERIAL,skill_id=sid,revision=2)
        self.assertEqual(drafts.status(self.a,skill_id=sid)['stage'],'review')
        self.assertFalse(access.DRAFT_READ.intersection(company_connector.TOOLS))
        self.assertFalse(access.DRAFT_WRITE.intersection(company_connector.TOOLS))

    def test_package_edit_preserves_attachments_and_returns_paged_text(self):
        material={'title':'Пример с шаблоном','zip_base64':package({
            'sample/SKILL.md':'[Открыть](refs/example.md)','sample/refs/example.md':('я'*81+'\n')*100})}
        sid = self.saved(material)['skill_id']
        self.saved(dict(MATERIAL,skill_id=sid,revision=1))
        first = drafts.status(self.a,skill_id=sid,path='refs/example.md')
        last = drafts.status(self.a,skill_id=sid,path='refs/example.md',offset=first['next_offset'],revision=first['revision'])
        self.assertEqual(first['text']+last['text'],('я'*81+'\n')*100)
        self.assertIsNone(last['next_offset'])
        check=drafts.check(self.a,skill_id=sid,revision=2,title='Новая версия',
                           zip_base64=package({'SKILL.md':'New'}))
        self.assertEqual(check['removed_files'],['refs/example.md'])
        self.assertEqual(len(life.detail(self.browser,sid)['versions']),2)

    def test_parallel_updates_have_single_winner(self):
        sid = self.saved()['skill_id']
        def edit(text):
            try:
                self.saved({'title':'Редакция','markdown':text,'skill_id':sid,'revision':1})
                return True
            except ValueError:
                return False
        with ThreadPoolExecutor(max_workers=2) as pool:
            self.assertEqual(sum(pool.map(edit,['first','second'])),1)
        with self.assertRaises(ValueError):
            drafts.submit(self.a,skill_id=sid,revision=1,confirmed=True)
        self.assertEqual(drafts.status(self.a,skill_id=sid)['revision'],2)

    def test_submit_checks_browser_draft_before_transition(self):
        from uuid import uuid4
        row=life.create_draft(self.browser,title='Ссылки на файл',filename='SKILL.md',
                               content=b'[Example](missing.md)',upload_key=str(uuid4()),bundled=[])
        with self.assertRaisesRegex(ValueError,'Не найден файл'):
            drafts.submit(self.a,skill_id=row['name'],revision=1,confirmed=True)
        self.assertEqual(drafts.status(self.a,skill_id=row['name'])['stage'],'draft')

    def test_browser_and_mcp_share_quota_and_review_notes_stay_private(self):
        self.assertTrue(drafts.check(self.a,**MATERIAL)['suggestions'])
        sid=self.saved()['skill_id']
        with patch('gateway_mcp.services.skill_library.MAX_PER_AUTHOR',1), self.assertRaisesRegex(ValueError,'лимит'):
            self.saved(dict(MATERIAL,title='Ещё один навык'))
        drafts.submit(self.a,skill_id=sid,revision=1,confirmed=True)
        for action,note in (('request_changes','x'*501),('publish','Скрытый текст')):
            with self.assertRaises(ValueError):
                life.transition(self.admin,skill_id=sid,expected_revision=2,action=action,bundled=[],note=note)
        self.assertEqual(drafts.status(self.a,skill_id=sid)['stage'],'review')

    def test_stale_file_pages_cannot_be_mixed(self):
        sid=self.saved()['skill_id']
        self.saved(dict(MATERIAL,markdown='Изменённый текст',skill_id=sid,revision=1))
        for rev in (0,1):
            with self.assertRaises(ValueError):
                drafts.status(self.a,skill_id=sid,path='SKILL.md',offset=1,revision=rev)
        with self.assertRaises(PermissionError):
            drafts.save(self.b,skill_id=sid,revision=2,confirmed=True,check_id='incorrect',**MATERIAL)
        self.assertEqual(drafts.status(self.a,skill_id=sid)['revision'],2)


class DraftProtocolTests(DraftFixture):
    def setUp(self):
        super().setUp()
        self.http = self.enterContext(TestClient(self.mcp_test_server().streamable_http_app(), base_url=BASE))
        self.seq = 5

    def begin(self, scope=''):
        verifier='demo-synthetic-'+'a'*44
        challenge=base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip('=')
        state=auth.create_oauth_state_payload({'flow':'mcp_oauth_authorize','client_id':CLIENT,
            'redirect_uri':CALLBACK, 'scope':scope,'resource':BASE+'/mcp','client_state':'demo',
            'code_challenge':challenge, 'code_challenge_method':'S256'})
        self.http.cookies.set(identity.FLOW_COOKIE,state,domain='gateway.example.invalid',path='/')
        return self.http.get('/auth/bitrix24/callback',params={'state':state,'domain':identity.PORTAL,
                             'member_id':MEMBER,'code':'demo'},follow_redirects=False)

    def decide(self, response, choice):
        self.assertEqual(response.status_code,200,response.text[:150])
        self.assertIn('Разрешить работу',response.text)
        value = re.search('name="nonce" value="([^"]+)"',response.text)[1]
        data={'nonce':value,'choice':choice}
        return self.http.post(consent.PATH,data=data,headers={'origin':BASE},follow_redirects=False)

    def exchange(self, response):
        self.assertEqual(response.status_code,303,response.text[:180])
        code=parse_qs(urlsplit(response.headers['location']).query)['code'][0]
        return auth.exchange_mcp_authorization_code(code=code,client_id=CLIENT,redirect_uri=CALLBACK,
            code_verifier='demo-synthetic-'+'a'*44,resource=BASE+'/mcp')

    def connect(self, tokens):
        self.headers={'Authorization':'Bearer '+tokens['access_token'],'Accept':'application/json, text/event-stream'}
        init=self.rpc('initialize',{'protocolVersion':'2025-03-26','capabilities':{},
                                    'clientInfo':{'name':'synthetic-drafts','version':'1'}})
        self.headers['MCP-Protocol-Version']=init['protocolVersion']
        self.rpc('notifications/initialized',{})
        return {t['name']:t for t in self.rpc('tools/list',{})['tools']}

    def rpc(self, method, params):
        self.seq+=1
        data={'jsonrpc':'2.0','method':method,'params':params}
        if not method.startswith('notifications/'):
            data['id']=self.seq
        response=self.http.post('/mcp',json=data,headers=self.headers)
        self.assertIn(response.status_code,(200,202),response.text[:180])
        if 'mcp-session-id' in response.headers:
            self.headers['Mcp-Session-Id']=response.headers['mcp-session-id']
        if not response.content:
            return {}
        envelope=(next(json.loads(s[5:]) for s in response.text.splitlines()
                       if s.startswith('data:') and ('"result"' in s or '"error"' in s))
                  if 'text/event-stream' in response.headers.get('content-type','') else response.json())
        self.assertIn('result',envelope,str(envelope)[:200])
        return envelope['result']

    def call(self, operation, *, error=False, **kwargs):
        result=self.rpc('tools/call',{'name':drafts.PREFIX+operation,'arguments':kwargs})
        self.assertEqual(bool(result.get('isError')),error,str(result)[:320])
        return json.loads(result['content'][0]['text'])

    def owner_action(self, sid, revision, action, **kwargs):
        self.http.cookies.set('gateway_token',auth.mint_gateway_token(self.admin),
                              domain='gateway.example.invalid',path='/')
        page=self.http.get('/platforma/skills/manage',params={'id':sid})
        self.assertEqual(page.status_code,200,page.text[:120])
        self.assertIn('name="note"',page.text)
        token=re.search('name="csrf" value="([^"]+)"',page.text)[1]
        response=self.http.post('/platforma/skills/manage/action',data={
            'csrf':token,'skill_id':sid,'revision':str(revision),'action':action,**kwargs},
            headers={'origin':BASE},follow_redirects=False)
        self.assertEqual(response.status_code,303,response.text[:200])

    def test_review_pulse(self):
        from gateway_mcp.services import activity_delivery as worker
        self.connect(self.exchange(self.decide(self.begin(),'allow')))
        sid=self.saved()['skill_id']
        with _connect() as conn:
            conn.execute('truncate platforma_activity_outbox')
            conn.execute("""update platforma_activity_settings set enabled=true,
                categories='["skill_changes","mcp_calls"]',next_send_at=now()""")
        self.addCleanup(self.reset_pulse)
        self.call('submit',skill_id=sid,revision=1,confirmed=True)
        sent=[]
        def deliver():
            with patch.dict(os.environ,{'GATEWAY_ACTIVITY_NOTIFICATIONS':'true'}):
                worker.run_once(sender=lambda msg: sent.append(msg) or {'outcome':'sent','message_id':7})
        deliver()
        self.assertEqual(len(sent),1)
        for part in ('[USER=3318]', '#ПроверкаНавыка', 'В очереди 1', '/platforma/skills/manage?id='+sid):
            self.assertIn(part,sent[0])
        self.assertNotIn('Отправка:',sent[0])
        def view(actor):
            self.http.cookies.set('gateway_token',auth.mint_gateway_token(actor),
                                  domain='gateway.example.invalid',path='/')
            page=self.http.get('/platforma/skills/manage')
            self.assertEqual(page.status_code,200)
            return page.text
        self.assertNotIn('На проверке · 1',view(self.browser))
        self.assertIn('На проверке · 1',view(self.admin))
        self.assertIn('Проверить →',view(self.admin))
        self.owner_action(sid,2,'request_changes',note='Добавьте пример')
        self.assertNotIn('На проверке · 1',view(self.admin))
        with _connect() as conn:
            conn.execute("update platforma_activity_outbox set state='pending' where details ? 'review_revision'")
            conn.execute("update platforma_activity_settings set next_send_at=now()")
        deliver()
        self.assertEqual(sum('#ПроверкаНавыка' in s for s in sent),1)
        with _connect() as conn:
            self.assertEqual(conn.execute("select state from platforma_activity_outbox where details ? 'review_revision'").fetchone()['state'],'cancelled')

    def reset_pulse(self):
        with _connect() as conn:
            conn.execute("update platforma_activity_settings set enabled=false,categories='[]'")
            conn.execute("truncate platforma_activity_outbox")

    def test_from_personal_login_through_feedback_and_publication(self):
        tokens=self.exchange(self.decide(self.begin(),'allow'))
        self.assertIn('skills:draft',tokens['scope'].split())
        listed=self.connect(tokens)
        for t in access.DRAFT_READ | access.DRAFT_WRITE:
            self.assertIn(t,listed)
            self.assertEqual(listed[t]['annotations']['readOnlyHint'],t in access.DRAFT_READ)
        self.assertNotIn('gateway_skill_draft_publish',listed)
        preview=self.call('check',**MATERIAL)
        self.assertEqual(self.count_rows(),0)
        first=self.call('create',**MATERIAL,check_id=preview['check_id'],confirmed=True)
        sid=first['skill_id']
        self.assertEqual(self.call('status')['items'][0]['skill_id'],sid)
        self.assertNotIn(sid,[item['name'] for item in corporate_skills.list_skills(self.b)['skills']])
        self.assertEqual(company_library.catalogue(POLICY)['count'],0)
        self.assertEqual(self.call('submit',skill_id=sid,revision=1,confirmed=True)['stage'],'review')
        note='Добавьте пример результата. <em>Без имён.</em>'
        self.owner_action(sid,2,'request_changes',note=note)
        returned=self.call('status',skill_id=sid,path='SKILL.md')
        self.assertEqual(returned['revision'],3)
        self.assertTrue(returned['needs_changes'])
        self.assertEqual(returned['text'],MATERIAL['markdown'])
        self.assertEqual(returned['feedback'],note)
        self.call('submit',skill_id=sid,revision=3,confirmed=True,error=True)
        page=self.http.get('/platforma/skills/manage',params={'id':sid})
        self.assertIn('&lt;em&gt;',page.text)
        self.assertNotIn('<em>Без имён.</em>',page.text)
        edit=dict(MATERIAL,markdown=MATERIAL['markdown']+'\nПример. Сверить смету · отдел закупок · до пятницы.',
                  skill_id=sid,revision=3)
        check=self.call('check',**edit)
        update=self.call('update',**edit,check_id=check['check_id'],confirmed=True)
        self.assertEqual(update['revision'],4)
        self.assertIsNone(self.call('status',skill_id=sid)['feedback'])
        self.call('submit',skill_id=sid,revision=4,confirmed=True)
        self.assertEqual(company_library.catalogue(POLICY)['count'],0)
        self.owner_action(sid,5,'publish',review_ack='yes')
        final=self.call('status',skill_id=sid)
        self.assertEqual((final['stage'],final['revision']),('published',6))
        self.assertEqual(company_library.catalogue(POLICY)['count'],1)
        self.assertIn(sid,[s['name'] for s in corporate_skills.list_skills(self.b)['skills']])
        self.assertEqual(life.detail(self.admin,sid)['events'][3]['note'],note)
        self.assertEqual(company_library.read(POLICY,sid)['instruction'],edit['markdown'])
        with _connect() as conn:
            rows=conn.execute("select tool,payload from audit_events where scope='skills:draft' and actor_subject=%s",
                              (AUTHOR,)).fetchall()
        self.assertTrue((access.DRAFT_READ | access.DRAFT_WRITE) <= {r['tool'] for r in rows})
        audit=json.dumps([r['payload'] for r in rows],ensure_ascii=False)
        for private in ('Сверить смету','Без имён',preview['check_id']):
            self.assertNotIn(private,audit)
        if (self.tmp/'audit.jsonl').exists():
            audit=(self.tmp/'audit.jsonl').read_text('utf-8')
            self.assertNotIn('Сверить смету',audit)
            self.assertNotIn('Без имён',audit)
            self.assertNotIn(preview['check_id'],audit)

    def test_declined_consent_never_expands_on_refresh(self):
        response=self.begin()
        tokens=self.exchange(self.decide(response,'skip'))
        self.assertEqual(self.decide(response,'allow').status_code,403)
        refreshed=auth.exchange_mcp_refresh_token(refresh_token=tokens['refresh_token'],
                                                    client_id=CLIENT,resource=BASE+'/mcp')
        self.assertNotIn('skills:draft',refreshed['scope'].split())
        tools=self.connect(refreshed)
        self.assertFalse(set(tools) & (access.DRAFT_READ | access.DRAFT_WRITE))
        self.assertIn('gateway_corporate_skill_list',tools)
        self.call('create',**MATERIAL,check_id='incorrect',confirmed=True,error=True)
        self.assertEqual(self.count_rows(),0)

    def test_consent_form_preserves_origin_without_exposing_callback_query(self):
        page=self.begin()
        self.assertEqual(page.headers['referrer-policy'],'strict-origin')
        self.assertEqual(page.headers['cache-control'],'no-store')
        self.assertIn('5 минут',page.text)
        nonce=re.search('name="nonce" value="([^"]+)"',page.text)[1]
        for headers in ({},{'origin':'null'},{'origin':'https://other.invalid'}):
            rejected=self.http.post(consent.PATH,data={'choice':'skip','nonce':nonce},
                                    headers=headers,follow_redirects=False)
            self.assertEqual(rejected.status_code,403)
            self.assertEqual(rejected.headers['referrer-policy'],'no-referrer')
            self.assertNotIn(nonce,rejected.text)
        response=self.decide(page,'skip')
        self.assertEqual(response.headers['referrer-policy'],'no-referrer')
        self.assertNotIn('skills:draft', self.exchange(response)['scope'].split())
        self.assertEqual(self.decide(page,'allow').status_code,403)

    def test_scope_and_browser_boundary(self):
        limited=self.exchange(self.begin('skills:read'))
        self.assertEqual(limited['scope'],'skills:read')
        page=self.begin('skills:read skills:draft')
        nonce=re.search('name="nonce" value="([^"]+)"',page.text)[1]
        for origin, value in (('https://unrelated.example.invalid',nonce),(BASE,'invalid')):
            response=self.http.post(consent.PATH,data={'choice':'allow','nonce':value},
                                    headers={'origin':origin},follow_redirects=False)
            self.assertEqual(response.status_code,403)
        tokens=self.exchange(self.decide(page,'allow'))
        self.assertEqual(set(tokens['scope'].split()),{'skills:read','skills:draft'})
        self.connect(tokens)
        with patch.object(storage,'list_active_scope_grants',return_value=[{'scope':'skills:draft','effect':'deny'}]):
            self.call('check',**MATERIAL,error=True)
            self.assertFalse({t['name'] for t in self.rpc('tools/list',{})['tools']} & access.DRAFT_READ)
        self.assertTrue(self.call('check',**MATERIAL)['ok'])

    def test_old_login_and_server_limits_remain_restricted(self):
        for env in ({'GATEWAY_SKILL_DRAFTS_MCP':'false'},
                    {'GATEWAY_KNOWLEDGE_GUIDE_SUBJECT':AUTHOR},
                    {'GATEWAY_MCP_OAUTH_SCOPES':'skills:read','GATEWAY_MCP_OAUTH_TOOLS':'gateway_corporate_skill_list'}):
            with patch.dict(os.environ,env):
                token=self.exchange(self.begin())
                self.assertNotIn('skills:draft',token['scope'].split())

    def test_limited_oauth_refresh_and_disable(self):
        names = access.DRAFT_READ | access.DRAFT_WRITE | {'gateway_corporate_skill_list'}
        limits = {'GATEWAY_MCP_OAUTH_SCOPES':'skills:read skills:draft',
                  'GATEWAY_SUPPORTED_SCOPES':'skills:read skills:draft',
                  'GATEWAY_MCP_OAUTH_TOOLS':' '.join(names)}
        with patch.dict(os.environ,limits):
            # The transport snapshots the advertised scopes when the server starts.
            self.http=self.enterContext(TestClient(self.mcp_test_server().streamable_http_app(),base_url=BASE))
            tokens=self.exchange(self.decide(self.begin(),'allow'))
            refreshed=auth.exchange_mcp_refresh_token(refresh_token=tokens['refresh_token'],
                                                       client_id=CLIENT,resource=BASE+'/mcp')
            self.assertEqual(set(refreshed['scope'].split()),{'skills:read','skills:draft'})
            self.assertEqual(set(self.connect(refreshed)),names)
            self.call('check',**MATERIAL)
            with patch.dict(os.environ,{'GATEWAY_SKILL_DRAFTS_MCP':'false'}):
                self.call('check',**MATERIAL,error=True)
                self.assertEqual({t['name'] for t in self.rpc('tools/list',{})['tools']},
                                 {'gateway_corporate_skill_list'})

    def test_client_cannot_inject_actor_or_publish(self):
        tokens=self.exchange(self.decide(self.begin(),'allow'))
        listed=self.connect(tokens)
        for name in access.DRAFT_READ | access.DRAFT_WRITE:
            fields=listed[name]['inputSchema']['properties']
            self.assertFalse({'actor','author','owner','action','publish','review_ack'} & fields.keys())
        self.call('publish',error=True)
        self.assertEqual(self.count_rows(),0)

    def test_preexisting_refresh_cannot_gain_draft_authority(self):
        with patch.dict(os.environ,{'GATEWAY_SKILL_DRAFTS_MCP':'false'}):
            tokens=self.exchange(self.begin())
        renewed=auth.exchange_mcp_refresh_token(refresh_token=tokens['refresh_token'],
                                                client_id=CLIENT,resource=BASE+'/mcp')
        self.assertNotIn('skills:draft',renewed['scope'].split())
        self.assertFalse(set(self.connect(renewed)) & (access.DRAFT_READ | access.DRAFT_WRITE))
