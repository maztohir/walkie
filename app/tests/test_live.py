"""Smoke test of an INSTALLED server, through its public address, logging in the way claude.ai does.

Skipped unless you say where to look:

    WALKIE_LIVE_URL=https://walkie.example.com \\
    WALKIE_LIVE_PASSWORD='the password' \\
    python3 -m unittest discover -s tests -p test_live.py -v

It only reads. It never opens or types into a terminal. It leaves one OAuth app named "live-test"
behind; the server drops old apps by itself after 50.
"""
import base64
import hashlib
import html
import json
import os
import re
import secrets
import unittest
import urllib.error
import urllib.parse
import urllib.request

import support  # noqa: F401  (puts app/ on sys.path)
from support import CLAUDE_REDIRECT, EXPECTED_TOOLS

BASE = os.environ.get("WALKIE_LIVE_URL", "").rstrip("/")
LIVE_PASSWORD = os.environ.get("WALKIE_LIVE_PASSWORD", "")


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


OPENER = urllib.request.build_opener(NoRedirect)


def fetch(method, path, body=None, headers=None):
    req = urllib.request.Request(BASE + path, data=body, headers=headers or {}, method=method)
    try:
        resp = OPENER.open(req, timeout=60)
        return resp.status, {k.lower(): v for k, v in resp.headers.items()}, resp.read()
    except urllib.error.HTTPError as e:
        try:
            return e.code, {k.lower(): v for k, v in e.headers.items()}, e.read()
        finally:
            e.close()


@unittest.skipUnless(BASE and LIVE_PASSWORD, "set WALKIE_LIVE_URL and WALKIE_LIVE_PASSWORD to run")
class LiveServer(unittest.TestCase):
    token = None

    @classmethod
    def setUpClass(cls):
        _, _, data = fetch("POST", "/register", json.dumps(
            {"client_name": "live-test", "redirect_uris": [CLAUDE_REDIRECT]}).encode(),
            {"Content-Type": "application/json"})
        client = json.loads(data)["client_id"]
        verifier = secrets.token_urlsafe(48)
        challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
        q = urllib.parse.urlencode({"response_type": "code", "client_id": client, "redirect_uri": CLAUDE_REDIRECT,
                                    "state": "s", "code_challenge": challenge, "code_challenge_method": "S256"})
        _, _, page = fetch("GET", "/authorize?" + q)
        hidden = {html.unescape(k): html.unescape(v)
                  for k, v in re.findall(r'name="([^"]+)" value="([^"]*)"', page.decode())}
        status, headers, _ = fetch("POST", "/authorize",
                                   urllib.parse.urlencode({**hidden, "password": LIVE_PASSWORD}).encode(),
                                   {"Content-Type": "application/x-www-form-urlencoded"})
        assert status == 302, f"login failed with {status}"
        code = dict(urllib.parse.parse_qsl(urllib.parse.urlparse(headers["location"]).query))["code"]
        status, _, data = fetch("POST", "/token", urllib.parse.urlencode(
            {"grant_type": "authorization_code", "code": code, "client_id": client, "code_verifier": verifier,
             "redirect_uri": CLAUDE_REDIRECT}).encode(), {"Content-Type": "application/x-www-form-urlencoded"})
        assert status == 200, f"token exchange failed with {status}"
        cls.token = json.loads(data)["access_token"]

    def rpc(self, method, params=None):
        body = json.dumps({"jsonrpc": "2.0", "id": 1, "method": method, "params": params or {}}).encode()
        status, _, data = fetch("POST", "/mcp", body, {"Content-Type": "application/json",
                                                        "Authorization": "Bearer " + self.token})
        self.assertEqual(status, 200, data)
        return json.loads(data)

    def test_mcp_needs_a_login(self):
        status, headers, _ = fetch("POST", "/mcp", b"{}", {"Content-Type": "application/json"})
        self.assertEqual(status, 401)
        self.assertIn("resource_metadata", headers.get("www-authenticate", ""))

    def test_wrong_token_is_refused(self):
        status, *_ = fetch("POST", "/mcp", b"{}", {"Authorization": "Bearer nope", "Content-Type": "application/json"})
        self.assertEqual(status, 401)

    def test_all_tools_are_there(self):
        names = [t["name"] for t in self.rpc("tools/list")["result"]["tools"]]
        self.assertEqual(sorted(names), sorted(EXPECTED_TOOLS))

    def test_terminal_overview_reaches_the_gate(self):
        result = self.rpc("tools/call", {"name": "claude_code_overview", "arguments": {"sessions": 1}})["result"]
        out = json.loads(result["content"][0]["text"])
        self.assertIn("terminals", out, out)
        self.assertIn("workspaces", out, out)


if __name__ == "__main__":
    unittest.main()
