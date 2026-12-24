"""Exercise the standalone company projection on the disposable Gateway database."""
import json
import os
from unittest.mock import patch

from starlette.testclient import TestClient
from test_skill_lifecycle import LifecycleFixture
from test_skill_library import CONTENT

from gateway_mcp.services import company_library as library, company_keys, skill_lifecycle
from gateway_mcp.services.storage_core import _connect


class SharedPublicationTests(LifecycleFixture):
    def setUp(self):
        super().setUp()
        self.policy = {"version":1, "tokens":[], "company":"Справка", "exclude":[],
                       "bundled":False, "owner_publications":True}

    def visible(self):
        return [s["id"] for s in library.catalogue(self.policy)["skills"]]

    def test_candidate_with_missing_files_never_replaces_public_package(self):
        from gateway_mcp.services import skill_packages as packages
        sid = self.draft(title="Пакет для работы")["name"]
        self.action(sid, "submit", self.reader)
        self.action(sid, "publish")
        row = library.publications(sid, package=True)[0]
        self.policy["packages"] = {sid:packages.pin(row)}
        initial = packages.chunk(self.policy, sid, row["version"])
        from gateway_mcp.services import corporate_skills
        import hashlib
        personal = next(r for r in corporate_skills.list_skills(self.reader)["skills"] if r["name"]==sid)
        self.assertEqual(hashlib.sha256(packages.archive(personal,actor=self.reader)).hexdigest(),initial["sha256"])
        self.assertEqual(library.read(self.policy,sid)["package"]["status"],"approved")
        skill_lifecycle.update_draft(self.reader, skill_id=sid, expected_revision=self.row(sid)["revision"],
                                     title="Новый пакет", version="2.0", filename="SKILL.md",
                                     content=CONTENT+b"\n[Document](assets/not-in-package.md)", bundled=self.bundled)
        before = self.row(sid)["revision"]
        with self.assertRaisesRegex(ValueError, r"не хватает файлов: assets/not-in-package\.md"):
            self.action(sid, "submit", self.reader)
        self.assertEqual(self.row(sid)["stage"], "draft")
        self.assertEqual(self.row(sid)["revision"], before)
        self.assertEqual(initial, packages.chunk(self.policy, sid, row["version"]))

        # Recreate an item already queued by the previous release.
        with patch.object(packages, "validate_files", return_value=None):
            self.action(sid, "submit", self.reader)
        with self.assertRaisesRegex(ValueError, "не хватает"):
            self.action(sid, "publish")
        self.assertEqual(initial, packages.chunk(self.policy, sid, row["version"]))
        self.assertEqual(self.row(sid)["stage"], "review")
        self.action(sid, "archive")
        with self.assertRaises(PermissionError):
            packages.chunk(self.policy, sid, row["version"])
        with self.assertRaises(PermissionError):
            packages.archive(personal,actor=self.reader)

    def test_only_the_owner_publication_is_exposed(self):
        sid = self.draft(title="План работы")["name"]
        self.assertNotIn(sid, self.visible())
        self.action(sid, "submit", self.reader)
        self.assertNotIn(sid, self.visible())
        self.action(sid, "publish")
        self.assertIn(sid, self.visible())
        self.assertEqual(library.read(self.policy, sid)["instruction"], CONTENT.decode())
        skill_lifecycle.update_draft(self.reader, skill_id=sid, expected_revision=self.row(sid)["revision"],
                                     title="Новый план", version="2.0", filename="SKILL.md",
                                     content=CONTENT+b"New version.", bundled=self.bundled)
        self.assertEqual(library.read(self.policy, sid)["title"], "План работы")
        self.action(sid, "submit", self.reader)
        self.assertNotIn("New version.", library.read(self.policy, sid)["instruction"])
        self.assertEqual(library.catalogue(self.policy, "Новый")["count"], 0)
        self.action(sid, "publish")
        self.assertIn("New version.", library.read(self.policy, sid)["instruction"])
        self.action(sid, "archive")
        self.assertNotIn(sid, self.visible())
        with self.assertRaises(PermissionError):
            library.read(self.policy, sid)
        self.action(sid, "restore")
        self.assertIn(sid, self.visible())
        self.policy["exclude"] = [sid]
        self.assertNotIn(sid, self.visible())

    def test_legacy_and_adoption_are_not_an_editorial_review(self):
        old = self.upload()
        self.assertNotIn(old["name"], self.visible())
        skill_lifecycle.adopt_published(self.owner, skill_id=old["name"], expected_revision=old["revision"])
        self.assertNotIn(old["name"], self.visible())
        with self.assertRaises(PermissionError):
            library.read(self.policy, old["name"])

    def test_only_main_text_and_verified_chunks(self):
        blob = CONTENT + ("текст " * 2000).encode()
        sid = self.draft(content=blob)["name"]
        self.publish(sid)
        first = library.read(self.policy, sid)
        with self.assertRaises(ValueError):
            library.read(self.policy, sid, first["next_offset"], "old")
        last = library.read(self.policy, sid, first["next_offset"], first["version"])
        self.assertEqual(first["instruction"] + last["instruction"], blob.decode())
        self.assertIsNone(last["next_offset"])
        self.assertNotIn("author", first)
        with _connect() as conn:
            conn.execute("update platforma_skill_versions set files='{}'::jsonb where skill_id=%s", (sid,))
        with self.assertRaises(ValueError):
            library.read(self.policy, sid)

    def test_linked_instruction_delivery_checks_database_grant_and_expiry(self):
        from time import perf_counter
        from uuid import uuid4
        from gateway_mcp.services import company_connector, skill_outcome

        sid = self.draft(content=CONTENT + ("текст " * 2000).encode())["name"]
        self.publish(sid)
        key = uuid4().hex[:16]
        def record(card, previous=""):
            receipt = uuid4().hex
            data = skill_outcome.delivery(key, receipt, card, previous)
            company_connector._record(key, "company_skill_read", "ok", perf_counter(),
                                      receipt=receipt, details={"delivery":data})
            return receipt
        first = library.read(self.policy, sid)
        start = record(first)
        self.assertEqual(first["reading"]["state"], "partial")
        with self.assertRaises(ValueError):
            skill_outcome.review(self.policy, key, sid, start, {})
        last = library.read(self.policy, sid, first["next_offset"], first["version"])
        with self.assertRaises(ValueError):
            skill_outcome.delivery("other-key", uuid4().hex, last, start)
        finish = record(last, start)
        self.assertEqual(last["reading"]["state"], "complete")
        answers = {k:"yes" for k in last["result_checks"]["criteria"]}
        def review():
            return skill_outcome.review(self.policy, key, sid, finish, answers)
        self.assertEqual(review()["status"], "ready_for_review")
        self.policy["exclude"] = [sid]
        with self.assertRaises(PermissionError):
            review()
        self.policy["exclude"] = []
        with _connect() as conn:
            conn.execute("""UPDATE audit_events SET created_at=now()-interval '31 minutes'
                WHERE actor_subject=%s AND payload#>>'{arguments,gateway_request_id}'=%s""",
                         ("service:company-mcp:" + key, finish))
        with self.assertRaises(ValueError):
            review()

    def test_mcp_and_separate_audit_with_database(self):
        sid = self.draft()["name"]
        self.publish(sid)
        folder = self.tmp / "company"
        folder.mkdir()
        policy_file = folder / "policy.json"
        policy_file.write_text(json.dumps(self.policy))
        policy_file.chmod(0o600)
        receipt = company_keys.update(policy_file, output=self.tmp / "private")
        env = {"GATEWAY_LOGIN_PROVIDER":"bitrix24", "GATEWAY_COMPANY_MCP_POLICY_FILE":str(policy_file),
               "GATEWAY_PUBLIC_URL":"https://gateway.example.invalid"}
        with patch.dict(os.environ, env):
            app = self.mcp_test_server().streamable_http_app()
            with TestClient(app, base_url=env["GATEWAY_PUBLIC_URL"]) as client:
                headers = {"Authorization":"Bearer " + (self.tmp / "private").read_text(),
                           "Accept":"application/json, text/event-stream"}
                r = client.post("/company/mcp", headers=headers, json={
                    "jsonrpc":"2.0", "id":1, "method":"tools/call",
                    "params":{"name":"company_skill_read", "arguments":{"skill":sid}},
                })
                data = json.loads(r.json()["result"]["content"][0]["text"])
                self.assertEqual(data["instruction"], CONTENT.decode())
                r = client.post("/company/mcp", headers=headers, json={
                    "jsonrpc":"2.0", "id":2, "method":"tools/call",
                    "params":{"name":"company_connection_check", "arguments":{}},
                })
                check = json.loads(r.json()["result"]["content"][0]["text"])
                self.assertEqual(check["skill_count"], len(self.visible()))
                self.assertGreater(check["skill_count"], 0)
        with _connect() as conn:
            row = conn.execute("""select actor_subject,tool,status from audit_events
                where event='company_connector_call' and system='company-mcp'
                and payload->'arguments'->>'gateway_request_id'=%s""", (check["gateway_request_id"],)).fetchone()
            self.assertEqual(row["actor_subject"], "service:company-mcp:" + receipt["issued"])
            self.assertEqual((row["tool"], row["status"]), ("company_connection_check", "ok"))
            row = conn.execute("""select actor_subject,tool,payload from audit_events
                where event='company_connector_call' and system='company-mcp'
                and payload->'arguments'->>'gateway_request_id'=%s""", (data["gateway_request_id"],)).fetchone()
        self.assertEqual(row["actor_subject"], "service:company-mcp:" + receipt["issued"])
        self.assertEqual(row["tool"], "company_skill_read")
        self.assertNotIn("Fictional request", str(row["payload"]))
