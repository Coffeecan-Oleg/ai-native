"""Single-origin Streamable HTTP client for reviewed, read-only JSON tools."""
import asyncio
import hashlib
import ipaddress
import json
import os
import re
import socket
from urllib.parse import urlsplit

import httpx

NAME = re.compile(r"[A-Za-z][A-Za-z0-9._-]{0,62}")
VERSIONS = ("2025-11-25", "2025-06-18", "2025-03-26")
TYPES = {"string": str, "integer": int, "boolean": bool}
LIMIT = 256 * 1024


class Failure(Exception):
    """Only these local codes may reach the UI or audit trail."""


def checked(ok, code="invalid_config"):
    if not ok:
        raise Failure(code)


def registry():
    """Operator controls destinations and max privileges. No URLs or secrets in forms."""
    try:
        data = json.loads(os.getenv("GATEWAY_EXTERNAL_MCP_CATALOG", "{}"))
        checked(type(data) is dict and len(data) <= 32)
        for key, entry in data.items():
            checked(re.fullmatch(r"[a-z][a-z0-9-]{0,38}", key))
            checked(set(entry) == {"label", "url", "tools", "kopecks", "auth"})
            url = urlsplit(entry["url"])
            checked(url.scheme == "https" and url.netloc == url.hostname and
                    re.fullmatch(r"[a-z0-9.-]+\.[a-z]{2,63}", url.hostname) and
                    re.fullmatch(r"/[a-zA-Z0-9._/-]*", url.path) and ".." not in url.path and
                    entry["url"] == "https://" + url.hostname + url.path)
            checked(entry["auth"] in ("none", "bearer"))
            checked(type(entry["kopecks"]) is int and 0 <= entry["kopecks"] <= 10000000)
            checked(isinstance(entry["label"], str) and 1 <= len(entry["label"].strip()) <= 80)
            checked(type(entry["tools"]) is dict and 1 <= len(entry["tools"]) <= 32)
            for name, tool in entry["tools"].items():
                checked(NAME.fullmatch(name) and set(tool) == {"title", "fields"})
                checked(isinstance(tool["title"], str) and 1 <= len(tool["title"].strip()) <= 120)
                checked(type(tool["fields"]) is dict and len(tool["fields"]) <= 12)
                for field, kind in tool["fields"].items():
                    checked(NAME.fullmatch(field) and kind in TYPES)
        return data
    except (TypeError, ValueError, AttributeError, KeyError, RecursionError):
        raise Failure("invalid_config") from None


def digest(entry):
    policy = [os.getenv("GATEWAY_BITRIX_MEMBER_ID", ""), entry]
    return hashlib.sha256(json.dumps(policy, sort_keys=True).encode()).hexdigest()


def validate(tool, args):
    checked(type(args) is dict and args.keys() == tool["fields"].keys(), "bad_input")
    for field, value in args.items():
        checked(type(value) is TYPES[tool["fields"][field]], "bad_input")
        if type(value) is str:
            checked(value.strip() and len(value) <= 300 and value.isprintable(), "bad_input")
        if type(value) is int:
            checked(abs(value) <= 2147483647, "bad_input")


async def _destination(host):
    addresses = await asyncio.get_running_loop().getaddrinfo(host, 443, type=socket.SOCK_STREAM)
    ips = [ipaddress.ip_address(row[4][0]) for row in addresses]
    checked(ips and all(ip.is_global and not ip.is_multicast and not ip.is_reserved
                        and not getattr(ip, "ipv4_mapped", None) for ip in ips), "unavailable")
    return str(sorted(ips, key=lambda ip: ip.version)[0])


async def _exchange(key, entry, name, args):
    host = urlsplit(entry["url"]).hostname
    # Bind the actual connection to the verified address. TLS verifies the original DNS name.
    address = await _destination(host)
    url = httpx.URL(entry["url"]).copy_with(host=address)
    headers = {"Host": host, "Accept": "application/json, text/event-stream", "Accept-Encoding": "identity"}
    token = ""
    if entry["auth"] == "bearer":
        token = os.getenv("GATEWAY_EXTERNAL_MCP_KEY_" + key.upper().replace("-", "_"), "")
        checked(re.fullmatch(r"[\x21-\x7e]{8,4096}", token), "missing_key")
        headers["Authorization"] = "Bearer " + token
    async with httpx.AsyncClient(trust_env=False, follow_redirects=False, timeout=5) as client:
        async def rpc(method, params, number=None):
            body = {"jsonrpc": "2.0", "method": method, "params": params}
            if number is not None:
                body["id"] = number
            async with client.stream("POST", url, headers=headers, json=body,
                                     extensions={"sni_hostname": host}) as response:
                if number is None:
                    checked(response.status_code == 202, "protocol")
                    return
                checked(response.status_code == 200 and
                        response.headers.get("content-type", "").split(";")[0].strip().lower() == "application/json"
                        and response.headers.get("content-encoding", "identity") == "identity", "protocol")
                if method == "initialize" and "mcp-session-id" in response.headers:
                    session = response.headers["mcp-session-id"]
                    checked(re.fullmatch(r"[\x21-\x7e]{1,256}", session), "protocol")
                    headers["MCP-Session-Id"] = session
                buf = bytearray()
                async for part in response.aiter_bytes():
                    checked(len(buf) + len(part) <= LIMIT, "oversize")
                    buf.extend(part)
                reply = json.loads(buf)
                checked(reply.get("jsonrpc") == "2.0" and type(reply.get("id")) is int
                        and reply["id"] == number and "error" not in reply
                        and type(reply.get("result")) is dict, "protocol")
                return reply["result"]

        init = await rpc("initialize", {"protocolVersion": VERSIONS[0], "capabilities": {},
                         "clientInfo": {"name": "platforma", "version": "1"}}, 1)
        checked(init.get("protocolVersion") in VERSIONS and "tools" in init["capabilities"], "protocol")
        headers["MCP-Protocol-Version"] = init["protocolVersion"]
        await rpc("notifications/initialized", {})
        listing = await rpc("tools/list", {}, 2)
        checked(not listing.get("nextCursor") and type(listing["tools"]) is list, "protocol")
        available, seen = [], set()
        for row in listing["tools"]:
            remote = row["name"]
            checked(remote not in seen, "protocol")
            seen.add(remote)
            if remote not in entry["tools"]:
                continue
            hints = row.get("annotations") or {}
            schema = row["inputSchema"]
            props = schema.get("properties", {})
            fields = entry["tools"][remote]["fields"]
            if (hints.get("readOnlyHint") is True and hints.get("destructiveHint", False) is False
                    and schema.get("type") == "object" and set(schema.get("required", [])) <= fields.keys()
                    and all(props.get(k, {}).get("type") == v for k, v in fields.items())):
                available.append(remote)
        if name is None:
            checked(available, "no_tools")
            return sorted(available)
        checked(name in available, "tool_changed")
        result = await rpc("tools/call", {"name": name, "arguments": args}, 3)
        checked(result.get("isError", False) is False, "provider_error")
        content = result["content"]
        checked(type(content) is list and content and all(v.get("type") == "text"
                and isinstance(v.get("text"), str) for v in content), "protocol")
        text = "\n".join(v["text"] for v in content)
        checked(text.strip() and len(text) <= 16000, "oversize")
        checked(not any(secret and secret in text for secret in
                        (token, headers.get("MCP-Session-Id"))), "protocol")
        return text


async def exchange(key, entry, name=None, args=None):
    if name is not None:
        checked(name in entry["tools"], "denied")
        validate(entry["tools"][name], args)
    try:
        async with asyncio.timeout(12):
            return await _exchange(key, entry, name, args)
    except Failure:
        raise
    except Exception:
        raise Failure("unavailable") from None
