"""Isolated protocol tests. The only transport is httpx.MockTransport."""
import json
import os
import unittest
from unittest.mock import patch

import httpx
from gateway_mcp.services import external_protocol as wire, external_mcp as store, corporate_access as access

HOST = "https://directory.example.org/mcp"
CATALOG = {"sample": {"label": "Образец", "url": HOST, "auth": "bearer", "kopecks": 25,
           "tools": {"lookup": {"title": "Справка", "fields": {"number": "string"}}}}}
TOOL = {"name": "lookup", "annotations": {"readOnlyHint": True},
        "inputSchema": {"type": "object", "properties": {"number": {"type": "string"}}}}


class ProtocolTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.enterContext(patch.dict(os.environ, {"GATEWAY_EXTERNAL_MCP_CATALOG": json.dumps(CATALOG),
            "GATEWAY_EXTERNAL_MCP_KEY_SAMPLE": "synthetic-only"}, clear=False))
        self.entry = wire.registry()["sample"]
        self.called = []
        self.remote = [TOOL, dict(TOOL, name="other")]
        self.result = {"content": [{"type": "text", "text": "OK"}]}
        self.redirect = False

        def handler(req):
            self.assertEqual(req.url.host, "192.0.2.1")
            self.assertEqual(req.headers["host"], "directory.example.org")
            self.assertEqual(req.extensions["sni_hostname"], "directory.example.org")
            self.assertEqual(req.headers["authorization"], "Bearer synthetic-only")
            data = json.loads(req.content)
            method = data["method"]
            self.called.append(method)
            if self.redirect:
                return httpx.Response(307, headers={"location": "https://second.example.org/mcp"})
            if method == "initialize":
                result = {"protocolVersion": "2025-06-18", "capabilities": {"tools": {}}}
            else:
                self.assertEqual(req.headers["MCP-Protocol-Version"], "2025-06-18")
                self.assertEqual(req.headers["MCP-Session-Id"], "opaque-session")
                if method == "notifications/initialized":
                    return httpx.Response(202)
                result = {"tools": self.remote} if method == "tools/list" else self.result
            return httpx.Response(200, json={"jsonrpc": "2.0", "id": data["id"], "result": result},
                                  headers={"MCP-Session-Id": "opaque-session"})

        real = httpx.AsyncClient
        self.enterContext(patch.object(wire.httpx, "AsyncClient",
            side_effect=lambda **kw: real(transport=httpx.MockTransport(handler), **kw)))
        self.lookup = self.enterContext(patch.object(wire, "_destination", return_value="192.0.2.1"))

    async def call(self):
        return await wire.exchange("sample", self.entry, "lookup", {"number": "A1"})

    async def test_protocol(self):
        self.assertEqual(await wire.exchange("sample", self.entry), ["lookup"])
        self.assertNotIn("tools/call", self.called)
        self.assertEqual(await self.call(), "OK")
        self.assertEqual(self.called.count("tools/call"), 1)

    async def test_drift_disables_calls(self):
        for change in ({"annotations": {}}, {"annotations": {"readOnlyHint": True, "destructiveHint": True}},
                       {"inputSchema": {"type": "object", "properties": {}}}):
            self.remote = [{**TOOL, **change}]
            with self.assertRaisesRegex(wire.Failure, "tool_changed"):
                await self.call()
        self.assertNotIn("tools/call", self.called)

    async def test_no_redirect_or_retry(self):
        self.redirect = True
        with self.assertRaises(wire.Failure):
            await self.call()
        self.assertEqual(self.called, ["initialize"])

    async def test_untrusted_output(self):
        for update in ({"isError": True}, {"content": [{"type": "text", "text": "opaque-session"}]},
                       {"content": [{"type": "text", "text": "synthetic-only"}]},
                       {"content": [{"type": "text", "text": "x"*17000}]}):
            self.result = {**self.result, **update}
            with self.assertRaises(wire.Failure):
                await self.call()

    async def test_no_unapproved_arguments(self):
        for args in ({"number": ""}, {"number": True}, {"number": "1", "extra": 1}, {}):
            with self.assertRaises(wire.Failure):
                await wire.exchange("sample", self.entry, "lookup", args)
        self.lookup.assert_not_called()

    async def test_unapproved_hosts(self):
        for url in ("http://example.org/", HOST+"?key=x", HOST+"#fragment", "https://a@b.example.org/mcp",
                    "https://127.0.0.1/mcp", "https://a.example.org:8080/mcp"):
            os.environ["GATEWAY_EXTERNAL_MCP_CATALOG"] = json.dumps({"sample": {**self.entry, "url": url}})
            with self.assertRaises(wire.Failure):
                wire.registry()

    async def test_portal_and_argument_bounds(self):
        with patch.dict(os.environ, {"GATEWAY_BITRIX_MEMBER_ID": "a"*32}):
            row = dict(employees=["1"], departments=[], enabled=True, digest=wire.digest(self.entry))
            os.environ["GATEWAY_BITRIX_MEMBER_ID"] = "b"*32
            self.assertFalse(store._allowed(row,self.entry,dict(user_id="1")))
        with self.assertRaises(wire.Failure):
            wire.validate({"fields":{"code":"string"}},{"code":"X" + " " * 300})

    async def test_access(self):
        row = dict(employees=["1"], departments=["3"], enabled=True, digest=wire.digest(self.entry))
        self.assertTrue(store._allowed(row,self.entry,dict(user_id="1")))
        self.assertTrue(store._allowed(row,self.entry,dict(user_id="2", departments=["3"])))
        self.assertFalse(store._allowed(row,self.entry,dict(user_id="2")))
        self.assertFalse(store._allowed(row,dict(self.entry,kopecks=100),dict(user_id="1")))
        self.assertFalse(store._allowed(dict(row,enabled=False),self.entry,dict(user_id="1")))


class Boundaries(unittest.IsolatedAsyncioTestCase):
    async def test_dns_fails_closed(self):
        for ip in ("127.0.0.1", "::1", "10.1.1.1", "169.254.169.254", "192.168.1.1"):
            with patch.object(wire.asyncio.get_running_loop(), "getaddrinfo", return_value=[
                    (0,0,0,"",("8.8.8.8",443)), (0,0,0,"",(ip,443))]):
                with self.assertRaises(wire.Failure):
                    await wire._destination("dummy.example.org")

    async def test_default_off_and_scopes(self):
        with patch.dict(os.environ, {"GATEWAY_LOGIN_PROVIDER":"bitrix24", "GATEWAY_EXTERNAL_MCP_ENABLED":"false"}):
            self.assertFalse(access.EXTERNAL_TOOLS & access.allowed_tools(access.BASE_SCOPES))
            os.environ["GATEWAY_EXTERNAL_MCP_ENABLED"]="true"
            os.environ["GATEWAY_BITRIX_MEMBER_ID"]=""
            self.assertFalse(access.external_enabled())
            os.environ["GATEWAY_BITRIX_MEMBER_ID"]="a"*32
            self.assertFalse(access.EXTERNAL_TOOLS & access.allowed_tools({"tools:read"}))
            self.assertTrue(access.EXTERNAL_TOOLS <= access.allowed_tools(access.BASE_SCOPES))
            self.assertFalse(access.EXTERNAL_TOOLS & access.GUIDE_TOOLS)
