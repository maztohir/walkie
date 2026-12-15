"""The OAuth login in front of /mcp: registration, login page, PKCE, tokens, refresh."""
import json
import os
import time
import unittest
import urllib.parse

import server as api
from support import CLAUDE_REDIRECT, PASSWORD, ServerCase, pkce


class MetadataTests(ServerCase):
    def test_authorization_server_metadata(self):
        status, meta = self.get_json("/.well-known/oauth-authorization-server")
        self.assertEqual(status, 200)
        self.assertEqual(meta["code_challenge_methods_supported"], ["S256"])
        self.assertTrue(meta["registration_endpoint"].endswith("/register"))
        self.assertTrue(meta["token_endpoint"].endswith("/token"))
        self.assertIn("refresh_token", meta["grant_types_supported"])

    def test_protected_resource_metadata_points_at_mcp(self):
        for path in ("/.well-known/oauth-protected-resource", "/.well-known/oauth-protected-resource/mcp"):
            status, meta = self.get_json(path)
            self.assertEqual(status, 200)
            self.assertTrue(meta["resource"].endswith("/mcp"))
            self.assertEqual(meta["authorization_servers"], [api.PUBLIC_URL])

    def test_unauthenticated_mcp_gets_a_challenge(self):
        status, headers, _ = self.rpc_raw({"jsonrpc": "2.0", "id": 1, "method": "ping"}, token=None)
        self.assertEqual(status, 401)
        self.assertIn("resource_metadata=", headers["www-authenticate"])
        self.assertIn("/.well-known/oauth-protected-resource", headers["www-authenticate"])

    def test_get_mcp_is_401_without_login_and_405_with_it(self):
        self.assertEqual(self.http("GET", "/mcp")[0], 401)
        self.assertEqual(self.http("GET", "/mcp", headers={"Authorization": "Bearer " + PASSWORD})[0], 405)


class RegistrationTests(ServerCase):
    def post_register(self, uris):
        return self.http("POST", "/register", json.dumps({"redirect_uris": uris}).encode(),
                         {"Content-Type": "application/json"})[0]

    def test_allowed_redirect_addresses(self):
        for uri in (CLAUDE_REDIRECT, "https://claude.com/api/mcp/auth_callback",
                    "http://localhost:6274/callback", "http://127.0.0.1:9000/cb"):
            self.assertEqual(self.post_register([uri]), 201, uri)

    def test_other_redirect_addresses_are_refused(self):
        for uri in ("https://evil.example/cb", "http://claude.ai/cb", "https://claude.ai.evil.example/cb",
                    "javascript:alert(1)", "https://evil.example/https://claude.ai/",
                    "https://chatgpt.com/connector_platform_oauth_redirect"):
            self.assertEqual(self.post_register([uri]), 400, uri)

    def test_one_bad_address_refuses_the_whole_request(self):
        self.assertEqual(self.post_register([CLAUDE_REDIRECT, "https://evil.example/cb"]), 400)

    def test_empty_or_missing_redirects_are_refused(self):
        self.assertEqual(self.post_register([]), 400)
        status = self.http("POST", "/register", b"{}", {"Content-Type": "application/json"})[0]
        self.assertEqual(status, 400)

    def test_old_clients_are_dropped_after_the_limit(self):
        for _ in range(api.MAX_CLIENTS + 3):
            self.register()
        self.assertEqual(len(api.oauth_load()["clients"]), api.MAX_CLIENTS)


class AuthorizeTests(ServerCase):
    def test_unknown_client_is_refused(self):
        _, challenge = pkce()
        q = urllib.parse.urlencode(self.authorize_query("nope", challenge))
        self.assertEqual(self.http("GET", "/authorize?" + q)[0], 400)

    def test_redirect_must_match_the_registered_one(self):
        client = self.register(CLAUDE_REDIRECT)
        _, challenge = pkce()
        q = urllib.parse.urlencode(self.authorize_query(client, challenge, "https://claude.com/api/mcp/auth_callback"))
        self.assertEqual(self.http("GET", "/authorize?" + q)[0], 400)

    def test_pkce_s256_is_required(self):
        client = self.register()
        _, challenge = pkce()
        for extra in ({"code_challenge_method": "plain"}, {"code_challenge_method": ""},
                      {"code_challenge": ""}, {"response_type": "token"}):
            q = urllib.parse.urlencode(self.authorize_query(client, challenge, **extra))
            self.assertEqual(self.http("GET", "/authorize?" + q)[0], 400, extra)

    def test_login_page_repeats_every_field_the_post_needs(self):
        # Regression: the form once forgot response_type and code_challenge_method.
        client = self.register()
        _, challenge = pkce()
        q = urllib.parse.urlencode(self.authorize_query(client, challenge))
        page = self.http("GET", "/authorize?" + q)[2].decode()
        for field in ("client_id", "redirect_uri", "state", "code_challenge", "code_challenge_method",
                      "response_type", "scope"):
            self.assertIn(f'name="{field}"', page, field)
        self.assertIn('type="password"', page)

    def test_login_page_escapes_html_in_the_app_name_and_state(self):
        client = self.register(name="<script>alert(1)</script>")
        _, challenge = pkce()
        q = urllib.parse.urlencode(self.authorize_query(client, challenge, state='"><b>x'))
        page = self.http("GET", "/authorize?" + q)[2].decode()
        self.assertNotIn("<script>alert(1)</script>", page)
        self.assertNotIn('"><b>x', page)

    def test_wrong_password_is_refused_and_does_not_redirect(self):
        client = self.register()
        status, headers, body, _ = self.login(client, password="wrong")
        self.assertEqual(status, 401)
        self.assertNotIn("location", headers)
        self.assertIn(b"Wrong password", body)

    def test_right_password_redirects_with_code_and_state(self):
        client = self.register()
        status, headers, _, _ = self.login(client)
        self.assertEqual(status, 302)
        self.assertTrue(headers["location"].startswith(CLAUDE_REDIRECT + "?"))
        query = dict(urllib.parse.parse_qsl(urllib.parse.urlparse(headers["location"]).query))
        self.assertEqual(query["state"], "xyz")
        self.assertGreater(len(query["code"]), 20)

    def test_five_wrong_tries_lock_even_the_right_password(self):
        client = self.register()
        for _ in range(api.MAX_LOGIN_FAILS):
            self.assertEqual(self.login(client, password="wrong")[0], 401)
        status, _, body, _ = self.login(client)
        self.assertEqual(status, 429)
        self.assertIn(b"Too many", body)

    def test_the_lock_ends_after_the_window(self):
        client = self.register()
        for _ in range(api.MAX_LOGIN_FAILS):
            self.login(client, password="wrong")
        api.login_fails[:] = [time.time() - api.LOGIN_WINDOW - 1] * api.MAX_LOGIN_FAILS
        self.assertEqual(self.login(client)[0], 302)


class TokenTests(ServerCase):
    def exchange(self, client, code, verifier, **override):
        fields = dict(grant_type="authorization_code", code=code, client_id=client,
                      code_verifier=verifier, redirect_uri=CLAUDE_REDIRECT)
        fields.update(override)
        return self.token_request(**fields)

    def fresh_code(self):
        client = self.register()
        _, headers, _, verifier = self.login(client)
        return client, self.code_from(headers), verifier

    def test_good_exchange_returns_both_tokens(self):
        client, code, verifier = self.fresh_code()
        status, tokens = self.exchange(client, code, verifier)
        self.assertEqual(status, 200)
        self.assertEqual(tokens["token_type"], "Bearer")
        self.assertEqual(tokens["expires_in"], api.ACCESS_TTL)
        self.assertTrue(tokens["access_token"] and tokens["refresh_token"])

    def test_wrong_verifier_is_refused(self):
        client, code, _ = self.fresh_code()
        self.assertEqual(self.exchange(client, code, "x" * 50)[0], 400)

    def test_a_code_works_once(self):
        client, code, verifier = self.fresh_code()
        self.assertEqual(self.exchange(client, code, verifier)[0], 200)
        self.assertEqual(self.exchange(client, code, verifier)[0], 400)

    def test_a_failed_attempt_burns_the_code(self):
        client, code, verifier = self.fresh_code()
        self.exchange(client, code, "x" * 50)
        self.assertEqual(self.exchange(client, code, verifier)[0], 400)

    def test_code_is_bound_to_its_client_and_redirect(self):
        client, code, verifier = self.fresh_code()
        self.assertEqual(self.exchange(client, code, verifier, client_id="other")[0], 400)
        client, code, verifier = self.fresh_code()
        self.assertEqual(self.exchange(client, code, verifier, redirect_uri="https://claude.ai/x")[0], 400)

    def test_expired_code_is_refused(self):
        client, code, verifier = self.fresh_code()
        api.auth_codes[code]["exp"] = time.time() - 1
        self.assertEqual(self.exchange(client, code, verifier)[0], 400)

    def test_unknown_grant_type(self):
        status, body = self.token_request(grant_type="password", username="a", password="b")
        self.assertEqual((status, body["error"]), (400, "unsupported_grant_type"))

    def test_access_token_opens_mcp(self):
        _, tokens = self.get_tokens()
        reply = self.rpc("tools/list", token=tokens["access_token"])
        self.assertIn("tools", reply["result"])

    def test_garbage_and_missing_tokens_are_refused(self):
        for token in ("garbage", "", "a" * 64):
            status, *_ = self.rpc_raw({"jsonrpc": "2.0", "id": 1, "method": "ping"}, token=token or None)
            self.assertEqual(status, 401, token)

    def test_the_password_works_as_a_bearer_token_for_scripts(self):
        self.assertIn("result", self.rpc("ping", token=PASSWORD))

    def test_expired_access_token_is_refused(self):
        _, tokens = self.get_tokens()
        data = api.oauth_load()
        for entry in data["access"].values():
            entry["exp"] = time.time() - 1
        api.oauth_save(data)
        status, *_ = self.rpc_raw({"jsonrpc": "2.0", "id": 1, "method": "ping"}, token=tokens["access_token"])
        self.assertEqual(status, 401)

    def test_refresh_gives_new_tokens_and_retires_the_old_refresh_token(self):
        client, tokens = self.get_tokens()
        status, fresh = self.token_request(grant_type="refresh_token", refresh_token=tokens["refresh_token"],
                                           client_id=client)
        self.assertEqual(status, 200)
        self.assertNotEqual(fresh["refresh_token"], tokens["refresh_token"])
        self.assertIn("result", self.rpc("ping", token=fresh["access_token"]))
        again, _ = self.token_request(grant_type="refresh_token", refresh_token=tokens["refresh_token"],
                                      client_id=client)
        self.assertEqual(again, 400)

    def test_refresh_token_belongs_to_one_client(self):
        client, tokens = self.get_tokens()
        status, _ = self.token_request(grant_type="refresh_token", refresh_token=tokens["refresh_token"],
                                       client_id="someone-else")
        self.assertEqual(status, 400)

    def test_tokens_are_stored_hashed_and_the_file_is_private(self):
        _, tokens = self.get_tokens()
        stored = api.OAUTH_FILE.read_text()
        self.assertNotIn(tokens["access_token"], stored)
        self.assertNotIn(tokens["refresh_token"], stored)
        self.assertEqual(oct(os.stat(api.OAUTH_FILE).st_mode & 0o777), "0o600")

    def test_expired_tokens_are_swept_on_the_next_exchange(self):
        client, _ = self.get_tokens()
        data = api.oauth_load()
        for kind in ("access", "refresh"):
            for entry in data[kind].values():
                entry["exp"] = time.time() - 1
        api.oauth_save(data)
        self.get_tokens()
        data = api.oauth_load()
        self.assertEqual(len(data["access"]), 1)
        self.assertEqual(len(data["refresh"]), 1)

    def test_password_file_change_takes_effect_at_once(self):
        client = self.register()
        api.TOKEN_FILE.write_text("a-brand-new-password\n")
        try:
            self.assertEqual(self.login(client, password=PASSWORD)[0], 401)
            self.assertEqual(self.login(client, password="a-brand-new-password")[0], 302)
        finally:
            api.TOKEN_FILE.write_text(PASSWORD + "\n")


class RedirectHostSettingTests(ServerCase):
    def test_extra_hosts_can_be_allowed(self):
        saved = set(api.REDIRECT_HOSTS)
        api.REDIRECT_HOSTS.add("chatgpt.com")
        try:
            self.register("https://chatgpt.com/connector_platform_oauth_redirect")
        finally:
            api.REDIRECT_HOSTS.clear()
            api.REDIRECT_HOSTS.update(saved)


if __name__ == "__main__":
    unittest.main()
