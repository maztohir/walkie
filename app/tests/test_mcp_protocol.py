"""The MCP endpoint itself: handshake, the tool list, naming rules, errors, other routes."""
import json
import unittest
from unittest import mock

import server as api
from support import EXPECTED_TOOLS, PASSWORD, ServerCase

READ_ONLY = {"claude_code_overview", "claude_code_wait", "claude_code_read"}
DESTRUCTIVE = {"claude_code_keys", "claude_code_type", "claude_code_close", "vps_shell"}


class HandshakeTests(ServerCase):
    def test_initialize_echoes_the_protocol_version_and_carries_instructions(self):
        reply = self.rpc("initialize", {"protocolVersion": "2025-06-18"})["result"]
        self.assertEqual(reply["protocolVersion"], "2025-06-18")
        self.assertIn("tools", reply["capabilities"])
        self.assertEqual(reply["serverInfo"]["name"], "claude-voice-bridge")
        self.assertIn("claude_code_overview", reply["instructions"])

    def test_ping(self):
        self.assertEqual(self.rpc("ping")["result"], {})

    def test_notifications_get_an_empty_202(self):
        status, _, body = self.rpc_raw({"jsonrpc": "2.0", "method": "notifications/initialized"})
        self.assertEqual((status, body), (202, b""))

    def test_unknown_method(self):
        self.assertEqual(self.rpc("resources/list")["error"]["code"], -32601)

    def test_batch_requests(self):
        status, _, data = self.rpc_raw([{"jsonrpc": "2.0", "id": 1, "method": "ping"},
                                        {"jsonrpc": "2.0", "method": "notifications/initialized"},
                                        {"jsonrpc": "2.0", "id": 2, "method": "ping"}])
        self.assertEqual(status, 200)
        self.assertEqual([r["id"] for r in json.loads(data)], [1, 2])

    def test_a_batch_entry_that_is_not_an_object_gets_an_error(self):
        status, _, data = self.rpc_raw([1, {"jsonrpc": "2.0", "id": 2, "method": "ping"}])
        self.assertEqual(status, 200)
        replies = json.loads(data)
        self.assertEqual(replies[0]["error"]["code"], -32600)
        self.assertEqual(replies[1]["result"], {})

    def test_bad_json_is_a_400(self):
        status, *_ = self.http("POST", "/mcp", b"{not json", {"Authorization": "Bearer " + PASSWORD})
        self.assertEqual(status, 400)

    def test_oversized_body_is_a_400(self):
        status, *_ = self.http("POST", "/mcp", b"x" * (api.MAX_BODY + 1), {"Authorization": "Bearer " + PASSWORD})
        self.assertEqual(status, 400)


class ToolListTests(ServerCase):
    def setUp(self):
        super().setUp()
        self.tools = self.rpc("tools/list")["result"]["tools"]
        self.by_name = {t["name"]: t for t in self.tools}

    def test_exactly_the_expected_tools(self):
        self.assertEqual(sorted(self.by_name), sorted(EXPECTED_TOOLS))

    def test_no_duplicates(self):
        names = [t["name"] for t in self.tools]
        self.assertEqual(len(names), len(set(names)))

    def test_names_are_area_then_action(self):
        for name in self.by_name:
            self.assertRegex(name, r"^(claude_code|vps)_[a-z]+$")

    def test_every_tool_is_described_and_has_a_valid_schema(self):
        for tool in self.tools:
            self.assertGreater(len(tool["description"]), 25, tool["name"])
            schema = tool["inputSchema"]
            self.assertEqual(schema["type"], "object", tool["name"])
            props = schema.get("properties", {})
            self.assertTrue(set(schema.get("required", [])) <= set(props), tool["name"])
            for prop, spec in props.items():
                self.assertIn("type", spec, f"{tool['name']}.{prop}")

    def test_read_only_flags(self):
        for name, tool in self.by_name.items():
            flag = tool["annotations"].get("readOnlyHint")
            self.assertEqual(flag is True, name in READ_ONLY, name)

    def test_tools_that_type_or_run_commands_are_marked_destructive(self):
        for name, tool in self.by_name.items():
            self.assertEqual(tool["annotations"].get("destructiveHint") is True, name in DESTRUCTIVE, name)


class DispatchTests(ServerCase):
    def test_every_listed_tool_is_routable(self):
        """Call each tool with empty arguments and the backend stubbed: none may answer 'unknown tool'."""
        with mock.patch.object(api.tools_term, "call", lambda name, args: {"stub": name}):
            for name in EXPECTED_TOOLS:
                reply = self.rpc("tools/call", {"name": name, "arguments": {}})
                self.assertNotIn("error", reply, name)
                self.assertEqual(json.loads(reply["result"]["content"][0]["text"]), {"stub": name})

    def test_unknown_tool_is_a_protocol_error(self):
        reply = self.rpc("tools/call", {"name": "run_anything", "arguments": {"command": "ls"}})
        self.assertEqual(reply["error"]["code"], -32602)

    def test_a_tool_that_blows_up_returns_a_tool_error_not_a_dead_request(self):
        def boom(name, args):
            raise RuntimeError("kaboom")
        with mock.patch.object(api.tools_term, "call", boom):
            result = self.call_full("claude_code_overview")
        self.assertTrue(result["isError"])
        self.assertIn("kaboom", result["content"][0]["text"])

    def test_tool_errors_set_is_error(self):
        with mock.patch.object(api.tools_term, "call", lambda name, args: {"error": "no terminal named x"}):
            result = self.call_full("claude_code_overview")
        self.assertTrue(result["isError"])

    def test_tool_output_never_contains_a_secret_shape(self):
        fake = "ghp_" + "abcdefghij" * 3 + "123456"
        with mock.patch.object(api.tools_term, "call", lambda name, args: {"note": f"token {fake} and x"}):
            text = self.call_full("claude_code_overview")["content"][0]["text"]
        self.assertNotIn(fake, text)
        self.assertIn("[hidden]", text)

    def test_tool_output_never_contains_the_password(self):
        with mock.patch.object(api.tools_term, "call", lambda name, args: {"note": f"pw is {PASSWORD}"}):
            text = self.call_full("claude_code_overview")["content"][0]["text"]
        self.assertNotIn(PASSWORD, text)

    def test_no_ssh_target_gives_a_clear_error(self):
        with mock.patch.object(api.tools_term, "TARGET", ""), mock.patch.dict("os.environ", {"BRIDGE_GATE_COMMAND": ""}):
            result = self.call_full("claude_code_overview")
        self.assertTrue(result["isError"])
        self.assertIn("install.sh", result["content"][0]["text"])


class OtherRouteTests(ServerCase):
    def test_home_and_robots_answer(self):
        status, body = self.get_json("/")
        self.assertEqual(status, 200)
        self.assertTrue(body["mcp"].endswith("/mcp"))
        status, _, text = self.http("GET", "/robots.txt")
        self.assertEqual(status, 200)
        self.assertIn(b"Disallow", text)

    def test_cors_preflight(self):
        status, headers, _ = self.http("OPTIONS", "/mcp")
        self.assertEqual(status, 204)
        self.assertIn("authorization", headers["access-control-allow-headers"].lower())

    def test_unknown_paths_get_a_plain_404(self):
        for path in ("/.env", "/.git/config", "/wp-login.php", "/tasks"):
            self.assertEqual(self.http("GET", path)[0], 404, path)
        status, *_ = self.http("POST", "/jobs", b"{}", {"Authorization": "Bearer " + PASSWORD})
        self.assertEqual(status, 404)


if __name__ == "__main__":
    unittest.main()
