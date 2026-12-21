"""The local adapter must stop on corruption and never send a source to the server."""
import asyncio
import base64
import hashlib
import io
import json
import os
from pathlib import Path
import stat
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch
import zipfile

from gateway_mcp.services import corporate_skills, skill_packages as packages, company_library as library

sys.path.insert(0,str(Path(__file__).resolve().parents[1] / "examples" / "skill-package"))
import client
import datasheet

SKILL = "datasheet-ru-localizer"


class StubSession:
    def __init__(self, policy, change=None):
        self.policy = policy
        self.change = change
        self.calls = []

    async def call_tool(self, name, args):
        self.calls.append((name, args))
        if name == "company_skill_read":
            result = library.read(self.policy, **args)
        else:
            assert name == "company_skill_package"
            result = packages.chunk(self.policy, **args)
            if self.change:
                self.change(result)
        result["gateway_request_id"] = "test"
        return SimpleNamespace(isError=False, content=[SimpleNamespace(text=json.dumps(result))])


class ClientTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.dict(os.environ, {"GATEWAY_CORPORATE_SKILLS_ENABLED": "true"}))
        self.row = next(r for r in corporate_skills.list_skills()["skills"] if r["name"] == SKILL)
        self.policy = dict(bundled=True, owner_publications=False, exclude=[], packages={SKILL:datasheet.REVIEWED})

    def test_receive_and_check_every_file(self):
        self.assertEqual(packages.pin(self.row),datasheet.REVIEWED)
        sdk = StubSession(self.policy)
        root, blob, receipt = asyncio.run(client.receive(sdk, SKILL, self.root, approval=datasheet.REVIEWED))
        self.assertEqual(len(sdk.calls), receipt["parts"]+1)
        self.assertEqual(receipt["files"], len(self.row["files"]))
        self.assertEqual(blob, packages.archive(self.row))
        for name, spec in self.row["files"].items():
            self.assertEqual(hashlib.sha256((root/name).read_bytes()).hexdigest(),spec["sha256"])
        self.assertNotIn("media/",str(sdk.calls))

    def test_broken_reply_creates_no_files(self):
        for mutation in ({"offset":2}, {"skill":"another-id"}, {"next_offset":None},
                         {"next_offset":0}, {"version":"changed"}, {"total_bytes":25},
                         {"sha256":"0"*64}, {"content":"!"}, {"content":base64.b64encode(b"bad").decode()}):
            sdk = StubSession(self.policy,lambda row:row.update(mutation))
            with self.subTest(field=next(iter(mutation))),self.assertRaises(ValueError):
                asyncio.run(client.receive(sdk,SKILL,self.root,approval=datasheet.REVIEWED))
            self.assertEqual(list(self.root.iterdir()),[])

    def test_unapproved_or_modified_never_written(self):
        with self.assertRaises(PermissionError):
            session = StubSession(self.policy | {"packages":{}})
            asyncio.run(client.receive(session,SKILL,self.root,approval=datasheet.REVIEWED))
        with self.assertRaises(ValueError):
            asyncio.run(client.receive(StubSession(self.policy),SKILL,self.root,approval="0"*64))
        self.assertEqual(list(self.root.iterdir()),[])

    def test_zip_type_and_name_before_pin(self):
        for name,kind in [("root/../file",stat.S_IFREG),("root/SKILL.md",stat.S_IFLNK),
                          ("root/a\\b",stat.S_IFREG), ("root/file:stream",stat.S_IFREG)]:
            data = io.BytesIO()
            with zipfile.ZipFile(data,"w") as archive:
                item = zipfile.ZipInfo(name)
                item.external_attr = (kind|0o600)<<16
                archive.writestr(item,b"data")
            with self.assertRaises(ValueError):
                client.checked_files(data.getvalue(),"root","1","0"*64)

    def test_missing_inputs_before_any_call(self):
        session = StubSession(self.policy)
        with self.assertRaisesRegex(ValueError,"документа.*фото.*Python.*Chromium"):
            asyncio.run(datasheet.build(session,content=self.root/"data.json",photo=self.root/"pic.jpg",
                                        output=self.root/"new.pdf",python=self.root/"python",browser=self.root/"browser"))
        self.assertFalse(session.calls)
