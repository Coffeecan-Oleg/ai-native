"""Private authorship reminders on a disposable DB. Never contact a real Bitrix portal."""
import asyncio
from concurrent.futures import ThreadPoolExecutor
import io
import json
import os
import re
import unittest
from unittest.mock import Mock, patch
from urllib.parse import parse_qs, urlsplit

from gateway_mcp.services import activity_delivery as transport, registry_notices as notices
from gateway_mcp.services import application_registry as svc, registry_discovery as discovery
from onboarding_tests import test_application_registry as t
from onboarding_tests import test_registry_inventory as inv

FLAG = 'GATEWAY_REGISTRY_AUTHOR_NOTICES'


class Transport(unittest.TestCase):
    def test_numeric_only(self):
        with patch.object(transport, 'credential_url') as secret:
            for uid in ('chat123', '-71', '７１', '0', '01', '', None, 71, '1/2', '1\n'):
                self.assertEqual(transport.send_personal(uid,'hello'), {'outcome':'rejected'})
            secret.assert_not_called()

    def test_private_post_has_no_group_fallback_or_previews(self):
        class Response(io.BytesIO):
            status = 200
        opener = Mock()
        opener.open.return_value = Response(b'{"result":987}')
        with patch.dict(os.environ, GATEWAY_ACTIVITY_DIALOG_ID='chat999'), \
             patch.object(transport, 'credential_url', return_value='https://example.invalid/test'), \
             patch.object(transport.urllib.request,'build_opener', return_value=opener):
            msg = notices.message(1)
            self.assertEqual(transport.send_personal('71',msg), {'outcome':'sent','message_id':987})
            self.assertEqual(json.loads(opener.open.call_args.args[0].data),
                             dict(DIALOG_ID='71', MESSAGE=msg, SYSTEM='N', URL_PREVIEW='N'))
            self.assertEqual(msg.splitlines()[-1],notices.ORIGIN+notices.INBOX)
            self.assertEqual(msg.count('https://'),1)
            self.assertNotIn('chat999',msg)
            self.assertNotIn('71',msg)

    def test_lifespan_separate_from_activity(self):
        from gateway_mcp.mcp_runtime import _frame_app
        async def app(scope,receive,send):
            await send({'type':'lifespan.startup.complete'})
            await send({'type':'lifespan.shutdown.complete'})
        async def send(msg):
            pass
        for group,private in ((False,False),(True,False),(False,True),(True,True)):
            with self.subTest(group=group,private=private), \
                 patch.object(transport,'configured',return_value=group), \
                 patch.object(notices,'enabled',return_value=private), \
                 patch.object(transport,'start_worker',return_value=(Mock(),None)) as activity, \
                 patch.object(notices,'start',return_value=(Mock(),None)) as personal:
                asyncio.run(_frame_app(app)({'type':'lifespan'},None,send))
                self.assertEqual((activity.called,personal.called),(group,private))
                if private:
                    self.assertTrue(personal.return_value[0].set.called)


@unittest.skipUnless(t.URL,'Disposable PostgreSQL required')
class Notices(unittest.TestCase):
    client = t.Registry.client
    dashboard = inv.Inventory.dashboard
    item = inv.Inventory.item

    def setUp(self):
        t.Registry.setUp(self)
        self.enterContext(patch.dict(os.environ,{FLAG:'true'}))
        self.enterContext(patch.object(notices,'ORIGIN',t.ORIGIN))
        self.enterContext(patch.object(transport,'credential_url',return_value='https://example.invalid/fixture'))
        self.group = self.enterContext(patch.object(transport,'send',side_effect=AssertionError))
        self.sender = self.enterContext(patch.object(transport,'send_personal',return_value=dict(outcome='sent',message_id=909)))
        self.addCleanup(self.group.assert_not_called)
        self.assertEqual(inv.sync_fixture(inv.feed())['outcome'],'ok')

    def invite(self,key='app17',user='71',kind='app'):
        svc.submit(self.admin,inv.action(self.item(key,kind),'invite',recipient=user))
        return self.item(key,kind)

    def ready(self):
        with t.migrations.connect() as db:
            db.execute("update registry_author_notices set ready_at=now()-interval '1 second' where status='queued'")

    def rows(self):
        with t.migrations.connect() as db:
            return db.execute('select * from registry_author_notices order by event_id').fetchall()

    def test_atomic_rollback_and_disabled_no_history(self):
        row=self.item()
        with self.assertRaises(RuntimeError), t.migrations.connect() as db:
            discovery.submit(db,self.admin,inv.action(row,'invite',recipient='71'))
            raise RuntimeError('transaction aborted')
        self.assertIsNone(self.item()['recipient'])
        with patch.dict(os.environ,{FLAG:'false'}):
            self.invite()
            self.assertEqual(notices.run_once(),'disabled')
        self.assertEqual(self.rows(),[])
        self.assertEqual(notices.run_once(),'idle')
        self.sender.assert_not_called()
        self.assertEqual(len(svc.read(self.owner,view='requests')['requests']),1)

    def test_seven_requests_two_private_messages(self):
        self.invite()
        self.invite('app18','72')
        self.assertEqual(notices.run_once(),'idle')
        self.assertTrue(all(119 < (r['ready_at']-r['updated_at']).total_seconds() <= 121 for r in self.rows()))
        self.ready()
        self.invite('s22','71','server')
        for n in range(19,22):
            self.invite('app'+str(n),'72')
        self.invite('s23','72','server')
        self.sender.side_effect=[dict(outcome='sent',message_id=i) for i in (909,910)]
        self.assertEqual([notices.run_once() for _ in range(3)],['sent','sent','idle'])
        self.assertEqual([c.args for c in self.sender.call_args_list],[('71',notices.message(2)),('72',notices.message(5))])
        self.assertNotIn('Отчёт',self.sender.call_args.args[1])
        self.assertNotIn('Сервер',self.sender.call_args.args[1])
        self.assertEqual([r['message_id'] for r in self.rows()],[909,910,909,910,910,910,910])
        self.assertEqual(self.dashboard()['stats']['bucket_waiting'],7)
        inv.sync_fixture(inv.feed())
        self.assertEqual(notices.run_once(),'idle')
        self.assertEqual(self.sender.call_count,2)

    def test_withdraw_claim_reject_rename_and_missing(self):
        svc.submit(self.admin,inv.action(self.invite(),'withdraw'))
        svc.submit(self.owner,inv.claim(self.invite('app18')))
        svc.submit(self.owner,inv.action(self.invite('app19'),'reject'))
        self.invite('app20')
        self.invite('app21')
        data=inv.feed()
        data['shared'][3]['name']='Changed'
        data['shared'].pop()
        inv.sync_fixture(data)
        self.ready()
        self.assertEqual(notices.run_once(),'idle')
        self.assertEqual([r['status'] for r in self.rows()],['cancelled']*5)
        self.sender.assert_not_called()

    def test_new_invite_never_reuses_old_revision(self):
        svc.submit(self.admin,inv.action(self.invite(),'withdraw'))
        self.invite(user='72')
        self.ready()
        self.assertEqual(notices.run_once(),'sent')
        self.sender.assert_called_once_with('72',notices.message(1))
        self.assertEqual([r['status'] for r in self.rows()],['cancelled','sent'])

    def test_freshness_and_channel_recovery(self):
        self.invite()
        self.ready()
        with patch.object(transport,'credential_url',side_effect=ValueError('hidden')):
            self.assertEqual(notices.run_once(),'credential_unavailable')
        with patch.dict(os.environ,GATEWAY_PUBLIC_URL='https://other.invalid'):
            self.assertEqual(notices.run_once(),'wrong_origin')
        inv.sync_fixture(inv.feed(),'http')
        self.assertEqual(notices.run_once(),'stale')
        self.assertIn('Ждём свежих',self.client().get(notices.INBOX).text)
        self.sender.assert_not_called()
        inv.sync_fixture(inv.feed())
        self.assertEqual(notices.run_once(),'sent')

    def test_expired_before_dispatch(self):
        self.invite()
        self.ready()
        with t.migrations.connect() as db:
            db.execute("update registry_discovery_events set recorded_at=now()-interval '25 hours'")
        self.assertEqual(notices.run_once(),'idle')
        self.assertEqual(self.item()['notice_status'],'expired')
        self.sender.assert_not_called()

    def test_wrong_portal_agent_and_denied_access(self):
        self.assertFalse(notices.allowed('bitrix24:'+'a'*32+':71'))
        with self.assertRaises(PermissionError):
            self.invite(user='74')
        with patch.dict(os.environ,GATEWAY_BITRIX_DENIED_USER_IDS='71'):
            with self.assertRaises(PermissionError):
                self.invite()
        self.invite()
        self.ready()
        with patch('gateway_mcp.services.storage.list_active_scope_grants',return_value=[dict(effect='deny',scope='skills:read')]):
            self.assertEqual(notices.run_once(),'cancelled')
        self.sender.assert_not_called()

    def test_ambiguous_never_repeated(self):
        self.invite()
        self.ready()
        self.sender.side_effect=TimeoutError('SECRET')
        self.assertEqual(notices.run_once(),'unknown')
        self.assertEqual(notices.run_once(),'idle')
        self.assertEqual(self.sender.call_count,1)
        self.assertNotIn('SECRET',str(self.rows()))
        self.assertIn('Доставка не подтверждена',self.client('73').get(t.PATH+'?view=inventory').text)

    def test_response_must_have_receipt(self):
        self.invite()
        self.ready()
        self.sender.return_value={'outcome':'sent','message_id':True}
        self.assertEqual(notices.run_once(),'unknown')
        self.assertIsNone(self.rows()[0]['message_id'])

    def test_gone_after_claim_is_not_resent_on_restart(self):
        self.invite()
        self.ready()
        with t.migrations.connect() as db:
            self.assertEqual(notices._claim(db)[0],'sending')
            db.execute("update registry_author_notices set updated_at=now()-interval '3 minutes'")
        self.assertEqual(notices.run_once(),'idle')
        self.assertEqual(self.rows()[0]['status'],'unknown')
        self.sender.assert_not_called()

    def test_only_explicit_limit_retried_with_bounded_backoff(self):
        self.invite()
        self.sender.return_value={'outcome':'rate_limited'}
        for i in range(3):
            self.ready()
            self.assertEqual(notices.run_once(),'limited')
            self.assertEqual(notices.run_once(),'idle')
            rec=self.rows()[0]
            self.assertEqual(rec['attempts'],i+1)
            if i<2:
                self.assertEqual((rec['ready_at']-rec['updated_at']).total_seconds(),(60,300)[i])
        self.assertEqual(self.sender.call_count,3)
        self.assertEqual(self.item()['notice_status'],'limited')

    def test_no_retry_of_explicit_denial(self):
        self.invite()
        self.ready()
        self.sender.return_value={'outcome':'rejected'}
        self.assertEqual(notices.run_once(),'rejected')
        self.assertEqual(notices.run_once(),'idle')
        self.assertEqual(self.sender.call_count,1)

    def test_concurrent_workers_send_once(self):
        self.invite()
        self.ready()
        with ThreadPoolExecutor(4) as pool:
            outcomes=list(pool.map(lambda _:notices.run_once(),range(4)))
        self.assertEqual(outcomes.count('sent'),1)
        self.assertEqual(self.sender.call_count,1)
        self.assertEqual(self.rows()[0]['attempts'],1)

    def test_link_login_personal_inbox_and_explicit_confirmation(self):
        row=self.invite()
        anon=self.client(user=None)
        redirect=anon.get(notices.INBOX)
        self.assertEqual(redirect.status_code,303)
        url=urlsplit(redirect.headers['location'])
        self.assertEqual(url.path,'/auth/bitrix24/login')
        self.assertEqual(parse_qs(url.query),{'next':[notices.INBOX]})
        for dest in (t.PATH,notices.INBOX+'&next=https://example.invalid',notices.INBOX+'&view=review'):
            self.assertEqual(anon.get(dest).status_code,403)
        self.assertEqual(anon.get(notices.INBOX,headers={'authorization':'Bearer x'}).status_code,403)
        self.assertNotIn(row['title'],self.client('72').get(notices.INBOX).text)
        self.assertNotIn(row['title'],self.client('73').get(notices.INBOX).text)
        employee=self.client('71',frame=False)
        page=employee.get(notices.INBOX)
        self.assertEqual(page.status_code,200)
        self.assertIn(row['title'],page.text)
        self.assertNotIn('Отчёт 18',page.text)
        self.assertFalse(self.item()['project_id'])
        post=lambda fields:employee.post(t.PATH+'/action',data=fields,headers={'origin':t.ORIGIN})
        self.assertEqual(post(inv.claim(row)).status_code,403)
        form=dict(inv.claim(row),csrf=re.search('name="csrf" value="([^"]+)"',page.text)[1])
        self.assertEqual(post(form).status_code,303)
        self.assertEqual(post(form).status_code,403)
        self.assertIn('нет открытых запросов',employee.get(notices.INBOX).text)
        self.assertEqual(len(svc.read(self.owner)['rows']),1)

    def test_oauth_roundtrip_uses_only_logged_in_identity(self):
        from gateway_mcp.routes import bitrix_auth
        from starlette.applications import Starlette
        from starlette.routing import Route
        routes=[]
        class Server:
            def custom_route(self,path,methods,**kwargs):
                def register(handler):
                    routes.append(Route(path,handler,methods=methods))
                    return handler
                return register
        t.ui.register_registry_routes(Server())
        bitrix_auth.register_bitrix_auth_routes(Server())
        row=self.invite()
        for user in ('71','72'):
            with t.TestClient(Starlette(routes=routes),base_url=t.ORIGIN,follow_redirects=False) as client:
                first=client.get(notices.INBOX)
                login=client.get(first.headers['location'])
                target=urlsplit(login.headers['location'])
                self.assertEqual(target.hostname,t.bitrix_identity.PORTAL)
                state=parse_qs(target.query)['state'][0]
                who=dict(subject=t.subject(user),**t.employee(t.subject(user)))
                params=dict(state=state,domain=target.hostname,code='synthetic',member_id=t.MEMBER)
                with patch.object(t.bitrix_identity,'complete_login',return_value=who):
                    back=client.get('/auth/bitrix24/callback',params=params)
                self.assertEqual(back.status_code,303)
                self.assertEqual(back.headers['location'],notices.INBOX)
                page=client.get(back.headers['location'])
                self.assertEqual(page.status_code,200)
                self.assertEqual(row['title'] in page.text,user=='71')
                self.assertFalse(self.item()['project_id'])

    def test_admin_can_distinguish_queued_sent_and_unavailable(self):
        self.invite()
        admin=self.client('73')
        inventory=t.PATH+'?view=inventory'
        self.assertIn('Личное сообщение в очереди',admin.get(inventory).text)
        with patch.object(transport,'credential_url',side_effect=ValueError('hidden')):
            self.assertIn('Отправка приостановлена',admin.get(inventory).text)
        self.ready()
        self.assertEqual(notices.run_once(),'sent')
        page=admin.get(inventory).text
        self.assertIn('Битрикс24 принял личное сообщение',page)
        self.assertIn('Ждём ответа · 1',page)
