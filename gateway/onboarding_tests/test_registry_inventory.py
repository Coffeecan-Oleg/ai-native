"""Disposable PostgreSQL, actual personal sessions, synthetic VibeCode and read-only template."""
import json
import os
import re
import unittest
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from unittest.mock import patch

import httpx
from onboarding_tests import test_application_registry as t
from gateway_mcp.services import application_registry as svc, registry_sync as sync, registry_guide as guide


def feed():
    mine = [dict(id='app'+str(i), name='Проект '+str(i),author={'name':'Тест'},
            server={'id':'s'+str(i),'status':'RUNNING'} if i<15 else None,
            sources={'latestVersionId':'v138'}) for i in range(17)]
    mine[1]['name']=mine[0]['name']
    shared = [dict(id='app'+str(i),name='Отчёт '+str(i),author={'name':t.PEOPLE['71']},
              server={'id':'s'+str(i),'status':'RUNNING'}) for i in range(17,22)]
    sources=[]
    for i in [*range(15),*range(17,26),*range(30,44)]:
        sources.append(dict(kind='server',ownerKey='s'+str(i),title='Сервер '+str(i),
            user={'name':t.PEOPLE['71'] if i>=17 else 'Тест'},server={'id':'s'+str(i),'deleted':i>=30},
            app={'id':'wrong'+str(i)},latestDownloadEndpoint='/never-fetch-private'))
    for i in range(4):
        sources.append(dict(kind='legacy-app',ownerKey='app'+str(i),title='Другая запись '+str(i),
                            app={'id':'app'+str(i)},user={'name':'Тест'}))
    return dict(mine=mine,shared=shared,sources=sources)


def read_fixture(data, bad=None):
    def answer(req):
        assert req.method=='GET' and req.url.host=='vibecode.bitrix24.tech'
        if req.url.path=='/v1/me':
            return httpx.Response(200,json=dict(success=True,data=dict(type='personal',portal=svc.PORTAL,
                owner={'userId':None},accessMode='READONLY',scopes=[])))
        assert req.url.path in ('/v1/applications','/v1/me/sources')
        label='sources' if req.url.path=='/v1/me/sources' else req.url.params['scope']
        rows=data[label]
        page=int(req.url.params['page'])
        obj=dict(success=True,page=page,limit=7,total=len(rows),data=rows[7*(page-1):7*page])
        if label!='sources':
            obj['truncated']=False
        if bad and label=='sources' and page==6:
            if bad=='http':
                return httpx.Response(403,text='hidden')
            obj['data']=[]
        return httpx.Response(200,json=obj)
    with httpx.Client(transport=httpx.MockTransport(answer)) as client:
        return sync.collect(client,'73',inventory=True,pinned=True)


def sync_fixture(data,bad=None):
    with patch.object(sync,'_fetch',side_effect=lambda **kw: read_fixture(data,bad)):
        return sync.once(inventory=True)


def action(row, name, **fields):
    return t.change(row['id'],name,row['revision'],confirm='yes',**fields)


def claim(row):
    return action(row,'claim',purpose='Для проверки отчётов',stage='testing',version='1.0',origin='independent')


class Collector(unittest.TestCase):
    def test_hourly(self):
        class EndOfCheck(Exception):
            pass
        with patch.object(sync,'once',return_value={'outcome':'ok','count':22}) as call, \
                patch.object(sync.time,'sleep',side_effect=[None,EndOfCheck]) as wait:
            with self.assertRaises(EndOfCheck):
                sync.run(60,inventory=True)
            self.assertEqual(call.call_count,2)
            self.assertEqual([x.args[0] for x in wait.call_args_list],[3600,3600])
            self.assertTrue(all(x.kwargs=={'inventory':True} for x in call.call_args_list))

    def test_strict_separation(self):
        apps,signals=read_fixture(feed())
        self.assertEqual(len(apps),22)
        self.assertEqual(len(signals),8)
        self.assertEqual(sum(bool(x.get('server_match')) for x in apps.values()),20)
        self.assertIn(('legacy-app','app0'),signals)
        self.assertNotIn('wrong',str((apps,signals)))
        self.assertNotIn('private',str((apps,signals)))

    def test_guardrails(self):
        for args in ({},{'pinned':True,'selected':True},{'pinned':True,'names':['one','two']}):
            with self.assertRaises(sync.Rejected):
                sync.collect(None,'73',inventory=True,**args)
        for field in ('ownerKey','kind'):
            data=feed()
            data['sources'][1][field]='wrong'
            with self.assertRaises(sync.Rejected):
                read_fixture(data)
        data=feed()
        data['sources'].append(data['sources'][0])
        with self.assertRaises(sync.Rejected):
            read_fixture(data)

    def test_late_partial_page(self):
        for error in ('http','short'):
            with self.assertRaises(sync.Rejected):
                read_fixture(feed(),error)

    def test_ambiguous_server(self):
        data=feed()
        data['mine'][0]['server']['id']='s1'
        apps,_=read_fixture(data)
        self.assertTrue(apps['app1']['check_owner'] and apps['app0']['check_owner'])


@unittest.skipUnless(t.URL,'Disposable PostgreSQL required')
class Inventory(unittest.TestCase):
    setUp=t.Registry.setUp
    client=t.Registry.client

    def dashboard(self,**params):
        return svc.read(self.admin,view='inventory',**params)

    def item(self,key='app17',kind='app'):
        return next(r for r in self.dashboard()['entries'] if (r['kind'],r['external_id'])==(kind,key))

    def invite(self):
        sync_fixture(feed())
        svc.submit(self.admin,action(self.item(),'invite',recipient='71'))
        return self.item()

    def test_two_cycles_and_new(self):
        data=feed()
        sync_fixture(data)
        orig=self.item()
        sync_fixture(data)
        self.assertEqual(self.item(),dict(orig,seen_at=self.item()['seen_at']))
        stats=self.dashboard()['stats']
        self.assertEqual((stats['apps'],stats['matched'],stats['bucket_signals']),(22,20,8))
        new=deepcopy(data['mine'][15])
        new.update(id='one-more',name='Второй проект')
        data['mine'].append(new)
        sync_fixture(data)
        self.assertEqual(self.dashboard()['stats']['apps'],23)
        self.assertEqual(len(self.dashboard(query='второй')['entries']),1)
        self.assertEqual(len(self.dashboard(query='Проект 0')['entries']),2)

    def test_visibility_rename_and_reappear(self):
        row=self.invite()
        data=feed()
        data['shared'][0]['name']='Переименован'
        sync_fixture(data)
        self.assertIsNone(self.item()['recipient'])
        self.assertEqual(row['id'],self.item()['id'])
        with self.assertRaises(PermissionError):
            svc.submit(self.owner,claim(row))
        data['shared'].pop(0)
        sync_fixture(data)
        self.assertFalse(self.item()['visible'])
        sync_fixture(feed())
        self.assertTrue(self.item()['visible'])
        self.assertEqual(self.item()['id'],row['id'])

    def test_partial_never_overwrites_or_authorizes(self):
        row=self.invite()
        for bad in ('http','short'):
            self.assertNotEqual(sync_fixture(feed(),bad)['outcome'],'ok')
            self.assertFalse(self.dashboard()['active'])
            self.assertEqual(row['seen_at'],self.item()['seen_at'])
            self.assertFalse(svc.read(self.owner)['requests'])
            with self.assertRaises(svc.Conflict):
                svc.submit(self.owner,claim(row))
        sync_fixture(feed())
        self.assertEqual(len(svc.read(self.owner)['requests']),1)

    def test_only_invited_actor_and_admin_link(self):
        row=self.invite()
        with self.assertRaises(PermissionError):
            svc.submit(self.other,claim(row))
        with self.assertRaises(ValueError):
            svc.submit(self.owner,dict(claim(row),proposed_id='other'))
        with self.assertRaises(PermissionError):
            svc.read(self.other,view='inventory')
        self.assertEqual(svc.read(self.other)['requests'],[])
        key=svc.submit(self.owner,claim(row))
        project=svc.read(self.owner,project=str(key))['row']
        self.assertEqual(project['author_subject'],self.owner.subject)
        self.assertIsNone(project['linked_id'])
        self.assertEqual(project['proposed_id'],'app17')
        confirm=t.change(key,'link',confirm='yes',observation=str(self.dashboard()['last']['id']))
        with self.assertRaises(PermissionError):
            svc.submit(self.owner,confirm)
        svc.submit(self.admin,confirm)
        self.assertEqual(self.item()['bucket'],'linked')
        self.assertFalse([i for i in svc.read(self.admin,view='review')['issues'] if i[0]])
        with self.assertRaises(PermissionError):
            svc.submit(self.owner,claim(row))

    def test_claim_race(self):
        row=self.invite()
        def accept(_):
            try:
                return svc.submit(self.owner,claim(row))
            except (PermissionError,svc.Conflict):
                return None
        with ThreadPoolExecutor(2) as pool:
            self.assertEqual(sum(bool(k) for k in pool.map(accept,[1,2])),1)
        self.assertEqual(len(svc.read(self.owner)['rows']),1)

    def test_source_never_becomes_an_app_id(self):
        sync_fixture(feed())
        for key,kind in [('s22','server'),('app1','legacy-app')]:
            svc.submit(self.admin,action(self.item(key,kind),'invite',recipient='71'))
            project=svc.submit(self.owner,claim(self.item(key,kind)))
            row=svc.read(self.admin,project=str(project))['row']
            self.assertIsNone(row['proposed_id'])
            self.assertIsNone(row['linked_id'])
        data=feed()
        data['shared'].append(dict(id='real',name='Открыто',server={'id':'s22'}))
        sync_fixture(data)
        self.assertEqual(self.item('real')['bucket'],'review')
        with self.assertRaises(svc.Conflict):
            svc.submit(self.admin,action(self.item('real'),'invite',recipient='71'))

    def test_reject_withdraw_ignore(self):
        row=self.invite()
        svc.submit(self.owner,action(row,'reject'))
        self.assertFalse(svc.read(self.owner)['rows'])
        for op,params in [('invite',dict(recipient='72')),('withdraw',{}),('ignore',{}),('restore',{})]:
            svc.submit(self.admin,action(self.item(),op,**params))
        self.assertFalse(self.item()['dismissed'])
        self.assertEqual(self.dashboard()['events'][0]['action'],'restore')

    def test_frame(self):
        sync_fixture(feed())
        admin,owner,other=self.client('73'),self.client(),self.client('72')
        target=t.PATH+'?view=inventory'
        self.assertEqual(owner.get(target).status_code,403)
        page=admin.get(target)
        self.assertEqual(page.status_code,200)
        self.assertIn('Отчёт 17',page.text)
        self.assertIn('frame-ancestors https://akmetron.bitrix24.ru',page.headers['content-security-policy'])
        form=action(self.item(),'invite',recipient='71')
        post=lambda client,data:client.post(t.PATH+'/action',data=data,headers={'origin':t.ORIGIN})
        self.assertEqual(post(admin,form).status_code,403)
        def sign(response,values):
            return dict(values,csrf=re.search('name="csrf" value="([^"]+)"',response.text)[1])
        self.assertEqual(post(admin,sign(page,form)).status_code,303)
        self.assertNotIn('Отчёт 17',other.get(t.PATH).text)
        home=owner.get(t.PATH)
        self.assertIn('Отчёт 17',home.text)
        self.assertNotIn('Отчёт 18',home.text)
        goto=post(owner,sign(home,claim(self.item())))
        self.assertEqual(goto.status_code,303)
        self.assertEqual(other.get(goto.headers['location']).status_code,403)
        self.assertIn('Шаблон навыка недоступен',owner.get(goto.headers['location']).text)

    def test_document(self):
        key=svc.submit(self.owner,claim(self.invite()))
        get=lambda actor:svc.read(actor,project=str(key))
        form=t.change(key,'guide',**{k:'Шаг <1>' for k in guide.FIELDS})
        with self.assertRaises(PermissionError):
            svc.submit(self.admin,form)
        with self.assertRaises(ValueError):
            svc.submit(self.owner,dict(form,steps='password=fixture'))
        self.assertNotIn('guide',get(self.admin))
        svc.submit(self.owner,form)
        with self.assertRaises(svc.Conflict):
            svc.submit(self.owner,form)
        with patch.object(guide,'_template',return_value=(guide.SECTIONS,'local')):
            draft=get(self.owner)['guide']
            self.assertFalse(draft['missing'])
            self.assertIn('Шаг',draft['markdown'])
            self.assertNotIn('<1>',draft['markdown'])
            svc.submit(self.owner,t.change(key,'save',2,**t.inputs(version='2')))
            self.assertTrue(get(self.owner)['guide']['stale'])

    def test_guide_retains_previous_reader_vocabulary(self):
        key=svc.submit(self.owner,claim(self.invite()))
        svc.submit(self.owner,t.change(key,'guide',**{k:'Внутренний текст' for k in guide.FIELDS}))
        with t.migrations.connect() as db:
            prior=db.execute('select action,snapshot from registry_revisions where project_id=%s and revision=2',
                             (key,)).fetchone()
        self.assertEqual(prior['action'],'save')
        self.assertTrue(prior['snapshot']['guide_updated'])
        self.assertNotIn('Внутренний текст',str(prior['snapshot']))
        self.assertEqual(svc.read(self.owner,project=str(key))['history'][0]['action'],'guide')

    def test_download_permissions(self):
        key=svc.submit(self.owner,claim(self.invite()))
        path=t.PATH+'?id='+str(key)+'&download=guide&revision='
        with patch.object(guide,'_template',return_value=(guide.SECTIONS,'demo')):
            owner=self.client()
            self.assertEqual(self.client('72').get(path+'1').status_code,403)
            self.assertEqual(self.client('73').get(path+'1').status_code,403)
            self.assertEqual(owner.get(path+'2').status_code,409)
            result=owner.get(path+'1')
            self.assertEqual(result.status_code,200)
            self.assertEqual(result.headers['cache-control'],'no-store')
            self.assertIn('attachment',result.headers['content-disposition'])
            self.assertIn('Для проверки отчётов',result.text)
        self.assertEqual(owner.get(path+'1').status_code,403)

    def test_skill_unavailable_or_updated(self):
        key=svc.submit(self.owner,claim(self.invite()))
        with patch.dict(os.environ,GATEWAY_REGISTRY_GUIDE_SKILL_ID='shared-'+'a'*32):
            doc={'skill':os.environ['GATEWAY_REGISTRY_GUIDE_SKILL_ID'],'content':'akmetron-app-documentation',
                 'skill_version':'1.3.0','manifest_sha256':'m'}
            with patch.object(guide.corporate_skills,'read_skill',side_effect=[doc,dict(doc,manifest_sha256='second')]):
                self.assertNotIn('markdown',svc.read(self.owner,project=str(key))['guide'])
            with patch.object(guide.corporate_skills,'read_skill',side_effect=PermissionError):
                self.assertNotIn('markdown',svc.read(self.owner,project=str(key))['guide'])

    def test_existing_link_and_duplicate_proposal(self):
        sync_fixture(feed())
        key=svc.submit(self.owner,t.create(proposed_id='app17',title='Отчёт 17'))
        with self.assertRaises(svc.Conflict):
            svc.submit(self.admin,action(self.item(),'invite',recipient='71'))
        self.assertEqual(self.item()['related'][0]['id'],key)
        self.assertEqual(self.item()['bucket'],'review')
        svc.submit(self.admin,t.change(key,'link',confirm='yes',observation=str(self.dashboard()['last']['id'])))
        self.assertEqual(self.item()['bucket'],'linked')
        self.assertEqual(self.dashboard()['stats']['linked'],1)
