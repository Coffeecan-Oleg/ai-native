"""MCP protocol and employee-specific CRM REST contract, entirely synthetic."""
import json
import os
import unittest
from unittest.mock import patch

import httpx
import test_corporate_stability as protocol
from test_bitrix_identity import MEMBER, RESPONSE, SUBJECT, TOKENS
from gateway_mcp.services import auth, bitrix_deals, bitrix_identity as identity, bitrix_notes
from gateway_mcp.services import corporate_access as access, external_limits, storage


class DealTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.dict(os.environ, {'GATEWAY_BITRIX_DEALS_READ': 'true', 'GATEWAY_BITRIX_KB_READ': 'true'}))
        self.fx = protocol.CorporateKnowledgeProtocolTests()
        self.addCleanup(self.fx.doCleanups)
        self.fx.setUp()
        identity.current_employee.side_effect = lambda sub: {'user_id': identity.parse_subject(sub)[1],
            'subject': sub, 'member_id': MEMBER, 'name': 'Fixture', 'verified_at': 0}
        self.scopes = ['user_brief', 'note', 'crm']
        self.enterContext(patch.object(storage, 'get_user_oauth_token', side_effect=self.grant))
        self.limiter = self.enterContext(patch.object(external_limits, 'require',
            side_effect=lambda route, actor: external_limits._Permit(route, actor.subject)))
        self.original_client = httpx.Client
        self.enterContext(patch.object(httpx, 'Client', side_effect=self.client))
        self.calls = []
        self.visible = {'42': [101, 102, 103], '43': [102]}
        self.rows = {i: {'id': i, 'title': 'Поставка ' + str(i), 'opportunity': 531.50,
                         'currencyId': 'RUB', 'companyId': 15, 'assignedById': 43 if i == 102 else 42,
                         'stageSemanticId': {101:'P', 102:'S', 103:'F'}[i],
                         'ufCrmPrivate': 'PRIVATE_FIELD', 'comments': 'private note'} for i in [101, 102, 103]}
        self.override = None

    def grant(self, provider, subject):
        self.assertEqual(provider, identity.PROVIDER)
        user = identity.parse_subject(subject)[1]
        return {'scopes': self.scopes, 'access_token': json.dumps({**TOKENS, 'access_token': 'fixture-' + user}),
                'metadata': {'user_id': user, 'portal': identity.PORTAL}}

    def client(self, **kwargs):
        self.assertFalse(kwargs['follow_redirects'])
        self.assertFalse(kwargs['trust_env'])
        return self.original_client(transport=httpx.MockTransport(self.respond), **kwargs)

    def respond(self, request):
        self.assertEqual(request.method, 'POST')
        self.assertEqual(str(request.url), 'https://akmetron.bitrix24.ru/rest/crm.item.list.json')
        body = json.loads(request.content)
        user = body.pop('auth').removeprefix('fixture-')
        f = body['filter']
        self.assertEqual(body, {'entityTypeId': 2, 'select': list(bitrix_deals.FIELDS), 'filter': f,
                                'order': {'id': 'ASC'}, 'start': -1})
        self.calls.append((user, f))
        if self.override is not None:
            return self.override
        rows = [self.rows[i] for i in self.visible[user]]
        for key in ('id', 'assignedById', 'companyId', 'stageSemanticId'):
            if '=' + key in f:
                rows = [row for row in rows if row[key] == f['=' + key]]
        rows = [r for r in rows if r['id'] > f.get('>id', 0) and f.get('%title', '') in r['title']]
        return httpx.Response(200, json={'result': {'items': rows}})

    def login(self, user, *, ceiling=None, tools=None):
        subject = 'bitrix24:' + MEMBER + ':' + user
        actor = access.delegated(access.fresh_actor(subject, ceiling=ceiling, tools=tools))
        self.fx.headers['Authorization'] = 'Bearer ' + auth.mint_gateway_token(actor)
        self.fx.headers.pop('Mcp-Session-Id', None)
        self.fx.rpc({'method':'initialize','id':1,'params':{'protocolVersion':'2025-03-26',
            'capabilities':{},'clientInfo':{'name':'synthetic-deal-test','version':'1'}}})
        self.fx.rpc({'method':'notifications/initialized'})

    def search(self, **filters):
        return self.fx.tool('gateway_deal_search', filters)[1]

    def get(self, deal_id):
        return self.fx.tool('gateway_deal_get', {'deal_id': deal_id})

    def tools(self):
        result = self.fx.rpc({'method': 'tools/list', 'id': 550})
        return {tool['name'] for tool in result['result']['tools']}

    def test_search_and_detail_use_the_requesting_employee(self):
        self.assertTrue(access.DEAL_TOOLS <= self.tools())
        first = self.search(query='Поставка', company_id=15)
        self.assertEqual([r['id'] for r in first['deals']], [101, 102, 103])
        self.assertEqual(self.get(101)[1]['deal']['url'], 'https://akmetron.bitrix24.ru/crm/deal/details/101/')
        self.assertNotIn('PRIVATE_FIELD', json.dumps(first))
        self.assertNotIn('comments', first['deals'][0])
        self.login('43')
        self.assertEqual([r['id'] for r in self.search(query='Поставка')['deals']], [102])
        hidden = self.get(101)
        self.assertTrue(hidden[0]['isError'])
        self.assertEqual(hidden[1], self.get(777)[1])
        self.assertEqual(hidden[1]['error'], 'not_found')
        self.assertEqual(self.calls[-1], ('43', {'=id': 777}))

    def test_read_revocation_in_open_session(self):
        self.assertTrue(self.get(101)[1]['ok'])
        self.visible['42'].remove(101)
        self.assertEqual(self.get(101)[1]['error'], 'not_found')
        self.assertEqual(self.search(query='101')['deals'], [])

    def test_mine_filter_and_keyset_paging(self):
        first = self.search(query='Пост', mine_only=True, limit=1)
        self.assertEqual(first['next_after_id'], 101)
        second = self.search(query='Пост', mine_only=True, limit=1, after_id=first['next_after_id'])
        self.assertEqual([r['id'] for r in second['deals']], [103])
        self.assertIsNone(second['next_after_id'])
        self.assertEqual(self.calls[-1], ('42', {'%title':'Пост', '=assignedById':42, '>id':101}))

    def test_open_won_and_lost_across_pipelines(self):
        for status, expected in [('open', 101), ('won', 102), ('lost', 103)]:
            with self.subTest(status=status):
                self.assertEqual([r['id'] for r in self.search(status=status)['deals']], [expected])

    def test_inconsistent_filter_results_fail_closed(self):
        self.override = httpx.Response(200, json={'result': {'items': [self.rows[102]]}})
        self.assertEqual(self.search(mine_only=True)['error'], 'unavailable')
        self.assertEqual(self.search(status='open')['error'], 'unavailable')
        self.assertEqual(self.search(company_id=17)['error'], 'unavailable')

    def test_gateway_denial_applies_to_existing_token_before_rest(self):
        self.assertTrue(self.get(101)[1]['ok'])
        self.fx.grants.return_value = [{'effect':'deny', 'scope':'deals:read'}]
        self.assertTrue(self.get(101)[0]['isError'])
        self.assertFalse(self.tools() & access.DEAL_TOOLS)
        self.assertEqual(len(self.calls), 1)

    def test_guide_old_token_and_tool_ceiling_do_not_gain_access(self):
        with patch.dict(os.environ, {'GATEWAY_KNOWLEDGE_GUIDE_SUBJECT': SUBJECT}):
            self.assertFalse(self.tools() & access.DEAL_TOOLS)
            self.assertTrue(self.get(101)[0]['isError'])
        self.login('42', ceiling=access.BASE_SCOPES)
        self.assertTrue(self.get(101)[0]['isError'])
        self.login('42', tools=['gateway_deal_search'])
        self.assertTrue(self.get(101)[0]['isError'])
        self.assertEqual(self.calls, [])

    def test_feature_switch_and_strict_portal_scopes(self):
        self.assertTrue(identity._allowed_scopes(set(self.scopes)))
        self.assertFalse(identity._allowed_scopes(set(self.scopes) | {'im'}))
        self.assertEqual(bitrix_notes._token(SUBJECT), 'fixture-42')
        with patch.dict(os.environ, {'GATEWAY_BITRIX_DEALS_READ': 'login-only'}):
            self.assertTrue(identity._allowed_scopes(set(self.scopes)))
            self.assertEqual(bitrix_notes._token(SUBJECT), 'fixture-42')
            self.assertFalse(self.tools() & access.DEAL_TOOLS)
            self.assertTrue(self.get(101)[0]['isError'])
        with patch.dict(os.environ, {'GATEWAY_BITRIX_DEALS_READ': ''}):
            self.assertFalse(identity._allowed_scopes(set(self.scopes)))
        self.assertEqual(self.calls, [])

    def test_personal_grant_missing_wrong_identity_or_expired(self):
        self.scopes.remove('crm')
        self.assertEqual(self.get(101)[1]['error'], 'reconnect_required')
        self.scopes.append('crm')
        bad = self.grant(identity.PROVIDER, SUBJECT)
        for field in ('user_id', 'portal'):
            with self.subTest(field=field), patch.object(storage, 'get_user_oauth_token',
                    return_value={**bad, 'metadata': {**bad['metadata'], field:'other'}}):
                self.assertEqual(self.get(101)[1]['error'], 'reconnect_required')
        with patch.object(storage, 'get_user_oauth_token', return_value={**bad, 'access_token':
                json.dumps({**TOKENS,'expires_at':0})}):
            self.assertEqual(self.get(101)[1]['error'], 'reconnect_required')
        self.assertEqual(self.calls, [])

    def test_portal_confirmed_grant_used_for_login_and_scoped_oauth(self):
        with patch.object(identity, '_request', return_value={'result': self.scopes}):
            validated = identity._validate_tokens({**RESPONSE, 'scope': 'app'})
            self.assertEqual(set(validated['scopes']), set(self.scopes))
        with patch.object(identity, '_request', return_value={'result': self.scopes + ['im']}):
            with self.assertRaises(PermissionError):
                identity._validate_tokens({**RESPONSE, 'scope': 'app'})
        from gateway_mcp.services.oauth_limits import limit_oauth_actor
        with patch.dict(os.environ, {'GATEWAY_MCP_OAUTH_SCOPES':'knowledge:read deals:read',
                                    'GATEWAY_MCP_OAUTH_TOOLS':'gateway_knowledge_search gateway_deal_search'}):
            actor = limit_oauth_actor(access.fresh_actor(SUBJECT), ['deals:read'])
        self.assertEqual(actor.scopes, ('deals:read',))
        self.assertIn('gateway_deal_search', actor.tool_allowlist)
        self.assertNotIn('gateway_deal_get', actor.tool_allowlist)

    def test_upstream_errors_are_safe_and_absence_is_distinct_from_an_outage(self):
        for status, body, expected in [(403, {'error':'ACCESS_DENIED'}, 'not_found'),
                (401, {'error':'expired_token'}, 'reconnect_required'),
                (500, {'error_description':'PRIVATE_FIELD'}, 'unavailable'),
                (302, {}, 'unavailable'), (200, {'result':{'items':[self.rows[102]]}}, 'unavailable')]:
            with self.subTest(status=status):
                self.override = httpx.Response(status, json=body)
                result, data = self.get(101)
                self.assertTrue(result['isError'])
                self.assertEqual(data['error'], expected)
                self.assertNotIn('PRIVATE_FIELD', json.dumps(result))

    def test_incomplete_or_oversize_response_is_an_error_not_an_empty_search(self):
        for reply in (httpx.Response(200, json={'result':{}}),
                      httpx.Response(200, content=b'x' * (bitrix_deals.MAX_BYTES + 1)),
                      httpx.Response(200, json={'result':{'items':[self.rows[102],self.rows[101]]}})):
            self.override = reply
            self.assertEqual(self.search()['error'], 'unavailable')

    def test_rate_limit_and_audit(self):
        self.assertTrue(self.search(query='Поставка')['ok'])
        self.limiter.side_effect = external_limits.LimitError()
        self.assertEqual(self.get(101)[1]['status'], 429)
        self.assertEqual(len(self.calls), 1)
        audit = (self.fx.temp/'audit.jsonl').read_text(encoding='utf-8')
        self.assertIn('gateway_deal_search', audit)
        for value in ('Поставка', 'fixture-42', '531.5', 'PRIVATE_FIELD'):
            self.assertNotIn(value, audit)
