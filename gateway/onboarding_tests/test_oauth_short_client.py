"""Exercise both client ID formats with real JWT, HTTP and disposable storage."""
import base64
import hashlib
import os
import secrets
import tempfile
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

import jwt
from mcp.server.fastmcp import FastMCP
from starlette.testclient import TestClient

from gateway_mcp.routes.auth import register_auth_routes
from gateway_mcp.services import auth, bitrix_identity, corporate_access, oauth_client_registry


class ShortClientTests(unittest.TestCase):
    def setUp(self):
        tmp = self.enterContext(tempfile.TemporaryDirectory())
        self.db = os.getenv("ONBOARDING_TEST_DATABASE_URL", "")
        self.enterContext(patch.dict(os.environ, {
            "HOME": tmp, "USERPROFILE": tmp, "GATEWAY_DATABASE_URL": "",
            "GATEWAY_JWT_SECRET": secrets.token_hex(32), "GATEWAY_RESOURCE_URL": "https://gateway.example/mcp",
            "GATEWAY_ISSUER_URL": "https://gateway.example", "GATEWAY_PUBLIC_URL": "https://gateway.example",
        }))
        self.enterContext(patch.object(bitrix_identity, "enabled", return_value=True))
        self.enterContext(patch.object(bitrix_identity, "authorize_url",
                                      side_effect=lambda state: "https://portal.example/authorize?state=" + state))
        self.actor = auth.GatewayActor(subject="bitrix24:synthetic:1", scopes=("skills:read",))
        self.enterContext(patch.object(corporate_access, "fresh_actor", return_value=self.actor))

    def http(self):
        server = FastMCP("isolated registration check")
        register_auth_routes(server)
        return self.enterContext(TestClient(server.streamable_http_app(), follow_redirects=False))

    def exercise(self):
        http = self.http()
        redirects = ["https://client.example/api/connectors/mcp-servers/oauth/callback", "http://localhost/cb"]
        response = http.post("/oauth/register", json={"client_name": "MCP Client", "redirect_uris": redirects})
        self.assertEqual((response.status_code, response.headers["content-type"]), (201, "application/json"))
        new = response.json()
        self.assertEqual(len(new["client_id"]), 50)
        self.assertNotIn("client_secret", new)
        self.assertEqual(new["token_endpoint_auth_method"], "none")
        meta = http.get("/.well-known/oauth-authorization-server").json()
        self.assertIn("none", meta["token_endpoint_auth_methods_supported"])
        now = int(time.time())
        legacy = auth.OAUTH_CLIENT_ID_PREFIX + jwt.encode({
            "typ": "gateway_oauth_client", "iat": now, "exp": now + 600,
            "metadata": {"client_name": "MCP Client", "redirect_uris": redirects},
        }, auth.jwt_secret(), algorithm="HS256")
        http = self.http()  # Reopen the application, keeping only its backing store.
        for client_id in [new["client_id"], legacy]:
            for uri in redirects:
                verifier = secrets.token_urlsafe(40)
                challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
                params = {"client_id": client_id, "response_type": "code", "redirect_uri": uri,
                          "scope": "skills:read", "code_challenge_method": "S256", "code_challenge": challenge}
                self.assertEqual(http.get("/oauth/authorize", params={**params, "redirect_uri": uri + "/other"}).status_code, 400)
                self.assertEqual(http.get("/oauth/authorize", params={**params, "code_challenge": ""}).status_code, 400)
                login = http.get("/oauth/authorize", params=params)
                self.assertEqual(login.status_code, 307, login.content)
                state = auth.pop_oauth_state(parse_qs(urlsplit(login.headers["location"]).query)["state"][0])
                # Supply only the local test identity at the upstream sign-in boundary.
                code = auth.create_mcp_authorization_code(self.actor, state)
                token = http.post("/oauth/token", data={"grant_type": "authorization_code", "client_id": client_id,
                                  "code": code, "redirect_uri": uri, "code_verifier": verifier})
                self.assertEqual(token.status_code, 200, token.json().get("error_description"))
                refresh = http.post("/oauth/token", data={"grant_type": "refresh_token", "client_id": client_id,
                                    "refresh_token": token.json()["refresh_token"]})
                self.assertEqual(refresh.status_code, 200, refresh.json().get("error_description"))
                self.assertTrue(refresh.json()["access_token"])

    def test_standalone_exchange_and_legacy_clients(self):
        self.exercise()

    def test_postgres_exchange_and_legacy_clients(self):
        if not self.db:
            self.skipTest("requires disposable PostgreSQL")
        target = urlsplit(self.db)
        self.assertIn(target.hostname, ("localhost", "127.0.0.1", "::1"))
        self.assertEqual(target.path, "/platforma_onboarding_test")
        with patch.dict(os.environ, {"GATEWAY_DATABASE_URL": self.db}):
            self.exercise()

    def test_length_is_independent_of_registration_metadata(self):
        http = self.http()
        for name, uris in [("MCP Client", ["http://localhost/cb"]),
                           ("MCP Client", ["https://client.example/api/connectors/mcp-servers/oauth/callback"]),
                           ("А" * 200, ["https://example.org/app/" + str(i) for i in range(40)])]:
            with self.subTest(redirect_count=len(uris)):
                resp = http.post("/oauth/register", json={"client_name": name, "redirect_uris": uris})
                self.assertEqual(resp.status_code, 201)
                self.assertEqual(len(resp.json()["client_id"]), 50)
                self.assertEqual(resp.json()["redirect_uris"], uris)

    def test_errors_and_expiry(self):
        http = self.http()
        payload = {"redirect_uris": ["http://localhost/cb"]}
        with patch.dict(os.environ, {"GATEWAY_OAUTH_CLIENT_TTL_SECONDS": "-1"}):
            expired = http.post("/oauth/register", json=payload).json()["client_id"]
        with self.assertRaises(ValueError):
            auth.decode_oauth_client(expired)
        with patch.object(oauth_client_registry, "MAX_REGISTRATIONS", 1):
            valid = http.post("/oauth/register", json=payload).json()["client_id"]
            other = http.post("/oauth/register", json=payload)
            self.assertEqual((other.status_code, other.json()["error"]), (503, "temporarily_unavailable"))
            self.assertEqual(auth.decode_oauth_client(valid)["redirect_uris"], payload["redirect_uris"])
        with patch.dict(os.environ, {"GATEWAY_JWT_SECRET": secrets.token_hex(32)}), self.assertRaises(ValueError):
            auth.decode_oauth_client(valid)

    def test_storage_failure_reports_503_and_size_limit_reports_400(self):
        http = self.http()
        payload = {"redirect_uris": ["http://localhost/cb"]}
        too_large = http.post("/oauth/register", json={**payload, "client_name": "x" * 17000})
        self.assertEqual(too_large.status_code, 400)
        with patch.object(oauth_client_registry, "_local_connection", side_effect=OSError("disk unavailable")):
            failure = http.post("/oauth/register", json=payload)
        self.assertEqual((failure.status_code, failure.json()), (503, {"error": "temporarily_unavailable"}))

    def test_postgres_capacity_is_atomic(self):
        if not self.db:
            self.skipTest("requires disposable PostgreSQL")
        target = urlsplit(self.db)
        self.assertIn(target.hostname, ("localhost", "127.0.0.1", "::1"))
        self.assertEqual(target.path, "/platforma_onboarding_test")

        def attempt(i):
            try:
                return auth.register_oauth_client({"redirect_uris": ["https://example.test/" + str(i)]})["client_id"]
            except oauth_client_registry.ClientRegistryUnavailable:
                return None

        with patch.dict(os.environ, {"GATEWAY_DATABASE_URL": self.db}):
            from gateway_mcp.services.storage_core import _connect
            with _connect() as db:
                used = db.execute("SELECT count(*) AS n FROM gateway_oauth_registered_clients WHERE expires_at > now()").fetchone()["n"]
            with patch.object(oauth_client_registry, "MAX_REGISTRATIONS", used + 2), ThreadPoolExecutor(4) as pool:
                successes = [identifier for identifier in pool.map(attempt, range(6)) if identifier]
            self.assertEqual(len(set(successes)), 2)
