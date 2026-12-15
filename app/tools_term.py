"""The claude_code_ tools and vps_shell: drive real, interactive Claude Code sessions from a chat.

The sessions run in herdr-core (`hc`, terminals for coding agents) as the workspace user, the Linux
user that owns your projects and is logged in to Claude Code. The server runs as its own system
user. Each tool sends one JSON request over SSH to bin/term_gate.py as the workspace user. That SSH
key may run only the gate (`restrict,command="..."` in authorized_keys), and the gate runs hc with
plain argument lists, never through a shell.

Made for claude.ai voice mode acting as a project manager: look at what's open, open or resume a
session in a project, type a prompt, wait for Claude to finish, read the answer, answer its
permission questions. install.sh sets up the SSH link.

BRIDGE_TERM_TARGET       user@host for SSH (install.sh: <workspace user>@localhost)
BRIDGE_TERM_KEY          the private key the server uses
BRIDGE_TERM_KNOWN_HOSTS  the pinned host key
BRIDGE_GATE_COMMAND      replaces the whole SSH call with a local command that reads stdin (tests)
"""
import json
import os
import shlex
import subprocess

TARGET = os.environ.get("BRIDGE_TERM_TARGET", "")
KEY = os.environ.get("BRIDGE_TERM_KEY", "/var/lib/claude-voice-bridge/ssh/gate_ed25519")
KNOWN_HOSTS = os.environ.get("BRIDGE_TERM_KNOWN_HOSTS", "/var/lib/claude-voice-bridge/ssh/known_hosts")
MAX_WAIT = 55


def _argv() -> list[str]:
    command = os.environ.get("BRIDGE_GATE_COMMAND", "")
    if command:
        return shlex.split(command)
    if not TARGET:
        raise RuntimeError("BRIDGE_TERM_TARGET is not set; run install.sh")
    return ["ssh", "-i", KEY, "-o", "BatchMode=yes", "-o", "IdentitiesOnly=yes",
            "-o", f"UserKnownHostsFile={KNOWN_HOSTS}", "-o", "StrictHostKeyChecking=yes",
            "-o", "ConnectTimeout=10", TARGET]


def gate(request: dict) -> dict:
    try:
        wait = max(1, min(MAX_WAIT, int(request.get("wait_seconds") or 40)))
    except (TypeError, ValueError):
        wait = 40
    try:
        proc = subprocess.run(_argv(), input=json.dumps(request), capture_output=True, text=True,
                              timeout=wait + 90)
    except subprocess.TimeoutExpired:
        return {"error": "the terminal host did not answer in time"}
    except (FileNotFoundError, RuntimeError) as e:
        return {"error": f"cannot reach the terminal host: {e}"}
    lines = proc.stdout.strip().splitlines()
    if lines:
        try:
            reply = json.loads(lines[-1])
            if isinstance(reply, dict):
                return reply
        except ValueError:
            pass
    return {"error": "the terminal host gave no answer",
            "detail": (proc.stderr or proc.stdout).strip()[-400:]}


def _w(name, desc, props, req, read_only=False, destructive=False):
    hints = {"readOnlyHint": True} if read_only else {"readOnlyHint": False, "destructiveHint": destructive}
    return {"name": name, "description": desc, "annotations": hints,
            "inputSchema": {"type": "object", "properties": props, "required": req}}


_NAME = {"type": "string", "description": "terminal name, from claude_code_overview or claude_code_open"}
_WAIT = {"type": "integer",
         "description": f"how long to wait for Claude to finish, 1 to {MAX_WAIT} seconds (default 40)"}

TOOLS = [
    _w("claude_code_overview",
       "Start here when the user wants to work with Claude Code. Shows the open Claude Code terminals on "
       "their server (name, project, status: idle, working, blocked or done), their most recent Claude Code "
       "sessions (to resume work), and their workspaces (one per project folder).",
       {"sessions": {"type": "integer", "description": "how many recent sessions to list (default 8)"},
        "project": {"type": "string", "description": "only list recent sessions in this project path"}},
       [], read_only=True),
    _w("claude_code_open",
       "Open a Claude Code terminal in a workspace, or resume an earlier session. Pass a workspace from "
       "claude_code_overview, e.g. Projects/my-app. To resume, pass the session's own project and its "
       "session_id. If a terminal with that name is already open in that folder, it is returned instead.",
       {"project": {"type": "string", "description": "workspace from claude_code_overview, e.g. Projects/my-app"},
        "name": {"type": "string", "description": "short name for the terminal (default: the folder name)"},
        "resume": {"type": "string",
                   "description": "a session_id from claude_code_overview to continue that session"}},
       ["project"]),
    _w("claude_code_prompt",
       "Type a prompt into a Claude Code terminal and press Enter, exactly as the user would, then wait until "
       "Claude finishes. Returns Claude's answer. If Claude is still working after wait_seconds, it says so: "
       "call claude_code_wait. If Claude is waiting for a permission or a question, the prompt is not sent and "
       "the screen is returned instead. Slash commands such as /compact work too.",
       {"name": _NAME, "text": {"type": "string", "description": "what to type"}, "wait_seconds": _WAIT},
       ["name", "text"]),
    _w("claude_code_wait",
       "Wait until a Claude Code terminal finishes its current turn, then return Claude's answer. Use it "
       "after claude_code_prompt said Claude is still working. Returns early when Claude needs an answer.",
       {"name": _NAME, "wait_seconds": _WAIT}, ["name"], read_only=True),
    _w("claude_code_read",
       "Read what a terminal shows right now: the screen and recent scrollback, as plain text.",
       {"name": _NAME, "lines": {"type": "integer", "description": "how many lines, 5 to 400 (default 80)"}},
       ["name"], read_only=True),
    _w("claude_code_keys",
       "Press keys in a terminal: answer a permission or menu (1, 2, 3, up, down, enter), stop Claude (esc), "
       "or switch mode (shift+tab). Only press keys for a permission question after the user says what to "
       "choose.",
       {"name": _NAME, "keys": {"type": "array", "items": {"type": "string"},
                                "description": "keys in order, e.g. [\"2\"] or [\"down\", \"enter\"]"}},
       ["name", "keys"], destructive=True),
    _w("claude_code_type",
       "Type text into a terminal and press Enter, even while Claude is asking something (for example a "
       "login code or a free-text answer). For normal prompts use claude_code_prompt instead.",
       {"name": _NAME, "text": {"type": "string", "description": "text to type"},
        "enter": {"type": "boolean", "description": "press Enter after the text (default true)"}},
       ["name", "text"], destructive=True),
    _w("vps_shell",
       "Run a shell command on the user's server, as the workspace user, in a workspace folder. Use it for "
       "quick checks: read a file, list a folder, grep, git status or git log. For real work (changes that "
       "need thinking, tests, commits) ask Claude Code with claude_code_prompt instead. It is NOT checked by "
       "Claude Code's permission system. Before a command that changes or deletes anything, tell the user "
       "what it does and wait for their yes. It refuses sudo, git push, deleting / or the home folder, and "
       "the SSH and login files. Each command stops after 60 seconds.",
       {"command": {"type": "string", "description": "the bash command"},
        "cwd": {"type": "string", "description": "folder to run in, e.g. Projects/my-app (default: the first "
                                                 "workspace root)"}},
       ["command"], destructive=True),
    _w("claude_code_close",
       "Close a terminal that is no longer needed. Claude's session stays saved, so it can be resumed later "
       "with claude_code_open. Ask the user first if Claude is still working in it.",
       {"name": _NAME}, ["name"], destructive=True),
]
NAMES = {t["name"] for t in TOOLS}
_OPS = {"claude_code_overview": "overview", "claude_code_open": "open", "claude_code_prompt": "prompt",
        "claude_code_wait": "wait", "claude_code_read": "read", "claude_code_keys": "keys",
        "claude_code_type": "type", "claude_code_close": "close", "vps_shell": "shell"}


def call(name: str, args: dict) -> dict:
    request = {k: v for k, v in (args or {}).items() if v is not None}
    request["op"] = _OPS[name]
    return gate(request)
