"""Shared helpers for the tests.

ServerCase starts the real HTTP handler from server.py on a free local port. Every file path the
server uses (password, OAuth store) points at a temp folder, so the tests never touch real data or
real secrets.
"""
import base64
import hashlib
import html
import http.client
import json
import os
import re
import secrets
import sys
import tempfile
import threading
import unittest
import urllib.parse
from http.server import ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
# On an installed server the real password may be in the environment. The tests use their own.
os.environ.pop("BRIDGE_PASSWORD", None)
import server as api  # noqa: E402

PASSWORD = "test-password-not-real-0123456789"
CLAUDE_REDIRECT = "https://claude.ai/api/mcp/auth_callback"

EXPECTED_TOOLS = [
    "claude_code_overview", "claude_code_open", "claude_code_prompt", "claude_code_wait", "claude_code_read",
    "claude_code_keys", "claude_code_type", "claude_code_close", "vps_shell",
]


def pkce() -> tuple[str, str]:
    verifier = secrets.token_urlsafe(48)
    digest = hashlib.sha256(verifier.encode()).digest()
    return verifier, base64.urlsafe_b64encode(digest).rstrip(b"=").decode()


class ServerCase(unittest.TestCase):
    PATCHED = ("TOKEN_FILE", "OAUTH_FILE")

    @classmethod
    def setUpClass(cls):
        cls.server_tmp = tempfile.TemporaryDirectory()
        root = Path(cls.server_tmp.name)
        cls.saved_paths = {name: getattr(api, name) for name in cls.PATCHED}
        cls.saved_log = api.Handler.log_message
        api.TOKEN_FILE = root / "password"
        api.OAUTH_FILE = root / "oauth.json"
        api.Handler.log_message = lambda *a, **k: None
        api.TOKEN_FILE.write_text(PASSWORD + "\n")
        cls.httpd = ThreadingHTTPServer(("127.0.0.1", 0), api.Handler)
        cls.port = cls.httpd.server_address[1]
        threading.Thread(target=cls.httpd.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        cls.httpd.server_close()
        for name, value in cls.saved_paths.items():
            setattr(api, name, value)
        api.Handler.log_message = cls.saved_log
        cls.server_tmp.cleanup()

    def setUp(self):
        api.login_fails.clear()
        api.auth_codes.clear()
        if api.OAUTH_FILE.exists():
            api.OAUTH_FILE.unlink()

    # --- plain HTTP ---
    def http(self, method, path, body=None, headers=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=30)
        conn.request(method, path, body=body, headers=headers or {})
        resp = conn.getresponse()
        data = resp.read()
        conn.close()
        return resp.status, {k.lower(): v for k, v in resp.getheaders()}, data

    def get_json(self, path, headers=None):
        status, _, data = self.http("GET", path, headers=headers)
        return status, json.loads(data or b"null")

    # --- MCP ---
    def rpc_raw(self, payload, token=PASSWORD):
        headers = {"Content-Type": "application/json"}
        if token:
            headers["Authorization"] = "Bearer " + token
        return self.http("POST", "/mcp", body=json.dumps(payload).encode(), headers=headers)

    def rpc(self, method, params=None, token=PASSWORD, mid=1):
        status, _, data = self.rpc_raw({"jsonrpc": "2.0", "id": mid, "method": method,
                                        "params": params or {}}, token)
        self.assertEqual(status, 200, data)
        return json.loads(data)

    def call_full(self, name, **args):
        reply = self.rpc("tools/call", {"name": name, "arguments": args})
        self.assertNotIn("error", reply, reply)
        return reply["result"]

    # --- OAuth ---
    def register(self, redirect=CLAUDE_REDIRECT, name="test app"):
        status, _, data = self.http("POST", "/register", json.dumps(
            {"client_name": name, "redirect_uris": [redirect]}).encode(), {"Content-Type": "application/json"})
        self.assertEqual(status, 201, data)
        return json.loads(data)["client_id"]

    def authorize_query(self, client_id, challenge, redirect=CLAUDE_REDIRECT, state="xyz", **extra):
        q = {"response_type": "code", "client_id": client_id, "redirect_uri": redirect, "state": state,
             "code_challenge": challenge, "code_challenge_method": "S256", "scope": api.SCOPE}
        q.update(extra)
        return q

    def login(self, client_id, password=PASSWORD, redirect=CLAUDE_REDIRECT):
        """Do what a browser does: open the login page, post back only its hidden fields plus the password."""
        verifier, challenge = pkce()
        q = urllib.parse.urlencode(self.authorize_query(client_id, challenge, redirect))
        status, _, page = self.http("GET", "/authorize?" + q)
        self.assertEqual(status, 200, page)
        hidden = {html.unescape(k): html.unescape(v)
                  for k, v in re.findall(r'name="([^"]+)" value="([^"]*)"', page.decode())}
        form = urllib.parse.urlencode({**hidden, "password": password}).encode()
        status, headers, body = self.http("POST", "/authorize", form,
                                          {"Content-Type": "application/x-www-form-urlencoded"})
        return status, headers, body, verifier

    def code_from(self, headers):
        return dict(urllib.parse.parse_qsl(urllib.parse.urlparse(headers["location"]).query))["code"]

    def token_request(self, **fields):
        status, _, data = self.http("POST", "/token", urllib.parse.urlencode(fields).encode(),
                                    {"Content-Type": "application/x-www-form-urlencoded"})
        return status, json.loads(data)

    def get_tokens(self, redirect=CLAUDE_REDIRECT):
        client = self.register(redirect)
        status, headers, _, verifier = self.login(client, redirect=redirect)
        self.assertEqual(status, 302)
        code = self.code_from(headers)
        status, tokens = self.token_request(grant_type="authorization_code", code=code, client_id=client,
                                            code_verifier=verifier, redirect_uri=redirect)
        self.assertEqual(status, 200, tokens)
        return client, tokens
