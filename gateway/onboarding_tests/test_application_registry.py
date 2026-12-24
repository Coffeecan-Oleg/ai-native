"""Real PostgreSQL and Gateway sessions. Only external employee validation and VibeCode are fixtures."""
import os
import re
import secrets
import unittest
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch
from uuid import uuid4

from psycopg.conninfo import conninfo_to_dict
from starlette.applications import Starlette
from starlette.routing import Route
from starlette.testclient import TestClient

from gateway_mcp.routes import application_registry as ui
from gateway_mcp.services import application_registry as svc, auth, bitrix_embed, bitrix_identity
from gateway_mcp.services import corporate_access, migrations, registry_sync
from gateway_mcp.services.policy import GatewayActor

URL = os.getenv('ONBOARDING_TEST_DATABASE_URL','')
ORIGIN = 'https://platforma.test'
MEMBER = 'b'*32
PEOPLE = {'71':'Ирина Соколова','72':'Илья Миронов','73':'Администратор','74':'Справочник'}
PATH = ui.PATH


def subject(user):
    return 'bitrix24:'+MEMBER+':'+user


def employee(key):
    member, user = bitrix_identity.parse_subject(key)
    bitrix_identity.require_member(member)
    if user not in PEOPLE:
        raise PermissionError
    return {'user_id':user,'name':PEOPLE[user]}


def application():
    routes = []
    class Server:
        def custom_route(self,path,methods,**kwargs):
            def register(handler):
                routes.append(Route(path,handler,methods=methods))
                return handler
            return register
    ui.register_registry_routes(Server())
    return bitrix_embed.BitrixFrameMiddleware(Starlette(routes=routes))


def environment():
    return dict(GATEWAY_DATABASE_URL=URL,GATEWAY_PUBLIC_URL=ORIGIN,GATEWAY_ISSUER_URL=ORIGIN,
        GATEWAY_AUTH_ENABLED='true',GATEWAY_LOGIN_PROVIDER='bitrix24',GATEWAY_BITRIX_EMBED_ENABLED='true',
        GATEWAY_JWT_SECRET=secrets.token_urlsafe(48),GATEWAY_BITRIX_OWNER_USER_ID='73',
        GATEWAY_BITRIX_MEMBER_ID=MEMBER,GATEWAY_BITRIX_CLIENT_ID='local.synthetictest',
        GATEWAY_BITRIX_CLIENT_SECRET='fixture',GATEWAY_KNOWLEDGE_GUIDE_SUBJECT=subject('74'))


def inputs(**kw):
    data=dict(title='Остатки',purpose='Показывает остатки',version='v1',stage='draft',origin='independent',
              proposed_id='app-a')
    return {**data,**kw}


def create(**kw):
    return dict(action='create',nonce=str(uuid4()),confirm='yes',**inputs(**kw))


def change(key, action, rev=1, **kw):
    return dict(action=action,id=str(key),revision=str(rev),**kw)


def snapshot(items=None):
    if items is None:
        items = {'app-a':dict(title='Остатки',author=PEOPLE['71'],version='v1',scope='mine',status='RUNNING')}
    with patch.object(registry_sync,'_fetch',return_value=items):
        return registry_sync.once()


@unittest.skipUnless(URL,'Disposable PostgreSQL required')
class Registry(unittest.TestCase):
    def setUp(self):
        info = conninfo_to_dict(URL)
        self.assertIn(info['host'],('127.0.0.1','localhost','::1'))
        self.assertEqual(info['dbname'],'platforma_onboarding_test')
        self.enterContext(patch.dict(os.environ,environment()))
        self.enterContext(patch.object(bitrix_identity,'current_employee',side_effect=employee))
        with migrations.connect() as db:
            self.assertEqual(db.info.dbname,'platforma_onboarding_test')
            db.execute("""truncate registry_revisions,registry_projects,registry_observations,
                       registry_guide_inputs,registry_discoveries,registry_discovery_events,registry_author_notices""")
        self.owner,self.other,self.admin = (corporate_access.fresh_actor(subject(u)) for u in ('71','72','73'))

    def client(self,user='71',*,frame=True,actor=None):
        client=self.enterContext(TestClient(application(),base_url=ORIGIN,follow_redirects=False))
        if user:
            actor=actor or GatewayActor(subject=subject(user))
            token=auth.mint_gateway_token(actor,browser_channel=bitrix_embed.CHANNEL if frame else None)
            client.cookies.set(bitrix_embed.COOKIE if frame else 'gateway_token',token)
        return client

    def test_frame_create_and_redirect(self):
        client=self.client()
        page=client.get(PATH+'?view=new')
        self.assertEqual(page.status_code,200)
        self.assertIn('Partitioned',page.headers['set-cookie'])
        self.assertIn('frame-ancestors https://akmetron.bitrix24.ru',page.headers['content-security-policy'])
        self.assertNotIn('Сверка с Вайбкодом',page.text)
        data=create(title='<b>Учёт</b>')
        for k in ('csrf','nonce'):
            data[k]=re.search('name="'+k+'" value="([^"]+)"',page.text)[1]
        post=lambda:client.post(PATH+'/action',data=data,headers={'origin':ORIGIN})
        self.assertEqual(client.post(PATH+'/action',data=data).status_code,403)
        data['author_subject']=self.admin.subject
        self.assertEqual(post().status_code,400)
        del data['author_subject']
        response=post()
        self.assertEqual(response.status_code,303)
        self.assertEqual(post().headers['location'],response.headers['location'])
        detail=client.get(response.headers['location'])
        self.assertIn('Ирина Соколова · № 71',detail.text)
        self.assertIn('&lt;b&gt;Учёт',detail.text)
        self.assertNotIn('<b>Учёт',detail.text)
        self.assertEqual(len(svc.read(self.owner)['rows']),1)
        self.assertEqual(self.client('72').get(response.headers['location']).status_code,403)

    def test_no_shared_agent_or_foreign_session(self):
        for client in (self.client(None),self.client('74'),self.client('99'),
                       self.client(actor=GatewayActor(subject='service:company')),
                       self.client(actor=GatewayActor(subject='bitrix24:'+'c'*32+':71')),
                       self.client(actor=GatewayActor(subject=subject('71'),tool_allowlist=('x',)))):
            self.assertEqual(client.get(PATH).status_code,403)
        c=self.client(frame=False)
        self.assertEqual(c.get(PATH).status_code,200)
        self.assertEqual(c.get(PATH,headers={'Authorization':'Bearer fixture'}).status_code,403)
        with patch.dict(os.environ,GATEWAY_BITRIX_DENIED_USER_IDS='71'):
            self.assertEqual(c.get(PATH).status_code,403)

    def test_csrf_and_unsupported_fields(self):
        client=self.client(frame=False)
        client.get(PATH+'?view=new')
        d={**create(),'csrf':'invalid'}
        for origin in [ORIGIN,'https://foreign.test']:
            self.assertEqual(client.post(PATH+'/action',data=d,headers={'origin':origin}).status_code,403)
        with self.assertRaises(ValueError):
            svc.submit(self.owner,{**create(),'confirm':'no'})
        for values in (dict(stage='bogus'),dict(title=' '),dict(proposed_id='https://a.test/'),dict(purpose='x'*1201)):
            with self.assertRaises(ValueError):
                svc.submit(self.owner,create(**values))
        self.assertFalse(svc.read(self.owner)['rows'])

    def test_distinct_cards_and_visibility(self):
        key=svc.submit(self.owner,create())
        svc.submit(self.other,create(stage='testing',proposed_id='app-b'))
        self.assertEqual(len(svc.read(self.admin,query='осТАТ')['rows']),2)
        self.assertEqual(len(svc.read(self.admin,stage='testing')['rows']),1)
        self.assertEqual(len(svc.read(self.owner)['rows']),1)
        self.assertFalse(svc.read(self.other,query='Ирина')['rows'])
        for op in (lambda:svc.read(self.other,project=str(key)),lambda:svc.read(self.owner,view='review'),
                   lambda:svc.submit(self.other,change(key,'save',**inputs())),
                   lambda:svc.submit(self.admin,change(key,'save',**inputs()))):
            with self.assertRaises(PermissionError):
                op()

    def test_concurrent_confirm(self):
        d=create()
        with ThreadPoolExecutor(max_workers=2) as pool:
            result=list(pool.map(lambda _:svc.submit(self.owner,d),range(2)))
        self.assertEqual(result[0],result[1])
        with self.assertRaises(svc.Conflict):
            svc.submit(self.owner,{**d,'title':'Другое'})
        self.assertEqual(len(svc.read(self.owner,project=str(result[0]))['history']),1)

    def test_revision_and_immutable_prior_version(self):
        key=svc.submit(self.owner,create())
        save=change(key,'save',**inputs(version='v2',stage='live'))
        svc.submit(self.owner,save)
        with self.assertRaises(svc.Conflict):
            svc.submit(self.owner,save)
        svc.submit(self.owner,{**save,'revision':'2'})
        h=svc.read(self.owner,project=str(key))['history']
        self.assertEqual([x['snapshot']['version'] for x in h],['v2','v1'])

    def test_transfer_consent(self):
        key=svc.submit(self.owner,create())
        svc.submit(self.owner,change(key,'offer',recipient='72'))
        self.assertEqual(len(svc.read(self.other)['invitations']),1)
        self.assertNotIn('purpose',svc.read(self.other)['invitations'][0])
        with self.assertRaises(PermissionError):
            svc.submit(self.admin,change(key,'accept',2))
        svc.submit(self.other,change(key,'accept',2))
        row=svc.read(self.other,project=str(key))['row']
        self.assertEqual((row['owner_subject'],row['author_subject']),(self.other.subject,self.owner.subject))
        self.assertFalse(svc.read(self.owner)['rows'])
        with self.assertRaises(PermissionError):
            svc.submit(self.owner,change(key,'save',3,**inputs()))

    def test_decline_and_cancel(self):
        key=svc.submit(self.owner,create())
        svc.submit(self.owner,change(key,'offer',recipient='72'))
        svc.submit(self.other,change(key,'decline',2))
        svc.submit(self.owner,change(key,'offer',3,recipient='72'))
        svc.submit(self.owner,change(key,'cancel',4))
        self.assertFalse(svc.read(self.other)['invitations'])
        self.assertEqual(svc.read(self.owner)['rows'][0]['revision'],5)

    def test_admin_manual_link_only(self):
        key=svc.submit(self.owner,create())
        snapshot()
        d=svc.read(self.admin,view='review')
        self.assertEqual(len(d['issues']),1)
        link=change(key,'link',observation=str(d['last']['id']),confirm='yes')
        with self.assertRaises(PermissionError):
            svc.submit(self.owner,link)
        svc.submit(self.admin,link)
        self.assertFalse(svc.read(self.admin,view='review')['issues'])
        revision=svc.read(self.owner,project=str(key))['history'][0]['snapshot']
        self.assertEqual(revision['observation']['id'],d['last']['id'])
        self.assertNotIn('items',revision['observation'])
        duplicate=svc.submit(self.other,create())
        with self.assertRaises(svc.Conflict):
            svc.submit(self.admin,{**link,'id':str(duplicate)})
        with self.assertRaises(svc.Conflict):
            svc.submit(self.owner,change(key,'save',2,**inputs(proposed_id='another')))
        snapshot({})
        data=svc.read(self.admin,view='review')
        self.assertTrue(any('Нет в доступной' in str(a[-1]) for a in data['issues']))
        self.assertEqual(svc.read(self.owner)['rows'][0]['linked_id'],'app-a')
        svc.submit(self.admin,change(key,'unlink',2,confirm='yes'))
        self.assertIsNone(svc.read(self.owner)['rows'][0]['linked_id'])

    def test_competing_hints_only_visible_to_admin(self):
        svc.submit(self.owner,create())
        svc.submit(self.other,create(title='Закрытое название'))
        snapshot()
        d=svc.read(self.admin,view='review')
        self.assertEqual(sum('нескольких' in str(x[-1]) for x in d['issues']),2)
        self.assertNotIn('Закрытое название',self.client().get(PATH).text)

    def test_last_good_and_failure(self):
        key=svc.submit(self.owner,create())
        snapshot()
        old=svc.read(self.admin,view='review')['good']['id']
        with patch.object(registry_sync,'_fetch',side_effect=registry_sync.Rejected('incomplete')):
            self.assertEqual(registry_sync.once()['outcome'],'incomplete')
        d=svc.read(self.admin,view='review')
        self.assertEqual(d['good']['id'],old)
        self.assertFalse(d['usable'])
        with self.assertRaises(svc.Conflict):
            svc.submit(self.admin,change(key,'link',observation=str(old),confirm='yes'))
        self.assertIn('приостановлено',self.client('73').get(PATH+'?view=review').text)
        self.assertEqual(self.client('72').get(PATH+'?view=review').status_code,403)

    def test_stale_snapshot_and_mismatch(self):
        key=svc.submit(self.owner,create())
        snapshot()
        old=svc.read(self.admin,view='review')['good']['id']
        snapshot()
        with self.assertRaises(svc.Conflict):
            svc.submit(self.admin,change(key,'link',observation=str(old),confirm='yes'))
        with migrations.connect() as db:
            db.execute("update registry_observations set observed_at=now()-interval '25 hours'")
        self.assertFalse(svc.read(self.admin,view='review')['usable'])

    def test_selected_registry(self):
        import httpx
        import json
        from tempfile import TemporaryDirectory
        from pathlib import Path
        with TemporaryDirectory() as d:
            f = Path(d)/'fixture'
            f.write_text('vibe_api_fixture_only',encoding='ascii')
            self.enterContext(patch.dict(os.environ,REGISTRY_VIBE_APP_IDS='slot,oem',REGISTRY_VIBE_KEY_FILE=str(f),
                                         REGISTRY_VIBE_KEY_SHA256=''))
            client = self.client('73')
            items = {'slot':('Тестовый календарь','1.2.3'),'oem':('Тестовая сводка','v0.5.0')}
            keys = {k:svc.submit(self.admin,create(title=t,version=v,stage='live',proposed_id='')) for k,(t,v) in items.items()}
            svc.submit(self.other,create(title='Другой проект',proposed_id='other'))
            responses = {}
            calls = []
            for k,(title,version) in items.items():
                responses[k] = dict(id=k,name=('Приложение: ' if k=='slot' else '')+title,author={'name':self.admin.login},
                    viewerState='owner',server=dict(status='RUNNING',lastDeployedAt='2026-12-10T09:00:00Z'),
                    sources=dict(latestVersionId='v17',latestSavedAt='2026-12-16T08:30:00Z'),description='private')
            def reply(req):
                calls.append(req.url.path)
                self.assertEqual(req.method,'GET')
                if req.url.path=='/v1/me':
                    return httpx.Response(200,json=dict(success=True,data=dict(type='personal',portal=svc.PORTAL,
                        owner={'userId':'73'},accessMode='READONLY',scopes=[])))
                self.assertIn(req.url.path,['/v1/applications/slot','/v1/applications/oem'])
                data=responses[req.url.path.split('/')[-1]]
                if isinstance(data,int):
                    return httpx.Response(data,text='private')
                if data is None:
                    raise httpx.ReadTimeout('private')
                return httpx.Response(200,json=dict(success=True,data=data))
            cls = httpx.Client
            def cycle():
                calls.clear()
                with patch.object(httpx,'Client',side_effect=lambda **kw:cls(transport=httpx.MockTransport(reply),**kw)):
                    result=registry_sync.once(selected=True)
                self.assertEqual(calls,['/v1/me','/v1/applications/slot','/v1/applications/oem'])
                return result['outcome']
            review=lambda:svc.read(self.admin,view='review')
            self.assertEqual(cycle(),'ok')
            first=review()
            self.assertEqual(first['good']['source'],'vibecode:selected')
            self.assertEqual(len(first['issues']),2)
            self.assertTrue(all(not row['linked_id'] for row in svc.read(self.admin)['rows']))
            observation=str(first['good']['id'])
            for k,(title,version) in items.items():
                svc.submit(self.admin,change(keys[k],'save',1,**inputs(title=title,version=version,stage='live',proposed_id=k)))
                svc.submit(self.admin,change(keys[k],'link',2,observation=observation,confirm='yes'))
            self.assertFalse(review()['issues'])
            page = client.get(PATH+'?view=review').text
            for value in ('Тестовый календарь','Тестовая сводка','v17','16.12.2026 · 11:30 МСК','10.12.2026 · 12:00 МСК','Требуют проверки · 0'):
                self.assertIn(value,page)
            self.assertNotIn('Другой проект',page)
            self.assertNotIn('private',json.dumps(review()['good']['items']))
            responses['slot']['sources']['latestVersionId']='v18'
            responses['oem']['server']['status']='STOPPED'
            self.assertEqual(cycle(),'ok')
            latest=review()
            self.assertEqual(len(latest['issues']),1)
            self.assertEqual(latest['issues'][0][-1],['Проверьте доступность сервера'])
            self.assertEqual(latest['good']['items']['slot']['version'],'v18')
            stored=responses['oem']
            responses['slot']['sources']['latestVersionId']='v19'
            for failure in (403,404,429,500,None):
                responses['oem']=failure
                self.assertEqual(cycle(),'network' if failure is None else 'http_'+str(failure))
                info=review()
                self.assertFalse(info['usable'])
                self.assertEqual(latest['good']['id'],info['good']['id'])
                self.assertEqual(info['good']['items']['slot']['version'],'v18')
            self.assertIn('прежние данные',client.get(PATH+'?view=review').text)
            responses['oem']=stored
            responses['oem']['server']['status']='RUNNING'
            self.assertEqual(cycle(),'ok')
            self.assertTrue(review()['usable'])
            self.assertEqual(review()['good']['items']['slot']['version'],'v19')
            self.assertFalse(review()['issues'])
            for k,(title,version) in items.items():
                state=svc.read(self.admin,project=str(keys[k]))
                self.assertEqual(state['row']['version'],version)
                self.assertEqual(state['row']['stage'],'live')
                self.assertEqual(state['row']['owner_subject'],self.admin.subject)
                self.assertEqual([x['action'] for x in state['history']],['link','save','create'])
            self.assertEqual(registry_sync.once()['outcome'],'configuration')
