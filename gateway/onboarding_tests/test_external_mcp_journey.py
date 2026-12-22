"""Synthetic corporate identities, a disposable DB, real Gateway and a fake upstream."""
import asyncio
import json
import os
from pathlib import Path
import re
import secrets
import tempfile
import time
import unittest
from unittest.mock import patch
from uuid import uuid4

from starlette.testclient import TestClient

from gateway_mcp.routes.external_mcp import PATH
from gateway_mcp.services import (auth, bitrix_identity, corporate_access as access,
                                  external_mcp as service, external_protocol as protocol,
                                  migrations, platforma_onboarding)


@unittest.skipUnless(os.getenv("ONBOARDING_TEST_DATABASE_URL"), "Requires disposable PostgreSQL")
class ExternalJourney(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.member = uuid4().hex
        self.key = "lab-" + self.member[:10]
        self.entry = dict(label="Справочник оборудования", url="https://lab.example.org/mcp",
            auth="none", kopecks=25, tools={
                "lookup": dict(title="Найти прибор по коду", fields={"code": "string"}),
                "manual": dict(title="Открыть описание модели", fields={"model": "string"})})
        profile = self.home / "profiles.json"
        profile.write_text(json.dumps({"profiles": {"fixture": {"documents": {
            access.SPACE: {p: {} for p in platforma_onboarding.DOCUMENTS}}}}}), encoding="utf-8")
        self.base = "https://gateway.example.invalid"
        self.enterContext(patch.dict(os.environ, {
            "GATEWAY_DATABASE_URL": os.environ["ONBOARDING_TEST_DATABASE_URL"],
            "GATEWAY_LOGIN_PROVIDER": "bitrix24", "GATEWAY_BITRIX_OWNER_USER_ID": "21",
            "GATEWAY_BITRIX_MEMBER_ID": self.member, "GATEWAY_EXTERNAL_MCP_ENABLED": "true",
            "GATEWAY_EXTERNAL_MCP_CATALOG": json.dumps({self.key: self.entry}),
            "GATEWAY_ADDON_PROFILES_FILE": str(profile), "GATEWAY_PLATFORMA_OWNER_SUBJECT": "fixture",
            "GATEWAY_AUTH_ENABLED": "true", "GATEWAY_HOST": "0.0.0.0",
            "GATEWAY_PUBLIC_URL": self.base, "GATEWAY_ISSUER_URL": self.base,
            "GATEWAY_RESOURCE_URL": self.base + "/mcp", "GATEWAY_JWT_SECRET": secrets.token_hex(32)}))

        def identity(subject):
            member, user = bitrix_identity.parse_subject(subject)
            if member != self.member:
                raise PermissionError()
            return dict(subject=subject, user_id=user, name="Тестовый сотрудник", verified_at=time.time(),
                        departments=["7"] if user == "43" else ["8"])

        self.enterContext(patch.object(bitrix_identity, "current_employee", side_effect=identity))
        self.actors = {n: access.fresh_actor("bitrix24:" + self.member + ":" + n)
                       for n in ("21", "42", "43", "44")}
        self.tokens = {n: auth.mint_gateway_token(a) for n, a in self.actors.items()}
        from gateway_mcp.server import create_mcp
        server = create_mcp()
        self.http = self.enterContext(TestClient(server.streamable_http_app(), base_url=self.base))
        self.calls = []
        self.failure = False

        async def provider(key, entry, name=None, args=None):
            self.calls.append(name)
            if self.failure:
                raise protocol.Failure("unavailable")
            return list(entry["tools"]) if not name else "Образец А1"

        self.enterContext(patch.object(protocol, "exchange", side_effect=provider))

    def headers(self, uid="21"):
        return {"authorization": "Bearer " + self.tokens[uid]}

    def form(self):
        r = self.http.get(PATH, headers=self.headers())
        self.assertEqual(r.status_code, 200, r.text[:100])
        return {"key": self.key, "csrf": re.search('name="csrf" value="([^"]+)"', r.text)[1]}

    def send(self, action, revision, expected=303, **fields):
        form = dict(self.form(), action=action, revision=str(revision))
        form.update(fields)
        r = self.http.post(PATH, headers=self.headers(), data=form, follow_redirects=False)
        self.assertEqual(r.status_code, expected, r.text[:150])

    def rpc(self, uid, name, args):
        headers = dict(self.headers(uid), accept="application/json, text/event-stream")
        def post(method, params, rid):
            data = dict(jsonrpc="2.0", method=method, params=params)
            if rid:
                data["id"] = rid
            r = self.http.post("/mcp", headers=headers, json=data)
            self.assertIn(r.status_code, (200, 202))
            if r.headers.get("mcp-session-id"):
                headers["mcp-session-id"] = r.headers["mcp-session-id"]
            if not rid:
                return
            body = r.json() if "application/json" in r.headers["content-type"] else json.loads(
                next(l[6:] for l in r.text.splitlines() if l.startswith("data: ")))
            self.assertIn("result", body, str(body)[:150])
            return body["result"]
        post("initialize", dict(protocolVersion="2025-06-18", capabilities={},
             clientInfo={"name":"local-test","version":"1"}), 1)
        post("notifications/initialized", {}, None)
        tools = post("tools/list", {}, 2)["tools"]
        self.assertTrue(access.EXTERNAL_TOOLS <= {t["name"] for t in tools})
        data = post("tools/call", {"name": name, "arguments": args}, 3)
        text = data["content"][0]["text"]
        self.assertTrue(text.startswith("{"), text[:160])
        return json.loads(text)

    def start(self):
        self.send("add", 0)
        self.send("check", 1)
        self.fields = dict(employees="42", departments="7", day="10", minute="10",
                           budget="25", tools="lookup")
        self.send("enable", 2, **self.fields)

    def test_owner_access_and_protocol(self):
        self.assertEqual(self.http.get(PATH,headers=self.headers("42")).status_code,403)
        self.send("add", 0, expected=403, csrf="invalid")
        self.start()
        self.send("enable", 2, expected=409, **self.fields)
        self.send("enable", 3, expected=400, **dict(self.fields,tools="edit"))
        self.send("enable", 3, expected=400, **dict(self.fields,employees="",departments=""))
        self.send("enable", 3, expected=400, **dict(self.fields,budget="0"))
        self.assertFalse(self.rpc("44","gateway_external_list",{})["result"])
        visible = self.rpc("43","gateway_external_list",{})["result"]
        self.assertEqual(list(visible[0]["tools"]),["lookup"])
        args = dict(server=self.key,tool="lookup",fields={"code":"A1"})
        def read(user="42", **changes):
            return self.rpc(user, "gateway_external_read", dict(args,**changes))
        self.assertEqual(read("44")["error"],"denied")
        self.assertEqual(read(tool="manual",fields={"model":"A1"})["error"],"denied")
        self.assertEqual(read(fields={"extra":"value"})["error"],"bad_input")
        self.assertEqual(read()["result"]["untrusted_text"],"Образец А1")
        self.assertEqual(read("43")["error"],"limit")
        self.send("disable", 3)
        self.assertEqual(read()["error"],"denied")
        self.assertEqual(self.calls,[None,"lookup"])
        page = self.http.get(PATH,headers=self.headers()).text
        self.assertIn("Лимит исчерпан",page)
        self.assertNotIn("Образец А1",page)
        self.assertNotIn('"extra"',page)

    def test_fail_closed_and_no_resurrection(self):
        self.start()
        old = service._start_check(self.actors["21"],self.key,3)
        self.send("disable",3)
        with self.assertRaisesRegex(protocol.Failure,"conflict"):
            service._finish_check(self.actors["21"], self.key,3,old[0],old[1],["lookup"],"")
        self.assertFalse(service.catalogue(self.actors["42"]))
        self.send("enable",4,**self.fields)
        self.failure = True
        self.send("check",5,expected=400)
        self.assertFalse(service.catalogue(self.actors["42"]))

    def test_department_and_time_limits(self):
        self.start()
        self.send("enable", 3, **dict(self.fields, minute="2", day="2", budget="1000"))
        args = dict(server=self.key,tool="lookup",fields={"code":"A1"})
        # The probe and the first read exhaust the per-minute quota.
        self.assertTrue(self.rpc("43","gateway_external_read",args)["ok"])
        self.assertEqual(self.rpc("42","gateway_external_read",args)["error"],"limit")
        self.send("enable", 4, **dict(self.fields, minute="10", day="2", budget="1000"))
        self.assertTrue(self.rpc("42","gateway_external_read",args)["ok"])
        self.assertEqual(self.rpc("43","gateway_external_read",args)["error"],"limit")
        self.send("enable", 5, **dict(self.fields, departments="", budget="1000"))
        self.assertFalse(self.rpc("43","gateway_external_list",{})["result"])
        self.assertEqual(self.rpc("43","gateway_external_read",args)["error"],"denied")
        self.assertEqual(self.calls,[None,"lookup","lookup"])

    def test_concurrent_budget(self):
        self.start()
        async def compete():
            return await asyncio.gather(*(service.read(self.actors[u],self.key,"lookup",{"code":"A1"})
                                         for u in ["42","43"]), return_exceptions=True)
        results = asyncio.run(compete())
        self.assertEqual(sum(isinstance(r,dict) for r in results),1)
        self.assertEqual(sum(str(r)=="limit" for r in results),1)
        with migrations.connect() as conn:
            row = conn.execute("select sum(reserved) as n from platforma_external_mcp_events where server_id=%s",
                               (self.key,)).fetchone()
            self.assertEqual(row["n"],25)
