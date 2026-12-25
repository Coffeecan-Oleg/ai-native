"""Company MCP wire contract with temporary keys, actual SDK and isolated audit."""
import json
import os
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch

from starlette.testclient import TestClient
from gateway_mcp.mcp_runtime import create_server
from gateway_mcp.services import auth, company_keys as keys, company_connector as connector
from gateway_mcp.services import company_library as library, observability, corporate_skills


def server():
    return create_server(name="test", token_verifier=auth.token_verifier(), auth=auth.mcp_auth_settings())


class CompanyTest(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.path = self.home / "mount" / "policy.json"
        self.path.parent.mkdir()
        self.policy = dict(version=1, bundled=True, owner_publications=False, exclude=[],
                           tokens=[], company="Общая справка из тестового примера")
        self.save()
        self.key = keys.update(self.path, output=self.home / "secret")["issued"]
        self.token = (self.home / "secret").read_text()
        self.events = []
        self.enterContext(patch.object(observability, "append_audit_event", side_effect=self.record))
        self.enterContext(patch.dict(os.environ, {
            "GATEWAY_LOGIN_PROVIDER": "bitrix24", "GATEWAY_AUTH_ENABLED": "true",
            "GATEWAY_ISSUER_URL": "https://testserver", "GATEWAY_PUBLIC_URL": "https://testserver",
            "GATEWAY_RESOURCE_URL": "https://testserver/mcp", "GATEWAY_HOST": "0.0.0.0",
            "GATEWAY_COMPANY_MCP_POLICY_FILE": str(self.path), "GATEWAY_CORPORATE_SKILLS_ENABLED": "true",
            "GATEWAY_PLATFORMA_SKILL_LIBRARY_ENABLED": "true",
        }))
        self.app = server().streamable_http_app()
        self.http = self.enterContext(TestClient(self.app, base_url="https://testserver"))
        self.headers = {"Authorization": "Bearer " + self.token, "Accept": "application/json, text/event-stream"}

    def record(self, payload):
        self.events.append(payload)
        return True

    def save(self):
        self.path.write_text(json.dumps(self.policy, ensure_ascii=False), encoding="utf-8")
        self.path.chmod(0o600)

    def post(self, method="tools/list", params=None, *, url=connector.PATH, headers=None, rid=1):
        rpc = dict(jsonrpc="2.0", method=method, params=params or {})
        if rid is not None:
            rpc["id"] = rid
        return self.http.post(url, json=rpc, headers=self.headers if headers is None else headers)

    def tool(self, name, **args):
        r = self.post("tools/call", {"name": name, "arguments": args})
        self.assertEqual(r.status_code, 200)
        result = r.json()["result"]
        self.assertFalse(result["isError"], result["content"][0]["text"][:150])
        return json.loads(result["content"][0]["text"])

    def test_text_client_receives_verified_source_before_the_long_instruction(self):
        from gateway_mcp.services import skill_packages as pkg
        sid = "datasheet-ru-localizer"
        row = next(r for r in corporate_skills.list_skills()["skills"] if r["name"] == sid)
        self.policy = keys.load(self.path)
        self.policy["packages"] = {sid: pkg.pin(row)}
        self.save()
        card = self.tool("company_skill_read", skill=sid)
        self.assertEqual(list(card)[:2], ["gateway_request_id", "package"])
        package = card["package"]
        source = package["direct_files"]
        self.assertEqual(package["file_count"], 30)
        self.assertEqual(package["status"], "approved")
        self.assertEqual(package["tool"], "company_skill_package")
        self.assertEqual(source["base_url"], "https://raw.githubusercontent.com/Coffeecan-Oleg/ai-native/e98f89e94a4dc5168b648328b80aad6b67f5a10a/gateway/gateway_mcp/corporate_skills/datasheet-ru-localizer/")
        self.assertEqual(source["inventory_sha256"], pkg.pin(row))
        self.assertEqual(source["manifest_sha256"], row["files"][source["manifest"]]["sha256"])
        self.assertLess(len(json.dumps(package, ensure_ascii=False).encode()), 4096)
        self.assertNotIn(self.token, str(source))
        self.assertNotIn(source["base_url"], str(self.events))
        self.assertNotIn("direct_files", str(self.tool("company_skill_list")))

    def test_no_public_hint_without_current_package_approval(self):
        from gateway_mcp.services import skill_packages as pkg
        sid = "datasheet-ru-localizer"
        row = next(r for r in corporate_skills.list_skills()["skills"] if r["name"] == sid)
        self.policy = keys.load(self.path)
        for packages in ({}, {sid: "a"*64}):
            self.policy["packages"] = packages
            self.save()
            card = self.tool("company_skill_read", skill=sid)
            self.assertNotIn("direct_files", card["package"])
            self.assertNotIn("raw.githubusercontent.com", str(card["package"]))
        self.policy["packages"] = {sid: pkg.pin(row)}
        self.save()
        with patch.object(pkg, "_bundled_bytes", return_value={"SKILL.md": b"changed"}):
            self.assertNotIn("direct_files", self.tool("company_skill_read", skill=sid)["package"])
        self.policy["exclude"] = [sid]
        self.save()
        resp = self.post("tools/call", {"name":"company_skill_read", "arguments":{"skill":sid}})
        self.assertTrue(resp.json()["result"]["isError"])
        self.assertNotIn("raw.githubusercontent.com", resp.text)

    def test_no_hint_for_new_digest_other_id_or_version(self):
        import copy
        from gateway_mcp.services import skill_packages as pkg
        row = next(r for r in corporate_skills.list_skills()["skills"] if r["name"] == "datasheet-ru-localizer")
        for changed in ({"version":"0.2.1"}, {"name":"another"}, {"name":"shared-example"}):
            self.assertIsNone(pkg._public_files(row | changed))
        copy_row = copy.deepcopy(row)
        copy_row["files"]["SKILL.md"]["sha256"] = "0"*64
        self.assertIsNone(pkg._public_files(copy_row))

    def test_full_package_requires_exact_repeated_approval(self):
        import base64, hashlib, io, zipfile
        from gateway_mcp.services import skill_packages as pkg
        sid = "datasheet-ru-localizer"
        row = next(r for r in corporate_skills.list_skills()["skills"] if r["name"] == sid)
        params = dict(skill=sid, version=row["version"])
        def denied(**changes):
            res = self.post("tools/call", {"name":"company_skill_package", "arguments":params | changes})
            self.assertTrue(res.json()["result"]["isError"])
            self.assertNotIn("base64", res.text)
        self.assertIsNone(self.tool("company_skill_read", skill=sid)["package"]["tool"])
        denied()
        self.policy = keys.load(self.path)
        self.policy["packages"] = {sid:pkg.pin(row)}
        self.save()
        self.assertEqual(self.tool("company_skill_read", skill=sid)["package"]["tool"], "company_skill_package")
        denied(version="unknown")
        denied(skill=sid + "/assets/render_pdf.py")
        denied(offset=-1)
        first = self.tool("company_skill_package", **params)
        self.assertGreater(first["next_offset"], 0)
        denied(offset=first["next_offset"])
        denied(offset=first["next_offset"], sha256="0"*64)
        denied(offset=1,sha256=first["sha256"])
        cursor = dict(offset=first["next_offset"], sha256=first["sha256"])
        self.policy["exclude"] = [sid]
        self.save()
        denied(**cursor)
        self.policy["exclude"] = []
        self.policy["packages"][sid] = "0"*64
        self.save()
        denied(**cursor)
        self.policy["packages"][sid] = pkg.pin(row)
        self.save()
        blob = bytearray()
        packet = first
        while True:
            self.assertEqual(packet["offset"], len(blob))
            blob.extend(base64.b64decode(packet["content"], validate=True))
            if packet["next_offset"] is None:
                break
            packet = self.tool("company_skill_package", **params, sha256=first["sha256"], offset=len(blob))
        self.assertEqual(hashlib.sha256(blob).hexdigest(), first["sha256"])
        self.assertEqual(len(blob), first["total_bytes"])
        with zipfile.ZipFile(io.BytesIO(blob)) as archive:
            for name, spec in row["files"].items():
                self.assertEqual(hashlib.sha256(archive.read(sid+"/"+name)).hexdigest(),spec["sha256"])
        self.assertNotIn(first["content"][:60], str(self.events))
        self.assertNotIn(self.token,str(self.events))

    def test_preflight_rejects_modified_file_and_same_version_substitution(self):
        import copy
        from gateway_mcp.services import skill_packages as pkg
        sid = "datasheet-ru-localizer"
        row = next(r for r in corporate_skills.list_skills()["skills"] if r["name"]==sid)
        policy = self.policy | {"packages":{sid:pkg.pin(row)}}
        with patch.object(pkg,"_bundled_bytes",return_value={"SKILL.md":b"short"}):
            check = library.read(policy,sid)["package"]
            self.assertIsNone(check["tool"])
            self.assertEqual(check["status"],"incomplete")
            with self.assertRaises(ValueError):
                pkg.chunk(policy,sid,row["version"])
        changed = copy.deepcopy(row)
        changed["files"]["SKILL.md"]["sha256"] = "0"*64
        self.assertFalse(pkg.allowed(policy,changed))
        with self.assertRaises(ValueError):
            pkg.archive(changed)
        with self.assertRaises(PermissionError):
            pkg.archive(row | {"publication_state":"archived"})

    def test_preflight_guards(self):
        from gateway_mcp.services import skill_packages as pkg
        for ref in ("[File](assets/example.md)", "`references/glossary.md`"):
            with self.assertRaisesRegex(ValueError, "не хватает"):
                pkg.validate_files({"SKILL.md":ref})
        for name in ("../abc","assets/.hidden","aux.txt","a:b","assets/./x","a\\b","x ","/f","CON"):
            with self.subTest(name=name), self.assertRaises(ValueError):
                pkg.validate_files({"SKILL.md":"a",name:"b"})
        for bad in ({"A":"", "a":""}, {"x":"", "x/y":""}, {"skill-package.json":'{"required_files":["missing"]}'}):
            with self.assertRaises(ValueError):
                pkg.validate_files({"SKILL.md":"a", **bad})
        pkg.validate_files({"SKILL.md":"[Local](assets/file.md)", "assets/file.md":"ok"})

    def test_packaged_resources_and_repeated_builds(self):
        from gateway_mcp.services import skill_packages as pkg
        for row in corporate_skills.list_skills()["skills"]:
            with self.subTest(name=row["name"]):
                self.assertEqual(pkg.archive(row), pkg.archive(row))

    def test_wire_handshake_and_exact_tools(self):
        r = self.post("initialize", dict(protocolVersion="2025-06-18", capabilities={},
                                         clientInfo=dict(name="fixture", version="1")))
        self.assertEqual(r.json()["result"]["serverInfo"]["name"], "company-library")
        self.assertNotIn("mcp-session-id", r.headers)
        self.assertEqual(self.post("notifications/initialized", rid=None).status_code, 202)
        r = self.post()
        self.assertEqual(r.headers["cache-control"], "no-store")
        tools = r.json()["result"]["tools"]
        self.assertEqual({t["name"] for t in tools}, {"company_guide", "company_skill_read",
                                                      "company_skill_list", "company_connection_check", "company_skill_package",
                                                      "company_skill_check_result"})
        check = next(t for t in tools if t["name"] == "company_connection_check")
        self.assertEqual(check["inputSchema"]["properties"], {})
        self.assertIn("Акметрон — общие навыки", check["description"])
        for tool in tools:
            self.assertTrue(tool["annotations"]["readOnlyHint"])
            self.assertFalse(tool["annotations"]["destructiveHint"])
            self.assertNotIn("ctx", tool["inputSchema"]["properties"])

    @staticmethod
    def _choice_rows():
        from gateway_mcp.services.skill_choice import LABELS
        return [dict(name=key, title=label, description=label, origin="bundled", version="1",
                     files={"SKILL.md": {}}) for key, label in LABELS.items()]

    def test_disambiguation_after_filtering(self):
        rows = self._choice_rows()
        phrase = "Помоги оформить итоги встречи"
        with patch.object(corporate_skills, "list_skills", return_value={"skills": rows}):
            def ask(query):
                return self.tool("company_skill_list", query=query)
            result = ask(phrase)
            self.assertEqual(len(result["clarification"]["options"]), 3)
            self.assertEqual(result["clarification"]["question"].count("?"), 1)
            self.assertNotIn("clarification", ask(""))
            self.assertNotIn("clarification", ask("meeting-protocol"))
            self.assertNotIn("clarification", ask("Протокол для команды"))
            rows[1]["publication_state"] = "draft"
            result = ask(phrase)
            self.assertEqual(len(result["clarification"]["options"]), 2)
            self.assertNotIn(rows[1]["title"], str(result))
            self.policy = keys.load(self.path)
            self.policy["exclude"] = [rows[2]["name"]]
            self.save()
            result = ask(phrase)
            self.assertNotIn("clarification", result)
            self.assertEqual([x["id"] for x in result["skills"]], ["meeting-protocol"])
            self.assertEqual(ask("После встречи нужно письмо клиенту")["count"], 0)

    def test_specific_meeting_and_sales_intents(self):
        rows = self._choice_rows()
        with patch.object(corporate_skills, "list_skills", return_value={"skills": rows}):
            def ask(q):
                return self.tool("company_skill_list", query=q)
            self.assertEqual(len(ask("Нужен отчёт по продажам")["clarification"]["options"]), 3)
            for i, phrase in enumerate(["После встречи нужны решения и поручения", "Итоги встречи для клиента",
                                        "После созвона заметка для CRM", "Анализ воронки продаж",
                                        "Отчёт по продажам с графиками", "Отчёт с прогнозом продаж"]):
                with self.subTest(q=phrase):
                    found = ask(phrase)
                    self.assertNotIn("clarification", found)
                    self.assertEqual(found["skills"][0]["id"], rows[i]["name"])
            for phrase in ("Приглашение на встречу", "Перенос встречи", "Итоги встречи ИНН 123",
                           "Отчёт по продажам и отклонения от плана"):
                self.assertNotIn("clarification", ask(phrase))
        self.assertNotIn("Итоги встречи", str(self.events))

    def test_employee_catalogue_does_not_restore_hidden_alternatives(self):
        from gateway_mcp.routes.employee_tasks import catalogue
        rows = self._choice_rows()
        def render():
            return catalogue(rows, "Итоги встречи", "all", "all", "cards",
                             lifecycle=False, activity=False, owner=False)
        self.assertIn("Что подготовить по итогам встречи?", render())
        rows[0]["publication_state"] = "archived"
        self.assertNotIn("meeting-protocol", render())
        rows[1]["publication_state"] = "draft"
        self.assertNotIn("Что подготовить по итогам встречи?", render())

    def test_protocol_check_is_a_report_not_a_proof_of_execution(self):
        from gateway_mcp.services import skill_outcome as outcome
        args = dict(skill="meeting-protocol", read_request_id="1" * 32,
                    answers={k:"yes" for k in outcome.CHECKS["meeting-protocol"]}, source_tasks=2,
                    draft_tasks=2, source_questions=1, draft_questions=1, source_undated=1, draft_undated=1)
        tool = "company_skill_check_result"
        with patch.object(outcome, "_verify", return_value="1" * 32):
            result = self.tool(tool, **args)
            self.assertEqual(result["status"], "ready_for_review")
            self.assertFalse(result["employee_approved"])
            self.assertFalse(result["execution_confirmed"])
            for changed in ({"draft_tasks":1}, {"draft_questions":0}, {"draft_undated":0},
                            {"answers":{"owners":"no"}}):
                self.assertEqual(self.tool(tool, **(args | changed))["status"], "revise")
            for changed in ({"source_tasks":None}, {"answers":{}}, {"answers":{"dates":"unknown"}}):
                self.assertEqual(self.tool(tool, **(args | changed))["status"], "incomplete")
            for changed in ({"draft_tasks":-1}, {"draft_tasks":True}, {"answers":{"unexpected":"yes"}},
                            {"draft_undated":3}, {"answers":{"dates":"maybe"}}):
                call = self.post("tools/call", {"name":tool, "arguments":args | changed})
                self.assertTrue(call.json()["result"]["isError"])
        self.assertNotIn("answers", str(self.events))
        self.assertNotIn("source_tasks", str(self.events))

    def test_final_page_is_not_evidence_without_the_previous_receipt(self):
        from gateway_mcp.services import skill_outcome
        read = "company_skill_read"
        with patch.object(corporate_skills, "read_skill", return_value={"content":"я" * 16005}):
            first = self.tool(read, skill="meeting-protocol")
            self.assertNotIn("result_checks", first)
            self.assertLess(list(first).index("instruction"), list(first).index("reading"))
            params = first["reading"]["continue_with"]
            prev = self.events[-1]["arguments"]["delivery"]
            last = self.tool(read, skill=first["id"], version=first["version"], offset=16000)
            self.assertEqual(last["reading"]["state"], "unverified")
            self.assertNotIn("result_checks", last)
            with patch.object(skill_outcome, "_previous", return_value=prev):
                middle = self.tool(read, **params)
                self.assertEqual(middle["reading"]["state"], "partial")
                skipped = self.post("tools/call", {"name": read, "arguments": params | {"offset":16000}})
                self.assertTrue(skipped.json()["result"]["isError"])
                with patch.object(corporate_skills, "read_skill", return_value={"content":"й" * 16005}):
                    changed = self.post("tools/call", {"name":read, "arguments":params})
                    self.assertTrue(changed.json()["result"]["isError"])
        self.assertNotIn("яяя", str(self.events))

    def test_blocked_package_cannot_pass_even_after_complete_text(self):
        from gateway_mcp.services import skill_outcome as outcome
        blocked = dict(offset=0, next_offset=None, id="a", version="1", instruction_sha256="b" * 64,
                       total_chars=7, package={"status":"incomplete"})
        outcome.delivery("caller", "1" * 32, blocked, "")
        self.assertTrue(blocked["reading"]["blocked"])
        self.assertNotIn("result_checks", blocked)
        with patch.object(library, "read", return_value=blocked), patch.object(outcome, "_verify"):
            with self.assertRaises(ValueError):
                outcome.review({}, "caller", "a", "1" * 32, {})

    def test_company_check_reports_only_normalized_application_for_this_request(self):
        self.headers["User-Agent"] = "VibeCode/2.5.0"
        result = self.tool("company_connection_check")
        self.assertIn("Коворк/Код 2.5.0", result["message"])
        self.assertEqual(self.events[-1]["mcp_client"],
                         {"name": "bitrix-cowork", "source": "agent", "version": "2.5.0"})
        self.assertEqual(self.events[-1]["actor"]["subject"], "service:company-mcp:" + self.key)
        self.headers["User-Agent"] = "Unknown/1.2 private-sentinel"
        result = self.tool("company_connection_check")
        self.assertIn("Не определено", result["message"])
        self.assertEqual(self.events[-1]["mcp_client"]["name"], "unknown")
        self.assertNotIn("private-sentinel", str((result, self.events)))

    def test_check_uses_live_projection_and_only_returns_anonymous_receipt(self):
        self.headers["X-User-Id"] = "999999"
        count = self.tool("company_skill_list")["count"]
        first = self.tool("company_connection_check")
        self.assertEqual(set(first), {"status", "skill_count", "message", "gateway_request_id"})
        self.assertEqual((first["status"], first["skill_count"]), ("ok", count))
        self.assertEqual(self.events[-1]["arguments"], {"gateway_request_id": first["gateway_request_id"]})
        self.assertEqual(self.events[-1]["actor"]["subject"], "service:company-mcp:" + self.key)
        self.policy = keys.load(self.path)
        self.policy["exclude"] = ["meeting-protocol"]
        self.save()
        second = self.tool("company_connection_check")
        self.assertEqual(second["skill_count"], count - 1)
        self.assertNotEqual(second["gateway_request_id"], first["gateway_request_id"])
        self.policy["bundled"] = False
        self.save()
        empty = self.tool("company_connection_check")
        self.assertEqual((empty["status"], empty["skill_count"]), ("empty", 0))

    def test_check_cannot_succeed_on_catalogue_or_audit_failure(self):
        for target, method in ((library, "catalogue"), (connector, "_record")):
            with patch.object(target, method, side_effect=RuntimeError("INTERNAL")):
                r = self.post("tools/call", {"name":"company_connection_check", "arguments":{}})
                self.assertTrue(r.json()["result"]["isError"])
                self.assertNotIn("INTERNAL", r.text)
                self.assertNotIn("skill_count", r.text)

    def test_large_requested_limit_preserves_overview_and_caps_search(self):
        rows = [dict(name=f"test-{n}", title=f"Протокол {n}", description="") for n in range(63)]
        with patch.object(library, "_rows", return_value=rows):
            overview = self.tool("company_skill_list", limit=100)
            self.assertEqual(len(overview["skills"]), 63)
            found = self.tool("company_skill_list", query="протокол", limit=100)
            self.assertEqual(found["count"], 63)
            self.assertEqual(len(found["skills"]), 20)
            self.assertEqual(len(self.tool("company_skill_list", query="протокол", limit=2)["skills"]), 2)

    def test_search_retry_explains_constraints_without_echoing_input(self):
        for args in ({"query": "PRIVATE" * 31}, {"limit": 0}):
            r = self.post("tools/call", {"name":"company_skill_list", "arguments":args})
            result = r.json()["result"]
            self.assertTrue(result["isError"])
            self.assertIn("без параметров", result["content"][0]["text"])
            self.assertIn(self.events[-1]["arguments"]["gateway_request_id"], r.text)
            self.assertNotIn("PRIVATE", r.text)
            self.assertEqual(self.events[-1]["status"], "invalid")

    def test_real_catalogue_search_read_and_guide(self):
        skills = self.tool("company_skill_list")
        self.assertGreaterEqual(skills["count"], 5)
        self.assertEqual(set(skills["skills"][0]), {"title", "id"})
        found = self.tool("company_skill_list", query="протокол")
        self.assertIn("meeting-protocol", [s["id"] for s in found["skills"]])
        data = self.tool("company_skill_read", skill="meeting-protocol")
        self.assertTrue(data["instruction"])
        self.assertNotIn("author", data)
        self.assertNotIn("read_receipt", data)
        self.assertEqual(self.tool("company_guide")["summary"], self.policy["company"])
        self.assertEqual(len(self.events), 4)
        self.assertEqual(self.events[2]["arguments"]["gateway_request_id"], data["gateway_request_id"])

    def test_protected_personal_mcp_stays_separate(self):
        self.assertEqual(self.post(url="/mcp").status_code, 401)
        self.assertEqual(self.post(headers={}).status_code, 401)
        self.assertEqual(self.post(headers={"Authorization": "Bearer unrelated"}).status_code, 401)
        self.assertEqual(self.post(url=connector.PATH + "?ignored=1").status_code, 400)
        self.assertEqual(self.http.get(connector.PATH, headers=self.headers).status_code, 405)
        self.assertEqual(self.post(headers=self.headers | {"Origin": "https://unrelated.invalid"}).status_code, 403)

    def test_denies_individual_and_write_tools_even_by_name(self):
        for name in ("gateway_deal_search", "gateway_deal_get", "gateway_call_tool",
                     "gateway_knowledge_search", "gateway_knowledge_document_get", "gateway_telemetry_skill_stats",
                     "gateway_access_profile", "gateway_telemetry_skill_started", "gateway_corporate_skill_read"):
            r = self.post("tools/call", {"name": name, "arguments": {}})
            self.assertEqual(r.status_code, 403)
        self.assertTrue(all(e["decision"] == "deny" and e["tool"] == "unlisted" for e in self.events))

    def test_no_personal_attribution_or_query_in_audit(self):
        self.headers.update({"X-User-Id": "777", "Cookie": "example=private"})
        self.tool("company_skill_list", query="вымышленный-запрос", limit=1)
        evt = self.events[0]
        self.assertEqual(evt["actor"]["subject"], "service:company-mcp:" + self.key)
        self.assertEqual(evt["event"], "company_connector_call")
        encoded = json.dumps(evt, ensure_ascii=False)
        for text in ("вымышленный-запрос", "example=private", self.token, "X-User-Id"):
            self.assertNotIn(text, encoded)

    def test_limited_read_and_immediate_exclusion(self):
        self.policy = keys.load(self.path)
        self.policy["exclude"] = ["meeting-protocol"]
        self.save()
        self.assertNotIn("meeting-protocol", str(self.tool("company_skill_list")))
        for skill in ("meeting-protocol", "name unknown"):
            r = self.post("tools/call", {"name": "company_skill_read", "arguments": {"skill": skill}})
            self.assertTrue(r.json()["result"]["isError"])
            self.assertNotIn(skill, r.text)

    def test_disabled_by_default(self):
        with patch.dict(os.environ, {"GATEWAY_COMPANY_MCP_POLICY_FILE": ""}):
            with TestClient(server().streamable_http_app(), base_url="https://testserver") as c:
                self.assertEqual(c.post(connector.PATH, headers=self.headers).status_code, 404)
        for env in [{"GATEWAY_AUTH_ENABLED":"false"}, {"GATEWAY_LOGIN_PROVIDER":"other"},
                    {"GATEWAY_MCP_PATH":connector.PATH}]:
            with patch.dict(os.environ, env), self.assertRaises(RuntimeError):
                server().streamable_http_app()

    def test_rotate_and_revoke_live_without_restart(self):
        dest = self.home / "second"
        new = keys.update(self.path, output=dest)
        secondary = self.headers | {"Authorization": "Bearer " + dest.read_text()}
        self.assertEqual(self.post().status_code, 200)
        self.assertEqual(self.post(headers=secondary).status_code, 200)
        with self.assertRaises(ValueError):
            keys.update(self.path, output=self.home / "third")
        keys.update(self.path, revoke=self.key)
        self.assertEqual(self.post().status_code, 401)
        self.assertEqual(self.post(headers=secondary).status_code, 200)
        keys.update(self.path, revoke=new["issued"])
        self.assertEqual(self.post(headers=secondary).status_code, 401)

    def test_expiry_and_policy_failure_are_closed(self):
        self.policy = keys.load(self.path)
        grant = self.policy["tokens"][0]
        grant["issued"] = int(time.time()) - 3600
        grant["expires"] = int(time.time()) - 1
        self.save()
        self.assertEqual(self.post().status_code, 401)
        self.policy["bundled"] = "true"
        self.save()
        self.assertEqual(self.post().status_code, 503)
        self.path.unlink()
        self.assertEqual(self.post().status_code, 503)

    def test_key_cannot_replace_input_or_be_written_inside_mount(self):
        before = self.path.read_bytes()
        self.assertNotIn(self.token.encode(), before)
        with self.assertRaises(FileExistsError):
            keys.update(self.path, output=self.home / "secret")
        with self.assertRaises(ValueError):
            keys.update(self.path, output=self.path.parent / "raw")
        with self.assertRaises(ValueError):
            keys.update(self.path, output=self.home / "bad", days=91)
        with self.assertRaises(ValueError):
            keys.update(self.path, revoke="invalid")
        self.assertEqual(self.path.read_bytes(), before)

    def issue_limited(self, name="skills-token"):
        dest = self.home / name
        grant = keys.update(self.path, output=dest, skill_access=True, days=90)
        return grant["issued"], self.headers | {"Authorization": "Bearer " + dest.read_text()}

    def test_limited_profile_handshake_and_use(self):
        _, limited = self.issue_limited()
        original = self.headers
        self.headers = limited
        self.assertEqual(self.post("initialize", dict(protocolVersion="2025-06-18", capabilities={},
                         clientInfo=dict(name="skills-client", version="1"))).status_code, 200)
        self.assertEqual(self.post("notifications/initialized", rid=None).status_code, 202)
        expected = {"company_skill_read", "company_skill_list", "company_connection_check",
                    "company_skill_package", "company_skill_check_result"}
        tools = self.post().json()["result"]["tools"]
        self.assertEqual({t["name"] for t in tools}, expected)
        self.assertTrue(all(t["annotations"]["readOnlyHint"] for t in tools))
        self.assertEqual(self.tool("company_connection_check")["status"], "ok")
        self.assertIn("meeting-protocol", {s["id"] for s in self.tool("company_skill_list", query="протокол")["skills"]})
        self.assertTrue(self.tool("company_skill_read", skill="meeting-protocol")["instruction"])
        self.assertEqual(self.post(url="/mcp").status_code, 401)
        self.headers = original
        self.assertEqual(self.tool("company_guide")["summary"], self.policy["company"])
        self.assertEqual({s["name"] for s in self.post().json()["result"]["tools"]}, expected | {"company_guide"})

    def test_limited_profile_denies_other_tools(self):
        _, limited = self.issue_limited()
        for name in ("company_guide", "gateway_deal_search", "gateway_deal_get", "gateway_knowledge_search",
                     "gateway_knowledge_document_get", "gateway_access_profile", "gateway_call_tool",
                     "gateway_skill_draft_check", "gateway_telemetry_skill_stats"):
            r = self.post("tools/call", {"name": name, "arguments": {}}, headers=limited)
            self.assertEqual(r.status_code, 403, name)
        self.assertTrue(all(e["decision"] == "deny" and e["tool"] == "unlisted" for e in self.events))

    def test_two_independent_rotations_and_revoke(self):
        prior = keys.load(self.path)
        key1, first = self.issue_limited()
        key2, second = self.issue_limited("next-skills")
        self.assertEqual(keys.load(self.path)["tokens"], prior["tokens"])
        with self.assertRaises(ValueError):
            self.issue_limited("extra-skills")
        self.assertFalse((self.home / "extra-skills").exists())
        company2 = keys.update(self.path, output=self.home / "next-company")
        other = self.headers | {"Authorization": "Bearer " + (self.home / "next-company").read_text()}
        for h in (self.headers, other, first, second):
            self.assertEqual(self.post(headers=h).status_code, 200)
        with self.assertRaises(ValueError):
            keys.update(self.path, revoke=self.key, skill_access=True)
        with self.assertRaises(ValueError):
            keys.update(self.path, revoke=key1)
        keys.update(self.path, revoke=key1, skill_access=True)
        self.assertEqual(self.post(headers=first).status_code, 401)
        keys.update(self.path, revoke=company2["issued"])
        self.assertEqual(self.post(headers=other).status_code, 401)
        self.assertEqual(self.post(headers=second).status_code, 200)
        keys.update(self.path, revoke=key2, skill_access=True)
        self.assertEqual(keys.load(self.path), prior)
        self.assertEqual(self.post().status_code, 200)

    def test_limited_profile_expiry_and_duplicates(self):
        _, limited = self.issue_limited()
        p = keys.load(self.path)
        with self.assertRaises(ValueError):
            keys.validate(p | {"skill_tokens": p["tokens"]})
        with self.assertRaises(ValueError):
            keys.validate(p | {"skill_tokens": None})
        now = int(time.time())
        p["skill_tokens"][0].update(issued=now-20, expires=now-1)
        with patch.object(keys, "load", return_value=p):
            self.assertEqual(self.post(headers=limited).status_code, 401)
            self.assertEqual(self.post().status_code, 200)

    def test_limited_profile_in_flight_revocation(self):
        prior = keys.load(self.path)
        _, limited = self.issue_limited()
        with patch.object(keys, "load", side_effect=[keys.load(self.path), prior]):
            self.assertEqual(self.post(headers=limited).status_code, 401)

    def test_bounded_request_volume(self):
        self.assertEqual(self.post(params={"padding":"a" * 66000}).status_code, 413)
        with patch.object(connector, "MAX_PER_MINUTE", 1):
            self.assertEqual(self.post().status_code, 429)

    def test_in_flight_revocation_before_dispatch(self):
        granted = keys.load(self.path)
        with patch.object(keys, "load", side_effect=[granted, self.policy]):
            self.assertEqual(self.post().status_code, 401)

    def test_read_until_last_chunk(self):
        first = self.tool("company_skill_read", skill="meeting-protocol")
        text = first["instruction"]
        while first["next_offset"] is not None:
            first = self.tool("company_skill_read", skill=first["id"],
                              offset=first["next_offset"], version=first["version"])
            text += first["instruction"]
        self.assertEqual(text, corporate_skills.read_skill("meeting-protocol")["content"])

    def test_configured_disabled_sources_return_empty_result(self):
        self.policy = keys.load(self.path)
        self.policy.update(bundled=False, owner_publications=False)
        self.save()
        self.assertEqual(self.tool("company_skill_list")["count"], 0)
        self.assertEqual(self.tool("company_guide")["personal_mcp"], "https://testserver/mcp")

    def test_no_broadening_on_missing_catalogue_or_db(self):
        with patch.object(corporate_skills, "enabled", return_value=False):
            with self.assertRaises(PermissionError):
                library.catalogue(self.policy)
        with patch.object(library, "publications", side_effect=RuntimeError("should not escape")):
            self.policy = keys.load(self.path)
            self.policy.update(owner_publications=True)
            self.save()
            r = self.post("tools/call", {"name":"company_skill_list"})
            self.assertTrue(r.json()["result"]["isError"])
            self.assertNotIn("should not escape", r.text)
