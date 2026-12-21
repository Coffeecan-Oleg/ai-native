"""Synthetic local tests only. Never call a remote model from CI."""
import asyncio
import json
import os
import re
import unittest
from unittest.mock import patch

import httpx
from starlette.applications import Starlette

import test_bitrix_embed as frame
from test_bitrix_auth_flow import FakeServer
from gateway_mcp.routes import connection_diagnostics, in_app_help as web, platforma_guide, platforma_skills, training_admin
from gateway_mcp.services import help_qwen as q


class HelpHttp(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        frame.FrameHttpTests.setUp(self)
        self.launch_app = self.app
        self.enterContext(patch.dict(os.environ, {
            "GATEWAY_HELP_QWEN_USERS":"42", "GATEWAY_CORPORATE_SKILLS_ENABLED":"true",
            "GATEWAY_PLATFORMA_SKILL_LIBRARY_ENABLED":"true", "GATEWAY_BITRIX_DENIED_USER_IDS":"",
        }))
        fake = FakeServer()
        web.register_in_app_help(fake)
        connection_diagnostics.register_connection_diagnostics_routes(fake)
        platforma_skills.register_platforma_skill_routes(fake)
        self.app = frame.embed.BitrixFrameMiddleware(Starlette(routes=fake.routes))
        self.actor = frame.access.fresh_actor(frame.SUBJECT)
        self.headers = {"Origin":frame.BASE, "X-Platforma-Help":"1",
                        "Content-Type":"application/json","Sec-Fetch-Site":"same-origin"}
        self.body = {"page":"skills","signals":["notes"]}
        self.model = self.enterContext(patch.object(q, "classify", return_value="meeting"))

    async def call(self, body=None, headers=None, raw=None, path=web.ASK, cookie="signed"):
        async with frame.FrameHttpTests.client(self) as client:
            if cookie=="signed":
                client.cookies.set(frame.embed.COOKIE,self.token)
            elif cookie=="normal":
                client.cookies.set("gateway_token", self.normal)
            elif cookie=="wrong":
                client.cookies.set(frame.embed.COOKIE,self.normal)
            return await client.post(path, headers=self.headers if headers is None else headers,
                content=raw if raw is not None else json.dumps(self.body if body is None else body).encode())

    async def test_first_bitrix_launch_includes_help_and_preserves_sdk_and_frame(self):
        with patch.object(frame.embed,"complete_launch",return_value=self.employee), \
                patch.object(self,"app",self.launch_app):
            async with frame.FrameHttpTests.client(self) as client:
                for audience in ("42", "", "142"):
                    with patch.dict(os.environ, {"GATEWAY_HELP_QWEN_USERS":audience}):
                        r=await client.post("/auth/bitrix24/callback",params=frame.QUERY,
                            data=frame.FIELDS,headers={"Origin":frame.embed.PORTAL_ORIGIN})
                    self.assertEqual(r.status_code,200)
                    self.assertIn("Partitioned",r.headers["set-cookie"])
                    self.assertIn("/auth/bitrix24/frame-client.js",r.text)
                    csp=r.headers["content-security-policy"]
                    self.assertIn("frame-ancestors "+frame.embed.PORTAL_ORIGIN,csp)
                    self.assertIn("connect-src 'self'",csp)
                    if audience=="42":
                        self.assertIn('data-area="overview"',r.text)
                        nonce=re.search(r'<script nonce="([^"]+)"',r.text)[1]
                        self.assertIn("script-src 'self' 'nonce-"+nonce+"';",csp)
                    else:
                        self.assertNotIn('id="ak-help"',r.text)
                        self.assertIn('data-ak-workspace="home"', r.text)
                        nonce=re.search(r'<script nonce="([^"]+)"',r.text)[1]
                        self.assertIn("script-src 'self' 'nonce-"+nonce+"';",csp)
                        self.assertNotIn("'unsafe-inline'",csp.split('script-src')[1])
        self.model.assert_not_awaited()

    async def test_real_signed_frame_only_returns_predefined_key(self):
        response = await self.call()
        self.assertEqual(response.status_code,200)
        self.assertEqual(response.json(),{"topic":"meeting"})
        self.assertEqual(response.headers["cache-control"],"no-store")
        self.model.assert_awaited_once_with(frame.SUBJECT, "skills", self.body["signals"])

    async def test_personal_browser(self):
        self.assertEqual((await self.call(cookie="normal")).status_code,200)

    async def test_reject_arbitrary_and_ambiguous_values(self):
        for value in (None, {}, "", "notes", [False], [["notes"]], [], ["notes","notes"],
                      ["notes","private text"], list(q.SIGNALS)[:6], ["notes "], ["notes\0"]):
            self.assertEqual((await self.call(self.body|{"signals":value})).status_code,400)
        for raw in (b'{"page":"skills","signals":["notes"],"signals":["review"]}',
                    b'{"page":"skills","question":"any text"}'):
            self.assertEqual((await self.call(raw=raw)).status_code,400)
        self.model.assert_not_awaited()

    async def test_not_enabled_by_default_and_no_pilot_leakage(self):
        for who, status in [("",404),("142",403),("*",403),("42a",403)]:
            with patch.dict(os.environ,{"GATEWAY_HELP_QWEN_USERS":who}):
                self.assertEqual((await self.call()).status_code,status)
                self.assertNotIn("ak-help",connection_diagnostics._response(self.actor,"").body.decode())
        self.model.assert_not_awaited()

    async def test_no_anonymous_or_mcp_bearer(self):
        for cookie in ["wrong","none"]:
            self.assertEqual((await self.call(cookie=cookie)).status_code,403)
        self.assertEqual((await self.call(headers=self.headers|{"Authorization":"Bearer "+self.normal})).status_code,403)
        self.model.assert_not_awaited()

    async def test_no_cross_origin_or_plain_form(self):
        for field in ("Origin","X-Platforma-Help","Content-Type"):
            r = await self.call(headers={k:v for k,v in self.headers.items() if k!=field})
            self.assertIn(r.status_code,(400,403))
        for change in ({"Origin":"https://other.invalid"},{"Origin":"null"},{"Sec-Fetch-Site":"cross-site"},
                       {"Content-Type":"text/plain"},{"Content-Encoding":"gzip"}):
            self.assertIn((await self.call(headers=self.headers|change)).status_code,(400,403))
        self.model.assert_not_awaited()

    async def test_no_extra_context_or_bulk_input(self):
        for payload in ([],{},self.body|{"document":"synthetic"},self.body|{"page":"admin"},
                        self.body|{"page":[]},self.body|{"question":123},self.body|{"question":" "},
                        self.body|{"question":"Q"*301},self.body|{"question":"слово "*51}):
            self.assertIn((await self.call(body=payload)).status_code,(400,413))
        for raw in (b'{',b'\xff',b'{"page":"guide","question":"yes","question":"no"}'):
            self.assertEqual((await self.call(raw=raw)).status_code,400)
        self.assertEqual((await self.call(raw=b"x"*1600)).status_code,413)
        self.assertEqual((await self.call(path=web.ASK+'?q=x')).status_code,400)
        self.model.assert_not_awaited()

    async def test_obvious_private_values_blocked_before_model(self):
        for text in ("https://example.invalid/a","почта test@example.invalid","пароль: example",
                     "токен=example","Bearer example","Метка diag-123-taggg","мой телефон +7(111)222-33-44"):
            self.assertEqual((await self.call(self.body|{"question":text})).status_code,400)
        self.model.assert_not_awaited()

    async def test_personal_deny_and_service_account(self):
        with patch.dict(os.environ,{"GATEWAY_BITRIX_DENIED_USER_IDS":"42"}):
            self.assertEqual((await self.call()).status_code,403)
        with patch.dict(os.environ,{"GATEWAY_KNOWLEDGE_GUIDE_SUBJECT":frame.SUBJECT}):
            self.assertEqual((await self.call()).status_code,403)
        with patch.object(frame.storage,"list_active_scope_grants",return_value=[{"effect":"deny","scope":"skills:read"}]):
            self.assertEqual((await self.call()).status_code,403)
        self.model.assert_not_awaited()

    async def test_revocation_in_flight(self):
        async def change(*_):
            os.environ["GATEWAY_BITRIX_DENIED_USER_IDS"]="42"
            return "meeting"
        self.model.side_effect=change
        r = await self.call()
        self.assertEqual(r.status_code,403)
        self.assertNotIn("meeting",r.text)

    async def test_unavailable_model_keeps_static_choices(self):
        self.model.return_value=None
        r = await self.call()
        self.assertEqual(r.status_code,503)
        self.assertEqual(r.json(),{})
        self.assertIn("data-choice=",connection_diagnostics._response(self.actor,"").body.decode())

    async def test_get_only_never_asks_model(self):
        async with frame.FrameHttpTests.client(self) as client:
            client.cookies.set(frame.embed.COOKIE,self.token)
            result=await client.get(web.ASK)
            self.assertEqual(result.status_code,405)
            r=await client.get("/platforma/connection")
            self.assertEqual(r.status_code,200)
            self.assertIn('data-area="connection"',r.text)
            self.assertIn('/platforma/connection/download.js',r.text)
            self.assertIn(frame.embed.PORTAL_ORIGIN,r.headers["content-security-policy"])
        self.model.assert_not_awaited()

    async def test_download_package_is_personal_and_pinned(self):
        import hashlib, html
        sk = platforma_skills
        row = next(item for item in sk.corporate_skills.list_skills()['skills']
                   if item['name'] == 'datasheet-ru-localizer')
        row.update(origin='bundled', author='Встроенный навык', revision=0, can_rename=False, is_author=False)
        with patch.object(sk.skill_library, 'catalogue', return_value=[row]), patch.object(sk,'audit_event') as event:
            async with frame.FrameHttpTests.client(self) as client:
                client.cookies.set(frame.embed.COOKIE,self.token)
                page = await client.get('/platforma/skills/view?id='+row['name'])
                self.assertEqual(page.status_code, 200)
                self.assertIn('Скачать ZIP',page.text)
                self.assertIn('осциллограмм',page.text)
                self.assertIn("connect-src 'self'",page.headers['content-security-policy'])
                url = html.unescape(re.search(r'id="ak-zip"[^>]+href="([^"]+)"',page.text)[1])
                z = await client.get(url, headers={'Sec-Fetch-Site':'same-origin'})
                self.assertEqual(z.status_code,200)
                self.assertEqual(z.headers['content-type'],'application/zip')
                self.assertIn('no-store',z.headers['cache-control'])
                self.assertEqual(z.headers['x-package-sha256'],hashlib.sha256(z.content).hexdigest())
                self.assertEqual(z.content, sk.skill_packages.archive(row))
                for target, headers in [(url+'&pin=duplicate',{}), (url,{'Sec-Fetch-Site':'cross-site'}),
                                        (url, {'Authorization':'Bearer irrelevant'}), (url+'a',{})]:
                    self.assertEqual((await client.get(target,headers=headers)).status_code,403)
                client.cookies.clear()
                self.assertEqual((await client.get(url)).status_code,403)
                self.assertEqual(event.call_count,1)

    async def test_catalogue_and_upload_frame(self):
        with patch.object(platforma_skills.skill_library,"catalogue",return_value=[]), \
                patch.object(platforma_skills,"_bundled",return_value=[]):
            async with frame.FrameHttpTests.client(self) as client:
                client.cookies.set(frame.embed.COOKIE,self.token)
                for path, area in [('/platforma/skills','skills'),('/platforma/skills/upload','upload')]:
                    r = await client.get(path)
                    self.assertEqual(r.status_code,200)
                    self.assertIn('data-area="'+area+'"',r.text)
                    self.assertEqual(len(r.content),int(r.headers['content-length']))
                    nonce=re.search(r'<script nonce="([^"]+)"',r.text)[1]
                    csp=r.headers['content-security-policy']
                    self.assertIn("script-src 'nonce-"+nonce+"'",csp)
                    self.assertIn("form-action 'self'",csp)
                    self.assertNotIn("script-src 'unsafe-inline'",csp)
                    self.assertIn("connect-src 'self'",csp)
                    self.assertIn(frame.embed.PORTAL_ORIGIN,csp)
        self.model.assert_not_awaited()

    async def test_guide_nonce_and_overview(self):
        guide=platforma_guide.page_response(self.actor)
        csp=guide.headers["content-security-policy"]
        nonces=re.findall(r'<script nonce="([^"]+)"',guide.body.decode())
        for key in q.TOPICS:
            if key != "other":
                self.assertIn(f'id="topic-{key}"',guide.body.decode())
        with patch.dict(os.environ, {"GATEWAY_HELP_QWEN_USERS":""}):
            self.assertNotIn('class="guide-topic"',platforma_guide.page_response(self.actor).body.decode())
        self.assertEqual(len(nonces),2)
        self.assertEqual(len(set(nonces)),1)
        self.assertIn("script-src 'nonce-"+nonces[0]+"'",csp)
        self.assertIn("form-action 'none'",csp)
        overview=await training_admin.overview_response(self.actor)
        self.assertIn('data-area="overview"',overview.body.decode())

    async def test_no_panel_on_error(self):
        self.assertNotIn('id="ak-help"',connection_diagnostics._response(self.actor,"",400).body.decode())


def completion(topic):
    return {"model":q.MODEL,"choices":[{"finish_reason":"stop",
        "message":{"role":"assistant","content":topic}}]}


class LocalSelection(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.enterContext(patch.dict(os.environ, {"GATEWAY_HELP_QWEN_PORT":"18999"}))
        self.budget=self.enterContext(patch.object(q,"_budget",q.Limits()))
        self.calls=[]
        self.code=200
        self.response=completion("meeting")
        self.client=httpx.AsyncClient
        async def reply(request):
            self.calls.append(request)
            if isinstance(self.response,Exception):
                raise self.response
            return httpx.Response(self.code,headers={"location":"https://other.invalid/","content-type":"application/json"},
                stream=httpx.ByteStream(json.dumps(self.response).encode()))
        def factory(**kwargs):
            self.assertIs(kwargs["trust_env"],False)
            self.assertIs(kwargs["follow_redirects"],False)
            return self.client(transport=httpx.MockTransport(reply),**kwargs)
        self.enterContext(patch.object(q.httpx,"AsyncClient",side_effect=factory))

    async def predict(self):
        return await q.classify("bitrix24:private-user","skills",["notes"])

    async def test_missing_port_or_alternate_destination_never_sends(self):
        for value in ("", "22", "99999", "8080/path", "8080@other.invalid", "https://other.invalid"):
            with patch.dict(os.environ, {"GATEWAY_HELP_QWEN_PORT":value}):
                self.assertIsNone(await self.predict())
        self.assertEqual(self.calls, [])

    async def test_only_canonical_vocabulary_leaves_gateway(self):
        for bad in [("skills",["meeting notes"]), ("raw",["notes"]), ("skills",["raw","notes"])]:
            with self.assertRaises(ValueError):
                q.payload(*bad)
        self.assertEqual(q.payload("skills",["review","file"]), q.payload("skills",["file","review"]))
        for key in q.SIGNALS:
            body=q.payload("overview",[key])
            self.assertEqual(json.loads(body["messages"][1]["content"]),
                             {"раздел":q.PAGES["overview"],"признаки":[q.SIGNALS[key]]})

    async def test_private_url_only_and_minimal_context(self):
        self.assertEqual(await self.predict(),"meeting")
        self.assertEqual(len(self.calls),1)
        req=self.calls[0]
        self.assertEqual(str(req.url),"http://172.17.0.1:18999/v1/chat/completions")
        self.assertNotIn("authorization",req.headers)
        self.assertNotIn("cookie",req.headers)
        self.assertNotIn("private-user",req.content.decode())
        body=json.loads(req.content)
        self.assertEqual(body["model"],"qwen4-35b-a3b")
        self.assertEqual(len(body["messages"]),2)
        self.assertEqual(json.loads(body["messages"][1]["content"]),
                         {"раздел":"Каталог навыков","признаки":["итоги совещания"]})
        self.assertNotIn("tools",body)

    async def test_reject_foreign_actions_and_html(self):
        for answer in ["<img src=x>","meeting\nuse","https://other.invalid","crm","other more"]:
            self.response=completion(answer)
            self.assertIsNone(await self.predict())

    async def test_wrong_model_truncated_and_tool_result(self):
        for change in ({"model":"other"},{"choices":[]},{"choices":[{"finish_reason":"length"}]},
                      {"choices":[{"finish_reason":"stop","message":{"content":"meeting","role":"assistant","tool_calls":[{}]}}]}):
            self.response=completion("meeting")|change
            self.assertIsNone(await self.predict())

    async def test_no_follow_redirect_or_provider_fallback(self):
        for self.code in [307,401,500,429]:
            self.assertIsNone(await self.predict())
        self.assertEqual(len(self.calls),4)
        self.assertTrue(all(str(req.url)==q.endpoint() for req in self.calls))

    async def test_timeout_unreachable_oversized(self):
        for self.response in (httpx.ReadTimeout("test"),httpx.ConnectError("test"),completion("a"*16385)):
            self.assertIsNone(await self.predict())
        self.assertEqual(self.budget.busy,0)

    async def test_per_user_budget(self):
        for _ in range(6):
            self.assertEqual(await self.predict(),"meeting")
        self.assertIsNone(await self.predict())
        self.assertEqual(len(self.calls),6)
        self.assertEqual(self.budget.busy,0)

    async def test_total_and_simultaneous_budget(self):
        self.assertTrue(self.budget.begin("one"))
        self.assertTrue(self.budget.begin("two"))
        self.assertIsNone(await self.predict())
        self.budget.end()
        self.budget.end()
        for i in range(28):
            self.assertTrue(self.budget.begin(str(i)))
            self.budget.end()
        self.assertIsNone(await self.predict())
        self.assertEqual(len(self.calls),0)

    async def test_no_query_in_links(self):
        self.assertEqual(q.PAGES.keys(),web.PICKS.keys())
        for _, _, path, _ in q.TOPICS.values():
            self.assertIn(path.split("?")[0],frame.access.WEB_PATHS)
            self.assertFalse(path.startswith("//"))
