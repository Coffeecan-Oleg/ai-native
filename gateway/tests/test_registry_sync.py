"""VibeCode contract tests with synthetic HTTP, no network."""
from copy import deepcopy
import hashlib
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import httpx
from gateway_mcp.services import registry_sync as sync
from gateway_mcp.services import application_registry as svc


def app(i):
    return {'id':'app-'+str(i),'name':'Дашборд','author':{'name':'Участник'},
            'server':{'status':'RUNNING','url':'private'},'sources':{'latestVersionId':'v2'},
            'description':'private','openUrl':'private'}


class Sync(unittest.TestCase):
    def setUp(self):
        self.me = dict(type='personal',portal=svc.PORTAL,owner={'userId':'91'},
                       accessMode='READONLY',scopes=['vibe:feedback'])
        self.views = {'mine':[app(i) for i in range(17)],'shared':[app(i) for i in range(17,22)]}
        self.calls = []
        self.edit = lambda d: d

    def upstream(self, req):
        self.assertEqual((req.method,req.url.scheme,req.url.host),('GET','https','vibecode.bitrix24.tech'))
        self.calls.append(req.url.path)
        if req.url.path == '/v1/me':
            return httpx.Response(200,json=dict(success=True,data=self.me))
        self.assertEqual(req.url.path,'/v1/applications')
        params = req.url.params
        rows = self.views[params['scope']]
        page = int(params['page'])
        data = dict(success=True,total=len(rows),page=page,limit=5,truncated=False,
                    data=rows[5*(page-1):5*page])
        return httpx.Response(200,json=self.edit(data))

    def load(self, **kw):
        with httpx.Client(transport=httpx.MockTransport(self.upstream)) as client:
            return sync.collect(client, '91', **kw)

    def test_paged_counts_no_namesake_merge_or_payload(self):
        items = self.load()
        self.assertEqual((len(items),len(self.calls)),(22,6))
        self.assertEqual(sum(it['scope']=='mine' for it in items.values()),17)
        self.assertNotIn('private',json.dumps(items))
        self.assertEqual(len(svc.compare([],dict(items=items))),22)

    def test_empty(self):
        self.views = dict(mine=[],shared=[])
        self.assertEqual(self.load(),{})

    def test_identity_fail_closed(self):
        original = deepcopy(self.me)
        for override in (dict(type='management'),dict(portal='foreign.test'),dict(owner={'userId':'92'}),
                         dict(accessMode='READWRITE'),dict(scopes=['extra']),dict(owner={'userId':None})):
            with self.subTest(override=override), self.assertRaises(sync.Rejected):
                self.me = {**original,**override}
                self.load()
        self.assertEqual(set(self.calls),{'/v1/me'})

    def test_pin_only_for_null_and_no_rights(self):
        self.me['owner']['userId'] = None
        self.assertEqual(len(self.load(pinned=True)),22)
        self.me['owner']['userId'] = '92'
        with self.assertRaises(sync.Rejected):
            self.load(pinned=True)

    def test_file_pin_and_closed_redirects(self):
        with tempfile.TemporaryDirectory() as d:
            f = Path(d)/'synthetic'
            key = 'vibe_api_'+'fixture-only'
            f.write_text(key,encoding='ascii')
            self.enterContext(patch.dict(os.environ,REGISTRY_VIBE_KEY_FILE=str(f),
                GATEWAY_BITRIX_OWNER_USER_ID='91',REGISTRY_VIBE_KEY_SHA256='wrong'))
            cls = httpx.Client
            with patch.object(httpx,'Client') as factory:
                with self.assertRaises(sync.Rejected):
                    sync._fetch()
                factory.assert_not_called()
                factory.side_effect = lambda **kw: cls(transport=httpx.MockTransport(self.upstream),**kw)
                os.environ['REGISTRY_VIBE_KEY_SHA256']=hashlib.sha256(key.encode()).hexdigest()
                self.me['owner']['userId']=None
                self.assertEqual(len(sync._fetch()),22)
                self.assertFalse(factory.call_args.kwargs['follow_redirects'])
                self.assertFalse(factory.call_args.kwargs['trust_env'])

    def test_duplicate_and_page_drift(self):
        for change in (dict(truncated=True),dict(page=3),dict(total=18),dict(limit=4),dict(data=[])):
            self.edit = lambda d: {**d,**change} if d['page']==2 else d
            with self.subTest(change=change), self.assertRaises(sync.Rejected):
                self.load()
        self.edit = lambda d:d
        self.views['shared'][0]=app(0)
        with self.assertRaises(sync.Rejected):
            self.load()

    def test_bad_pages_never_count_as_empty(self):
        for status in (301,401,403,429,500):
            with httpx.Client(transport=httpx.MockTransport(
                    lambda req: httpx.Response(status,text='private'))) as c:
                with self.assertRaisesRegex(sync.Rejected,'^http_'+str(status)+'$'):
                    sync.collect(c,'91')
        with patch.object(sync,'MAX_BODY',20),self.assertRaises(sync.Rejected):
            self.load()

    def test_bad_id(self):
        self.views['shared'][0]['id']='https://example.test/data'
        with self.assertRaises(ValueError):
            self.load()

    def test_differences(self):
        items = self.load()
        key = 'app-0'
        items[key]['status']='STOPPED'
        row=dict(proposed_id=key,linked_id=key,title='Сводка',owner_name='Другой',stage='live',version='v3')
        issues=svc.compare([row],dict(items=items))
        self.assertEqual(len(issues[0][-1]),3)
        self.assertNotIn('Отличается последняя сохранённая версия',issues[0][-1])
        self.assertEqual(len(svc.compare([row],dict(items={}))),1)
        self.assertFalse(svc.compare([row],None))
