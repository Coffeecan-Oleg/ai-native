"""Exercise browser credentials and personal filtering without PostgreSQL or network calls."""
import json
import os
import unittest
from unittest.mock import patch

from starlette.applications import Starlette

import test_bitrix_embed as frame
from test_bitrix_auth_flow import FakeServer
from test_employee_tasks import ROWS
from gateway_mcp.routes import platforma_skills as portal
from gateway_mcp.services import skill_workspace as prefs
from gateway_mcp.services.policy import GatewayActor


URL = '/platforma/skills/personal'
HEADERS = {'Origin': frame.BASE, 'X-Platforma-Workspace': '1', 'Content-Type': 'application/json'}


class Workspace(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        frame.FrameHttpTests.setUp(self)
        self.enterContext(patch.dict(os.environ, {
            'GATEWAY_CORPORATE_SKILLS_ENABLED':'true', 'GATEWAY_PLATFORMA_SKILL_LIBRARY_ENABLED':'true',
        }))
        fake = FakeServer()
        portal.register_platforma_skill_routes(fake)
        self.app = frame.embed.BitrixFrameMiddleware(Starlette(routes=fake.routes))
        self.actor = frame.access.fresh_actor(frame.SUBJECT)
        self.rows = ROWS + [dict(ROWS[0], name='private-skill', publication_state='draft', title='Secret')]
        self.enterContext(patch.object(portal.corporate_skills, 'list_skills', return_value={'skills':self.rows}))
        self.db = self.enterContext(patch.object(prefs.skill_library, '_db'))
        self.conn = self.db.return_value.__enter__.return_value
        self.conn.execute.return_value.fetchone.return_value = None
        self.conn.execute.return_value.fetchall.return_value = []

    async def test_signed_frame_and_personal_write(self):
        async with frame.FrameHttpTests.client(self) as c:
            c.cookies.set(frame.embed.COOKIE, self.token)
            r = await c.get(URL, headers=HEADERS)
            self.assertEqual(r.status_code, 200)
            self.assertIn('Partitioned', r.headers['set-cookie'])
            self.assertIn('no-store', r.headers['cache-control'])
            self.assertNotIn('private-skill', r.text)
            self.assertNotIn('prompt', r.json()['items'][-1])
            self.assertNotIn(frame.SUBJECT, r.text)
            form = dict(csrf=r.json()['csrf'], action='favorite', ids=['uploaded-one'])
            r = await c.post(URL, headers=HEADERS, json=form)
            self.assertEqual(r.json(), {'saved':True})
            self.assertEqual(self.conn.execute.call_args.args[1], (frame.SUBJECT,'platforma-shared','uploaded-one'))

    async def test_require_personal_cookie_and_exact_origin(self):
        async with frame.FrameHttpTests.client(self) as c:
            self.assertEqual((await c.get(URL, headers=HEADERS)).status_code, 403)
            c.cookies.set('gateway_token', self.normal)
            for extras in ({'Authorization':'Bearer '+self.normal}, {'Sec-Fetch-Site':'cross-site'}):
                self.assertEqual((await c.get(URL, headers=HEADERS | extras)).status_code, 403)
            self.assertEqual((await c.get(URL+'?actor=other', headers=HEADERS)).status_code, 403)
            self.assertEqual((await c.get(URL)).status_code, 403)
            self.db.assert_not_called()
            token = (await c.get(URL, headers=HEADERS)).json()['csrf']
            form = dict(csrf=token, action='recent', ids=['meeting-protocol'])
            self.db.reset_mock()
            for body, headers, code in [
                (form, {'Origin':'https://other.invalid'}, 403), (form | {'csrf':'bad'}, {}, 403),
                (form | {'actor_subject':'other'}, {}, 400), (form | {'ids':['private-skill']}, {}, 400),
                (form | {'ids':['a'*2049]}, {}, 400), (form, {'Content-Type':'text/plain'}, 400),
            ]:
                self.assertEqual((await c.post(URL, headers=HEADERS | headers, json=body)).status_code, code)
            raw = json.dumps(form)[:-1] + ',"ids":[]}'
            self.assertEqual((await c.post(URL, headers=HEADERS, content=raw)).status_code, 400)
            self.db.assert_not_called()

    def test_quick_start_only_distinct_approved_choices(self):
        for ids in [[], ['meeting-protocol']*3, ['uploaded-one','meeting-protocol','akmetron-it-ticket'],
                    ['meeting-protocol','private-skill','akmetron-it-ticket'], [None,3,{}]]:
            with self.assertRaises(ValueError):
                prefs.save(self.actor, self.rows, 'quick', ids)
        self.db.assert_not_called()
        ids = [r['name'] for r in ROWS[:3]]
        prefs.save(self.actor, self.rows, 'quick', ids)
        self.assertEqual(self.conn.execute.call_args.args[1], (frame.SUBJECT, ids))
        prefs.save(self.actor, self.rows, 'reset', [])
        self.assertEqual(self.conn.execute.call_args.args[1], (frame.SUBJECT, None))

    def test_stale_references_filtered_by_pack_and_publication(self):
        self.conn.execute.return_value.fetchone.return_value = {
            'quick_ids':['private-skill','uploaded-one','removed'], 'recent_ids':['private-skill','meeting-protocol']}
        self.conn.execute.return_value.fetchall.return_value = [
            {'skill_id':k,'skill_pack':'akmetron-corporate'} for k in ('uploaded-one','private-skill','meeting-protocol')]
        state = prefs.read(self.actor, self.rows)
        self.assertEqual(state['recent'], ['meeting-protocol'])
        self.assertEqual(state['favorites'], ['meeting-protocol'])
        self.assertEqual(set(state['quick']), {r['name'] for r in ROWS[:3]})

    def test_scope_revocation_and_limited_sessions(self):
        for actor in (GatewayActor(subject=frame.SUBJECT), GatewayActor(subject=frame.SUBJECT,
                      scopes=('skills:read',),tool_allowlist=('gateway_corporate_skill_list',))):
            with self.assertRaises(PermissionError):
                prefs.read(actor, self.rows)
        with patch.dict(os.environ, {'GATEWAY_BITRIX_DENIED_USER_IDS':'42'}):
            with self.assertRaises(PermissionError):
                prefs.save(self.actor, self.rows, 'recent', ['meeting-protocol'])
        self.db.assert_not_called()

    async def test_personal_catalogue_order_and_filters(self):
        self.conn.execute.return_value.fetchone.return_value = {'recent_ids':['meeting-protocol','akmetron-it-ticket']}
        async with frame.FrameHttpTests.client(self) as c:
            c.cookies.set('gateway_token', self.normal)
            r = await c.get('/platforma/skills?section=recent&layout=list')
            self.assertEqual(r.status_code, 200)
            self.assertLess(r.text.index('id=meeting-protocol'), r.text.index('id=akmetron-it-ticket'))
            self.assertIn('name="section" value="recent"', r.text)
            self.assertNotIn('uploaded-one', r.text)
            for query in ('section=other', 'section=recent&section=all', 'section=favorites&subject=11'):
                self.assertEqual((await c.get('/platforma/skills?'+query)).status_code, 409)
