"""The claude_code_ tools end to end through the MCP server: tools_term -> bin/term_gate.py -> herdr-core.

hc is replaced by tests/fake_hc.py, and SSH by a direct run of the gate (BRIDGE_GATE_COMMAND), so
these tests run anywhere without a terminal host.
"""
import json
import os
import shlex
import subprocess
import sys
import tempfile
from pathlib import Path

from support import ServerCase

APP = Path(__file__).resolve().parent.parent
GATE = APP / "bin/term_gate.py"
FAKE = Path(__file__).resolve().parent / "fake_hc.py"
APP_REPO = "Projects/my-app"
API_REPO = "Projects/shop/api"
NOTES = "Notes/ideas"


class TermCase(ServerCase):
    ROOTS = "Projects,Notes"

    def setUp(self):
        super().setUp()
        self.tmp = tempfile.TemporaryDirectory()
        self.home = Path(self.tmp.name)
        for repo in (APP_REPO, API_REPO):
            (self.home / repo / ".git").mkdir(parents=True)
        (self.home / NOTES).mkdir(parents=True)
        (self.home / "secret-stuff").mkdir()
        self.state = self.home / "fake-hc.json"
        self.env = {"BRIDGE_GATE_COMMAND": f"{shlex.quote(sys.executable)} {shlex.quote(str(GATE))} "
                                           f"--roots {self.ROOTS}",
                    "BRIDGE_TERM_HOME": str(self.home),
                    "BRIDGE_HC": str(FAKE),
                    "BRIDGE_PAUSE": "0",
                    "BRIDGE_SHELL": "/bin/bash",
                    "FAKE_HC_STATE": str(self.state)}
        self.saved_env = {k: os.environ.get(k) for k in self.env}
        os.environ.update(self.env)

    def tearDown(self):
        for k, v in self.saved_env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        self.tmp.cleanup()
        super().tearDown()

    def term(self, tool, **args):
        reply = self.rpc("tools/call", {"name": tool, "arguments": args})
        return json.loads(reply["result"]["content"][0]["text"])

    def fake(self) -> dict:
        return json.loads(self.state.read_text())

    def t(self, name) -> dict:
        return next(t for t in self.fake()["terminals"].values() if t["name"] == name and t["state"] == "live")

    def live(self) -> list:
        return [t for t in self.fake()["terminals"].values() if t["state"] == "live"] if self.state.exists() else []

    def layout(self) -> dict:
        doc = self.fake()["docs"].get("herdr-app") or {"value": {"spaces": []}}
        return {s["name"]: [t["name"] for t in s["tabs"]] for s in doc["value"]["spaces"]}

    def open_idle(self, project=APP_REPO, **extra):
        out = self.term("claude_code_open", project=project, **extra)
        self.assertNotIn("error", out, out)
        return out

    def run_gate(self, request, *argv):
        proc = subprocess.run([sys.executable, str(GATE), *argv], input=json.dumps(request),
                              capture_output=True, text=True, env={**os.environ})
        return json.loads(proc.stdout)


class OpenTests(TermCase):
    def test_opens_claude_in_the_project_and_answers_the_trust_screen(self):
        out = self.open_idle()
        self.assertTrue(out["opened"])
        self.assertEqual((out["name"], out["status"], out["project"]), ("my-app", "idle", APP_REPO))
        self.assertEqual(self.t("my-app")["keys"], ["down", "enter"])
        self.assertEqual(out["where"], "my-app / my-app")

    def test_an_open_terminal_in_the_same_folder_is_reused(self):
        self.open_idle()
        again = self.term("claude_code_open", project="~/" + APP_REPO)
        self.assertFalse(again["opened"])
        self.assertEqual(len(self.live()), 1)

    def test_the_same_name_in_another_folder_gets_a_number(self):
        self.open_idle(NOTES, name="work-a")
        out = self.open_idle(APP_REPO, name="work-a")
        self.assertEqual(out["name"], "work-a-2")

    def test_resume_passes_the_session_to_claude(self):
        sid = "0c23e4d7-845f-4037-95ab-8188a3bb5fc1"
        out = self.open_idle(resume=sid)
        self.assertEqual(out["session_id"], sid)
        self.assertEqual(self.t("my-app")["argv"][-1], f"claude --resume {sid}")

    def test_a_new_terminal_gets_its_own_session_id_and_starts_through_a_login_shell(self):
        out = self.open_idle()
        self.assertRegex(out["session_id"], r"^[0-9a-f-]{36}$")
        self.assertEqual(self.t("my-app")["argv"], ["/bin/bash", "-lic", f"claude --session-id {out['session_id']}"])

    def test_terminals_go_into_one_space_per_workspace(self):
        self.open_idle()
        self.open_idle(API_REPO)
        self.open_idle("Projects/shop", name="shop")
        self.open_idle(NOTES)
        self.assertEqual(self.layout(), {"my-app": ["my-app"], "shop": ["api", "shop"], "ideas": ["ideas"]})
        self.assertEqual(self.t("api")["labels"]["where"], "shop / api")

    def test_folders_outside_the_roots_are_refused(self):
        for bad in ("Projects/../secret-stuff", "/etc", "secret-stuff", "Projects/missing", "", "~"):
            out = self.term("claude_code_open", project=bad)
            self.assertIn("error", out, bad)
        self.assertFalse(self.live())

    def test_bad_names_and_session_ids_are_refused(self):
        self.assertIn("error", self.term("claude_code_open", project=NOTES, name="Bad Name!"))
        self.assertIn("error", self.term("claude_code_open", project=NOTES, resume="x; rm -rf /"))


class RootsTests(TermCase):
    ROOTS = "Projects"

    def test_only_the_configured_roots_are_open(self):
        self.assertIn("~/Projects", self.term("claude_code_open", project=NOTES)["error"])
        self.assertEqual(self.term("claude_code_overview")["workspaces"], ["Projects/my-app", "Projects/shop"])

    def test_roots_come_from_the_environment_when_not_on_the_command_line(self):
        os.environ["BRIDGE_ROOTS"] = "Notes"
        try:
            out = self.run_gate({"op": "overview"})
        finally:
            del os.environ["BRIDGE_ROOTS"]
        self.assertEqual(out["workspaces"], ["Notes/ideas"])


class PromptTests(TermCase):
    def test_prompt_returns_claudes_answer_from_its_transcript(self):
        self.open_idle()
        out = self.term("claude_code_prompt", name="my-app", text="count the files")
        self.assertTrue(out["sent"])
        self.assertEqual(out["status"], "done")
        self.assertEqual(out["reply"], "echo: count the files")

    def test_a_long_turn_says_still_working_and_claude_code_wait_picks_it_up(self):
        self.open_idle()
        out = self.term("claude_code_prompt", name="my-app", text="a slow job", wait_seconds=1)
        self.assertTrue(out["still_working"])
        self.assertIn("claude_code_wait", out["note"])
        waited = self.term("claude_code_wait", name="my-app", wait_seconds=1)
        self.assertTrue(waited["still_working"])

    def test_a_permission_question_comes_back_as_blocked_with_the_screen(self):
        self.open_idle()
        out = self.term("claude_code_prompt", name="my-app", text="needs permission")
        self.assertEqual(out["status"], "blocked")
        self.assertIn("Do you want to run", out["screen"])
        self.assertIn("Run this command?", out["question"])
        again = self.term("claude_code_prompt", name="my-app", text="next")
        self.assertFalse(again["sent"])

    def test_unknown_terminal(self):
        out = self.term("claude_code_prompt", name="nope", text="hi")
        self.assertIn("claude_code_overview", out["error"])

    def test_empty_and_huge_text_is_refused(self):
        self.open_idle()
        self.assertIn("error", self.term("claude_code_prompt", name="my-app", text="  "))
        self.assertIn("error", self.term("claude_code_prompt", name="my-app", text="x" * 8001))


class KeysTypeReadTests(TermCase):
    def test_allowed_keys_are_sent_in_order(self):
        self.open_idle()
        out = self.term("claude_code_keys", name="my-app", keys=["2", "enter"])
        self.assertNotIn("error", out)
        self.assertEqual(self.t("my-app")["keys"][-2:], ["2", "enter"])

    def test_answering_a_question_then_waiting_gives_the_reply(self):
        self.open_idle()
        self.term("claude_code_prompt", name="my-app", text="needs permission")
        self.term("claude_code_keys", name="my-app", keys=["1"])
        self.assertEqual(self.term("claude_code_wait", name="my-app")["reply"], "you chose 1")

    def test_other_keys_are_refused_before_anything_is_sent(self):
        self.open_idle()
        before = len(self.fake()["log"])
        out = self.term("claude_code_keys", name="my-app", keys=["enter", "rm -rf"])
        self.assertIn("not allowed", out["error"])
        self.assertFalse([c for c in self.fake()["log"][before:] if c[:1] == ["keys"]])

    def test_type_sends_text_even_when_claude_is_asking(self):
        self.open_idle()
        self.term("claude_code_prompt", name="my-app", text="needs permission")
        self.term("claude_code_type", name="my-app", text="abc123")
        self.assertEqual(self.t("my-app")["typed"][-1], "abc123")
        self.assertIn("--force", [c for c in self.fake()["log"] if c[:1] == ["send"]][-1])

    def test_type_without_enter_is_refused(self):
        self.open_idle()
        self.assertIn("error", self.term("claude_code_type", name="my-app", text="x", enter=False))

    def test_read_returns_the_screen(self):
        self.open_idle()
        self.assertIn("auto mode on", self.term("claude_code_read", name="my-app")["screen"])


class OverviewTests(TermCase):
    def test_lists_terminals_recent_sessions_and_workspaces(self):
        self.open_idle()
        self.term("claude_code_prompt", name="my-app", text="first task")
        out = self.term("claude_code_overview")
        self.assertEqual([t["name"] for t in out["terminals"]], ["my-app"])
        self.assertEqual(out["recent_sessions"][0]["first_prompt"], "first task")
        self.assertEqual(out["recent_sessions"][0]["project"], APP_REPO)
        self.assertEqual(out["workspaces"], ["Projects/my-app", "Projects/shop", "Notes/ideas"])

    def test_the_project_filter(self):
        self.open_idle()
        self.term("claude_code_prompt", name="my-app", text="first task")
        self.assertEqual(self.term("claude_code_overview", project="Notes")["recent_sessions"], [])


class CloseTests(TermCase):
    def test_closing_keeps_the_session_and_takes_the_tab_out_of_the_layout(self):
        session = self.open_idle()["session_id"]
        self.open_idle(NOTES)
        out = self.term("claude_code_close", name="my-app")
        self.assertEqual(out["session_id"], session)
        self.assertEqual([t["name"] for t in self.term("claude_code_overview")["terminals"]], ["ideas"])
        self.assertEqual(self.layout(), {"ideas": ["ideas"]})

    def test_closed_then_resumed_lands_in_the_space_again(self):
        session = self.open_idle()["session_id"]
        self.term("claude_code_close", name="my-app")
        out = self.open_idle(resume=session)
        self.assertEqual((out["session_id"], out["where"]), (session, "my-app / my-app"))

    def test_closing_an_unknown_terminal_is_an_error(self):
        self.assertIn("error", self.term("claude_code_close", name="nope"))


class ShellTests(TermCase):
    def test_runs_a_command_in_the_workspace(self):
        out = self.term("vps_shell", command="pwd; echo hello", cwd="Projects/shop")
        self.assertEqual(out["exit_code"], 0, out)
        self.assertTrue(out["stdout"].strip().endswith("hello"))
        self.assertTrue(out["stdout"].splitlines()[0].endswith("/Projects/shop"))
        self.assertEqual(out["cwd"], "~/Projects/shop")

    def test_the_default_folder_is_the_first_root(self):
        self.assertEqual(self.term("vps_shell", command="pwd")["cwd"], "~/Projects")

    def test_can_write_inside_a_workspace(self):
        self.term("vps_shell", command="echo note > todo.txt", cwd=NOTES)
        self.assertEqual((self.home / NOTES / "todo.txt").read_text(), "note\n")

    def test_exit_code_and_stderr_come_back(self):
        out = self.term("vps_shell", command="echo oops >&2; exit 3")
        self.assertEqual((out["exit_code"], out["stderr"].strip()), (3, "oops"))

    def test_folders_outside_the_workspaces_are_refused(self):
        for cwd in ("/etc", "../..", ".ssh", "secret-stuff"):
            self.assertIn("error", self.term("vps_shell", command="ls", cwd=cwd), cwd)

    def test_dangerous_commands_are_refused(self):
        for command in ("sudo ls", "ls; sudo rm x", "git push origin main", "git -C x push", "rm -rf /",
                        "rm -rf ~", "rm -rf $HOME/*", "cat ~/.ssh/id_ed25519", "cat ~/.git-credentials",
                        "cat ~/.claude/.credentials.json", "dd if=/dev/zero of=/dev/vda", ":(){ :|:& };:",
                        "systemctl --user stop herdr", "hc server stop", "hc kill t1"):
            out = self.term("vps_shell", command=command)
            self.assertIn("refused", out.get("error", ""), command)

    def test_ordinary_deletes_are_allowed(self):
        (self.home / NOTES / "old.txt").write_text("x")
        out = self.term("vps_shell", command="rm -f old.txt && ls", cwd=NOTES)
        self.assertEqual(out["exit_code"], 0, out)
        self.assertFalse((self.home / NOTES / "old.txt").exists())

    def test_the_off_switch(self):
        off = self.home / ".config/claude-voice-bridge/shell-off"
        off.parent.mkdir(parents=True)
        off.touch()
        self.assertIn("turned off", self.term("vps_shell", command="ls")["error"])

    def test_tokens_in_the_output_are_hidden(self):
        out = self.term("vps_shell", command="echo ghp_" + "y" * 36)
        self.assertEqual(out["stdout"].strip(), "[hidden]")

    def test_long_output_is_cut_in_the_middle(self):
        out = self.term("vps_shell", command="python3 -c \"print('a' * 30000)\"")
        self.assertIn("characters cut", out["stdout"])


class GateTests(TermCase):
    def test_an_unreachable_host_gives_an_error_not_a_crash(self):
        os.environ["BRIDGE_GATE_COMMAND"] = "false"
        self.assertIn("error", self.term("claude_code_overview"))

    def test_the_gate_refuses_unknown_ops_and_bad_input(self):
        self.assertIn("unknown op", self.run_gate({"op": "exec", "cmd": "id"})["error"])
        proc = subprocess.run([sys.executable, str(GATE)], input="[1, 2]", capture_output=True, text=True,
                              env={**os.environ})
        self.assertIn("one JSON object", json.loads(proc.stdout)["error"])

    def test_the_gate_logs_each_request(self):
        self.open_idle()
        log = (self.home / ".local/state/claude-voice-bridge/gate.log").read_text().splitlines()
        self.assertEqual(json.loads(log[-1])["op"], "open")

    def test_the_check_op_reports_what_the_installer_needs(self):
        out = self.run_gate({"op": "check"}, "--roots", "Projects,Notes")
        self.assertEqual(out["roots"], ["Projects", "Notes"])
        self.assertEqual(out["hc"], str(FAKE))
        self.assertEqual(out["workspaces"], 3)


if __name__ == "__main__":
    import unittest
    unittest.main()
