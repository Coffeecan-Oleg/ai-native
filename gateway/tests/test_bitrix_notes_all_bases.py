"""Personal Bitrix grants exercised through MCP with an isolated REST transport."""
import json
import os
import unittest
from unittest.mock import patch

import httpx
import test_bitrix_note_search as existing
from gateway_mcp.services import auth, bitrix_identity, bitrix_notes, corporate_access


class AllBasesTests(unittest.TestCase):
    def setUp(self):
        self.fx = existing.BitrixNoteTests()
        self.fx.respond = self.respond
        self.addCleanup(self.fx.doCleanups)
        self.fx.setUp()
        self.enterContext(patch.dict(os.environ, {'GATEWAY_BITRIX_KB_ALL_BASES':'true'}))
        self.articles = {
            701: (29,'Настройка кабинета','Инструкция по настройке кабинета'),
            811: (27,'Настройка прибора','Проверьте диапазон прибора'),
            933: (None,'Личная ссылка','Материал по доступу к статье'),
        }
        self.visible = {'42':{701,811,933}, '43':{701}}
        self.archived = set()
        self.requests = []
        self.failure = None
        self.has_more = False
        member = existing.MEMBER
        def employee(subject):
            user = bitrix_identity.parse_subject(subject)[1]
            return dict(subject=subject, user_id=user, member_id=member, name='Synthetic', verified_at=0)
        bitrix_identity.current_employee.side_effect = employee
        def grant(provider, subject):
            user = bitrix_identity.parse_subject(subject)[1]
            data = json.loads(self.fx.record['access_token'])
            data['access_token'] = 'synthetic-' + user
            return dict(self.fx.record, access_token=json.dumps(data),
                        metadata={'portal':bitrix_identity.PORTAL,'user_id':user})
        self.fx.stored.side_effect = grant

    def sign_in(self, user):
        subject = 'bitrix24:'+existing.MEMBER+':'+user
        actor = corporate_access.delegated(corporate_access.fresh_actor(subject))
        self.fx.fixture.headers['Authorization'] = 'Bearer '+auth.mint_gateway_token(actor)
        self.fx.fixture.headers.pop('Mcp-Session-Id', None)
        self.fx.fixture.rpc({'method':'initialize','id':1,'params':{'protocolVersion':'2025-03-26',
                            'capabilities':{},'clientInfo':{'name':'second-employee','version':'1'}}})
        self.fx.fixture.rpc({'method':'notifications/initialized'})

    def respond(self, request):
        body = json.loads(request.content)
        user = body.pop('auth').removeprefix('synthetic-')
        assert user in self.visible
        method = request.url.path.removeprefix('/rest/api/')
        self.assertEqual((request.method, request.url.host), ('POST','akmetron.bitrix24.ru'))
        self.requests.append((user, method, body))
        if self.failure:
            return httpx.Response(self.failure[0], json={'error':{'code':self.failure[1]}})
        if method == 'note.document.search.list':
            self.assertEqual(set(body), {'query','pagination'})
            visible = self.visible[user] - self.archived
            items = [{'documentId':key,'collectionId':self.articles[key][0],'title':self.articles[key][1],
                      'snippet':'<b>Найдено</b> &amp; проверено','sharedAccess':key==933,'score':0.5}
                     for key in sorted(visible) if body['query'].casefold() in
                     ' '.join(self.articles[key][1:]).casefold()]
            limit = body['pagination']['limit']
            return httpx.Response(200, json={'result':{'items':items[:limit],
                                                       'hasMore':len(items)>limit or self.has_more}})
        self.assertEqual(method, 'note.document.get')
        self.assertEqual(set(body), {'id'})
        key = body['id']
        if key not in self.visible[user]:
            return httpx.Response(403,json={'error':{'code':'BITRIX_REST_V3_EXCEPTION_ACCESSDENIEDEXCEPTION'}})
        collection,title,text = self.articles[key]
        return httpx.Response(200,json={'result':{'item':{'id':key,'collectionId':collection,'title':title,
                              'markdown':text,'state':'archived' if key in self.archived else 'live'}}})

    def test_two_bases_read_and_source(self):
        hits = self.fx.search('Настройка',5)['documents']
        self.assertEqual({h['path'] for h in hits},{'bitrix24/notes/701.md','bitrix24/notes/811.md'})
        self.assertEqual(len(self.requests),1)
        self.assertEqual(hits[0]['snippet'],'Найдено & проверено')
        document = self.fx.read(811)[1]['document']
        self.assertEqual(document['content'],'Проверьте диапазон прибора')
        self.assertEqual(document['source_url'],'https://akmetron.bitrix24.ru/note/document/811/')

    def test_other_employee_does_not_inherit_results(self):
        self.assertEqual(len(self.fx.search('Настройка',5)['documents']),2)
        self.sign_in('43')
        data = self.fx.search('Настройка',5)
        self.assertEqual([x['title'] for x in data['documents']],['Настройка кабинета'])
        self.assertTrue(self.fx.read(811)[0]['isError'])
        self.assertEqual([x[0] for x in self.requests],['42','43','43'])

    def test_same_session_revocation_archive_and_direct_share(self):
        self.assertIn('document',self.fx.read(933)[1])
        self.assertEqual(self.fx.search('Личная ссылка')['documents'][0]['path'],'bitrix24/notes/933.md')
        self.visible['42'].remove(811)
        self.assertTrue(self.fx.read(811)[0]['isError'])
        self.assertEqual(self.fx.search('Настройка прибора')['documents'],[])
        self.archived.add(701)
        self.assertTrue(self.fx.read(701)[0]['isError'])
        self.assertEqual(self.fx.search('Настройка кабинета')['documents'],[])

    def test_limited_guide_flag_rollback_and_invalid_paths(self):
        for env in ({'GATEWAY_KNOWLEDGE_GUIDE_SUBJECT':existing.SUBJECT},{'GATEWAY_BITRIX_KB_ALL_BASES':'false'},
                    {'GATEWAY_BITRIX_KB_READ':'false'}):
            with patch.dict(os.environ,env):
                self.assertTrue(self.fx.read(811)[0]['isError'])
        for path in ('bitrix24/notes/0811.md','bitrix24/notes/811.md/extra','bitrix24/notes/-1.md',
                     'awareness/private.md'):
            result,_=self.fx.fixture.tool('gateway_knowledge_document_get',
                            {'document':path,'space':existing.protocol.SPACE})
            self.assertTrue(result['isError'])
        self.assertFalse(self.requests)

    def test_scope_revocation_never_contacts_portal(self):
        self.fx.fixture.grants.return_value=[{'effect':'deny','scope':'knowledge:read'}]
        self.assertTrue(self.fx.read(811)[0]['isError'])
        self.assertFalse(self.fx.search('Настройка')['ok'])
        self.assertFalse(self.requests)

    def test_reconnect_message_for_search_and_direct_read(self):
        self.fx.record['scopes']=['user_brief']
        result = self.fx.search('CORPORATE_ALLOWED',4)
        self.assertEqual(result['source_warning'],'bitrix_notes_reconnect_required')
        self.assertTrue(result['documents'])
        self.assertIn('Битрикс24',result['source_hint'])
        error,read = self.fx.read(811)
        self.assertTrue(error['isError'])
        self.assertEqual(read['error'],'bitrix_notes_reconnect_required')
        self.assertFalse(self.requests)

    def test_partial_rate_limit_and_length(self):
        self.failure=(429,'QUERY_LIMIT_EXCEEDED')
        with patch.object(bitrix_notes.external_limits,'cooldown'):
            data=self.fx.search('CORPORATE_ALLOWED',4)
        self.assertTrue(data['partial'])
        self.assertTrue(data['documents'])
        self.assertEqual(data['source_warning'],'bitrix_notes_unavailable')
        self.failure=None
        self.requests.clear()
        for word in ('', 'аб', 'а'*201):
            self.assertEqual(self.fx.search(word,4)['source_warning'],'bitrix_notes_query_length')
        self.assertFalse(self.requests)
        self.assertTrue(self.fx.search('Настройка',1)['bitrix_has_more'])
