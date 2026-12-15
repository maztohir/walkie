#!/usr/bin/env python3
"""The terminal gate: the only program the bridge server may run as the workspace user, over SSH.

install.sh pins the server's SSH key to this file in the workspace user's ~/.ssh/authorized_keys with
`restrict,command="/usr/bin/python3 .../term_gate.py --roots Projects"`, so the key cannot open a
shell, a pty or a tunnel.

It reads one JSON request on stdin, {"op": "...", ...}, drives herdr-core (`hc`) with plain argument
lists (never a shell), and prints one JSON reply. herdr-core runs real interactive Claude Code
sessions; these ops let a chat (claude.ai voice) open, prompt, watch, read and answer them. Each
terminal is also placed in the Herdr desktop app's layout (one space per workspace), so you can
watch and take over the same terminals from the app or with `hc attach <name>`.

Settings (command line first, then environment):
  --roots a,b   BRIDGE_ROOTS   folders under the home folder that terminals may open in (default Projects)
  BRIDGE_TERM_HOME  the home folder (default: the user's home)
  BRIDGE_HC         the hc binary (default ~/.local/bin/hc, else hc on PATH)
  BRIDGE_SHELL      the shell that starts claude (default: the user's login shell)
  BRIDGE_PAUSE      multiplier for the short waits for the terminal (tests set 0)

Python standard library only. No third-party code runs here.
"""
import glob
import json
import os
import pwd
import re
import shutil
import subprocess
import sys
import time
import uuid
from pathlib import Path


def _arg(flag: str) -> str:
    argv = sys.argv[1:]
    return argv[argv.index(flag) + 1] if flag in argv[:-1] else ""


def _user_home() -> Path:
    try:
        return Path(pwd.getpwuid(os.getuid()).pw_dir)
    except KeyError:
        return Path.home()


HOME = Path(os.environ.get("BRIDGE_TERM_HOME") or _user_home())
_local_hc = HOME / ".local/bin/hc"
HC = os.environ.get("BRIDGE_HC") or (str(_local_hc) if _local_hc.exists() else shutil.which("hc") or str(_local_hc))
ROOTS = tuple(r.strip().strip("/") for r in (_arg("--roots") or os.environ.get("BRIDGE_ROOTS") or "Projects")
              .split(",") if r.strip().strip("/"))
LAYOUT_DOC = "herdr-app"             # the desktop app's spaces and tabs, kept in herdr-core
CONFIG_DIRS = (".claude",)
STATE = HOME / ".local/state/claude-voice-bridge"
LOG = STATE / "gate.log"
SESSION_LABEL = "bridge.session"

NAME_OK = re.compile(r"^[a-z0-9][a-z0-9-]{0,39}$")
SESSION_OK = re.compile(r"^[0-9a-f-]{8,64}$")
KEYS_OK = {"enter", "esc", "escape", "tab", "shift+tab", "backspace", "space", "up", "down", "left",
           "right", "ctrl+c", "ctrl+d", "ctrl+o", "ctrl+r", "pageup", "pagedown", "home", "end",
           "1", "2", "3", "4", "5", "6", "7", "8", "9", "y", "n"}
MAX_TEXT = 8000
MAX_WAIT = 55          # seconds; a tool call from a chat must come back before its own timeout
DEFAULT_WAIT = 40
PAUSE = float(os.environ.get("BRIDGE_PAUSE") or 1)


class GateError(Exception):
    pass


def pause(seconds: float) -> None:
    time.sleep(seconds * PAUSE)


def login_shell() -> str:
    if os.environ.get("BRIDGE_SHELL"):
        return os.environ["BRIDGE_SHELL"]
    try:
        shell = pwd.getpwuid(os.getuid()).pw_shell
    except KeyError:
        shell = ""
    return shell if shell and os.path.basename(shell) in ("bash", "zsh") else "/bin/bash"


# --- herdr-core ------------------------------------------------------------------------------

def hc(*args: str, timeout: float = 30) -> dict:
    """Run hc with an argument list and --json. Errors come back as {"error": {"kind", "message"}}."""
    try:
        proc = subprocess.run([HC, *args, "--json"], capture_output=True, text=True, timeout=timeout,
                              stdin=subprocess.DEVNULL)
    except subprocess.TimeoutExpired:
        return {"error": {"kind": "gate_timeout", "message": "herdr-core did not answer in time"}}
    except FileNotFoundError:
        return {"error": {"kind": "hc_missing", "message": f"hc not found at {HC}"}}
    for stream in (proc.stdout, proc.stderr):
        for line in reversed(stream.strip().splitlines()):
            try:
                reply = json.loads(line)
            except ValueError:
                continue
            if isinstance(reply, dict):
                return reply
    if proc.returncode:
        return {"error": {"kind": "hc_failed", "message": (proc.stderr or proc.stdout).strip()[-500:]}}
    return {}


def rpc(*calls: tuple) -> list:
    """Several JSON-RPC calls over one `hc connect`. Returns each result, or {"error": ...}."""
    lines = "".join(json.dumps({"jsonrpc": "2.0", "id": n, "method": m, "params": p}) + "\n"
                    for n, (m, p) in enumerate(calls, 1))
    try:
        proc = subprocess.run([HC, "connect"], input=lines, capture_output=True, text=True, timeout=30)
    except (subprocess.TimeoutExpired, FileNotFoundError) as e:
        raise GateError(f"herdr-core did not answer: {e}")
    replies = {}
    for line in proc.stdout.splitlines():
        try:
            msg = json.loads(line)
        except ValueError:
            continue
        if isinstance(msg, dict) and "id" in msg:
            replies[msg["id"]] = msg.get("result") if "result" in msg else {"error": msg.get("error")}
    return [replies.get(n, {"error": {"message": "no answer"}}) for n in range(1, len(calls) + 1)]


def err(reply: dict) -> str | None:
    e = reply.get("error") if isinstance(reply, dict) else None
    return (e.get("message") or e.get("kind") or "failed") if isinstance(e, dict) else None


def terminals() -> list[dict]:
    """Live terminals that run Claude Code or that this gate opened."""
    out = rpc(("terminal.list", {}))[0]
    if err(out):
        raise GateError(f"herdr-core: {err(out)}")
    return [t for t in out.get("terminals") or [] if t.get("state") == "live" and
            ((t.get("status") or {}).get("app") == "claude-code" or (t.get("labels") or {}).get(SESSION_LABEL))]


def terminal(name: str) -> dict:
    for t in terminals():
        if name and name in (t.get("name"), t.get("address")):
            return t
    raise GateError(f"no terminal named {name}. Call claude_code_overview to see the open terminals.")


def status_of(t: dict) -> str:
    return (t.get("status") or {}).get("state") or "starting"


def screen(name: str, lines: int = 60) -> str:
    reply = hc("read", name, "--lines", str(lines))
    return "" if err(reply) else clean_screen(reply.get("text") or "")


def clean_screen(text: str) -> str:
    out = []
    for line in text.splitlines():
        line = line.rstrip()
        if not line or set(line.strip()) <= set("─━╌-"):
            continue
        out.append(line)
    return "\n".join(out)


# --- paths -----------------------------------------------------------------------------------

def rel(cwd: str) -> str:
    try:
        return str(Path(cwd).resolve().relative_to(HOME.resolve()))
    except (ValueError, OSError):
        return cwd


def workspace_of(path: Path) -> tuple[str, Path]:
    """The workspace a path is in: a root's direct child folder (Projects/my-app), or the root itself."""
    parts = Path(rel(str(path))).parts
    for root in ROOTS:
        root_parts = Path(root).parts
        if tuple(parts[:len(root_parts)]) == root_parts:
            if len(parts) > len(root_parts):
                return parts[len(root_parts)], HOME / root / parts[len(root_parts)]
            return Path(root).name, HOME / root
    return path.name, path


def project_path(project: str) -> Path:
    project = str(project or "").strip()
    if project.startswith("~/"):
        project = project[2:]
    elif project.startswith(str(HOME) + "/"):
        project = project[len(str(HOME)) + 1:]
    project = project.strip("/")
    if not project:
        raise GateError(f"project is required, a path under the home folder such as {ROOTS[0]}/my-app")
    path = (HOME / project).resolve()
    allowed = [(HOME / r).resolve() for r in ROOTS]
    if not any(path == a or a in path.parents for a in allowed):
        raise GateError(f"project must be inside {' or '.join('~/' + r for r in ROOTS)}")
    if not path.is_dir():
        raise GateError(f"no such folder: ~/{path.relative_to(HOME.resolve())}")
    return path


def slug(text: str) -> str:
    s = re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")[:32].strip("-")
    return s or "term"


def wait_seconds(args: dict) -> int:
    try:
        seconds = int(args.get("wait_seconds") or DEFAULT_WAIT)
    except (TypeError, ValueError):
        seconds = DEFAULT_WAIT
    return max(1, min(MAX_WAIT, seconds))


def log(op: str, args: dict, outcome: str) -> None:
    try:
        LOG.parent.mkdir(parents=True, exist_ok=True)
        safe = {k: (v[:200] if isinstance(v, str) else v) for k, v in args.items() if k != "op"}
        with LOG.open("a") as f:
            f.write(json.dumps({"time": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "op": op, "args": safe,
                                "outcome": outcome}, ensure_ascii=False) + "\n")
    except OSError:
        pass


# --- the desktop app's layout ----------------------------------------------------------------

def _blocks(node: dict):
    if not isinstance(node, dict):
        return
    if node.get("type") == "block":
        yield node
    for child in node.get("children") or []:
        yield from _blocks(child)


def _edit_layout(change):
    """Read the layout document, apply change(value) and write it back; retry when someone else wrote."""
    for _ in range(5):
        doc = rpc(("doc.get", {"name": LAYOUT_DOC}))[0]
        if err(doc):
            return None
        value = doc.get("value") or {"spaces": []}
        value.setdefault("spaces", [])
        result = change(value)
        done = rpc(("doc.set", {"name": LAYOUT_DOC, "value": value, "version": doc.get("version", 0)}))[0]
        if not err(done):
            return result
        pause(0.2)
    return None


def layout_add(address: str, path: Path, tab: str) -> str:
    """Put the terminal in a tab of its workspace's space. Returns "space / tab"."""
    space_name, folder = workspace_of(path)

    def change(value):
        space = next((s for s in value["spaces"] if s.get("name") == space_name), None)
        if space is None:
            space = {"folder": str(folder), "id": "sp" + uuid.uuid4().hex, "name": space_name, "tabs": []}
            value["spaces"].append(space)
        tab_id = "tb" + uuid.uuid4().hex
        space.setdefault("tabs", []).append({"id": tab_id, "name": tab, "root": {
            "children": [{"content": {"terminal": address}, "id": "p" + uuid.uuid4().hex, "type": "block"}],
            "id": tab_id, "type": "row"}})
        return space["id"], tab_id

    ids = _edit_layout(change)
    where = f"{space_name} / {tab}"
    if ids:
        hc("label", address, f"herdr.space={ids[0]}", f"herdr.tab={ids[1]}", f"where={where}")
    return where


def layout_remove(address: str) -> None:
    """Take the terminal's tab out of the layout; drop a space this leaves empty."""
    def change(value):
        for space in value["spaces"]:
            space["tabs"] = [t for t in space.get("tabs") or []
                             if not any((b.get("content") or {}).get("terminal") == address
                                        for b in _blocks(t.get("root")))]
        value["spaces"] = [s for s in value["spaces"] if s.get("tabs")]
    _edit_layout(change)


# --- Claude transcripts ----------------------------------------------------------------------

def transcript_file(session_id: str) -> Path | None:
    if not session_id or not SESSION_OK.match(session_id):
        return None
    for cfg in CONFIG_DIRS:
        hits = glob.glob(str(HOME / cfg / "projects" / "*" / f"{session_id}.jsonl"))
        if hits:
            return Path(hits[0])
    return None


def _entries(path: Path):
    try:
        with path.open(encoding="utf-8", errors="replace") as f:
            for line in f:
                try:
                    yield json.loads(line)
                except ValueError:
                    continue
    except OSError:
        return


def _is_prompt(entry: dict) -> bool:
    """A real prompt typed by the user, not a tool result or a command echo."""
    if entry.get("type") != "user" or entry.get("isMeta"):
        return False
    content = (entry.get("message") or {}).get("content")
    if isinstance(content, str):
        return not content.lstrip().startswith("<")
    if isinstance(content, list):
        return any(c.get("type") == "text" and not str(c.get("text", "")).lstrip().startswith("<")
                   for c in content if isinstance(c, dict))
    return False


def _text_of(entry: dict) -> str:
    content = (entry.get("message") or {}).get("content")
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(str(c.get("text", "")) for c in content if isinstance(c, dict) and c.get("type") == "text")
    return ""


def last_reply(session_id: str) -> str | None:
    """Claude's text answer to the last prompt, from its own transcript. None when not found."""
    path = transcript_file(session_id)
    if not path:
        return None
    parts: list[str] = []
    for entry in _entries(path):
        if _is_prompt(entry):
            parts = []
        elif entry.get("type") == "assistant":
            text = _text_of(entry).strip()
            if text:
                parts.append(text)
    return "\n\n".join(parts)


def session_summary(path: Path) -> dict | None:
    first, cwd, count = "", "", 0
    for entry in _entries(path):
        cwd = cwd or entry.get("cwd") or ""
        if _is_prompt(entry):
            count += 1
            first = first or _text_of(entry).strip().replace("\n", " ")[:160]
    if not count:
        return None
    return {"session_id": path.stem, "project": rel(cwd), "first_prompt": first, "prompts": count,
            "updated": time.strftime("%Y-%m-%d %H:%M", time.localtime(path.stat().st_mtime))}


def recent_sessions(limit: int = 8, project: str = "") -> list[dict]:
    files = []
    for cfg in CONFIG_DIRS:
        files += glob.glob(str(HOME / cfg / "projects" / "*" / "*.jsonl"))
    files.sort(key=lambda p: os.path.getmtime(p), reverse=True)
    out = []
    for f in files[:limit * 6]:
        summary = session_summary(Path(f))
        if not summary or (project and not summary["project"].startswith(project.strip("/"))):
            continue
        out.append(summary)
        if len(out) >= limit:
            break
    return out


# --- ops -------------------------------------------------------------------------------------

def terminal_view(t: dict) -> dict:
    labels = t.get("labels") or {}
    return {"name": t.get("name") or t.get("address"), "status": status_of(t), "project": rel(t.get("cwd", "")),
            "session_id": labels.get(SESSION_LABEL, ""), "where": labels.get("where", "")}


def workspaces() -> list[str]:
    """Each folder directly inside a root. Claude opens at this level, the way you would on a laptop."""
    out = []
    for root in ROOTS:
        folder = HOME / root
        for d in sorted(folder.iterdir()) if folder.is_dir() else []:
            if d.is_dir() and not d.name.startswith("."):
                out.append(f"{root}/{d.name}")
    return out


def op_overview(args: dict) -> dict:
    try:
        limit = max(1, min(30, int(args.get("sessions") or 8)))
    except (TypeError, ValueError):
        limit = 8
    return {"terminals": [terminal_view(t) for t in terminals()],
            "recent_sessions": recent_sessions(limit, str(args.get("project") or "")),
            "workspaces": workspaces(),
            "note": "Open Claude at the workspace level with claude_code_open(project=<workspace>). To resume, "
                    "pass a recent session's project and session_id."}


def _settle_startup(name: str) -> str:
    """Wait for Claude to be ready, answering the folder-trust screen (the folder is inside ROOTS).
    That screen lists "No, exit" first, so the answer is down, then enter."""
    for _ in range(20):
        text = screen(name, 40)
        if "trust this folder" in text:
            hc("keys", name, "down")
            pause(0.5)
            hc("keys", name, "enter")
            pause(2)
            continue
        if status_of(terminal(name)) in ("idle", "done", "blocked"):
            break
        pause(1.5)
    return screen(name, 25)


def op_open(args: dict) -> dict:
    path = project_path(args.get("project"))
    name = str(args.get("name") or slug(path.name))
    if not NAME_OK.match(name) or len(name) > 32:
        raise GateError("name must be lowercase letters, digits and dashes, at most 32 characters")
    resume = str(args.get("resume") or "").strip()
    if resume and not SESSION_OK.match(resume):
        raise GateError("resume must be a session id from claude_code_overview")
    existing = {t.get("name"): t for t in terminals()}
    if name in existing:
        if Path(existing[name].get("cwd", "")).resolve() == path and not resume:
            return {"opened": False, "note": "this terminal is already open", **terminal_view(existing[name])}
        n = 2
        while f"{name[:29]}-{n}" in existing:
            n += 1
        name = f"{name[:29]}-{n}"
    session = resume or str(uuid.uuid4())
    flag = "--resume" if resume else "--session-id"
    # Through a login shell, so PATH and the user's shell setup apply as when they type `claude`.
    started = hc("run", "--bg", "--name", name, "--cwd", str(path), "--keep", "--no-parent",
                 "--label", f"{SESSION_LABEL}={session}", login_shell(), "-lic", f"claude {flag} {session}",
                 timeout=60)
    if err(started):
        raise GateError(f"Claude did not start: {err(started)}")
    where = layout_add(started.get("address") or name, path, name)
    tail = _settle_startup(name)
    return {"opened": True, **terminal_view(terminal(name)), "where": where, "screen": tail,
            "note": "Ready when status is idle. If status is blocked, read the screen and answer with claude_code_keys."}


def _settled_reply(name: str, waited: dict) -> dict:
    t = terminal(name)
    out = terminal_view(t)
    if err(waited):
        out["error"] = err(waited)
    if waited.get("ended") is False:
        out["status"] = "working"
        out["still_working"] = True
        out["screen"] = screen(name, 15)
        out["note"] = "Claude is still working. Call claude_code_wait again to keep waiting."
        return out
    if out["status"] == "blocked" or waited.get("status") == "blocked":
        out["status"] = "blocked"
        out["question"] = (t.get("status") or {}).get("msg", "")
        out["screen"] = screen(name, 30)
        out["note"] = ("Claude is waiting for an answer (permission or a question). Read it to the user and "
                       "answer with claude_code_keys only after the user says what to choose.")
        return out
    reply = last_reply(out["session_id"])
    for _ in range(8):   # Claude can report done just before it writes its last text to the file
        if reply is None or reply.strip():
            break
        pause(0.4)
        reply = last_reply(out["session_id"])
    if reply is None or not reply.strip():
        out["screen"] = screen(name, 40)
    else:
        out["reply"] = reply[-6000:]
    return out


def op_prompt(args: dict) -> dict:
    name = str(args.get("name") or "")
    text = str(args.get("text") or "")
    if not text.strip():
        raise GateError("text is empty")
    if len(text) > MAX_TEXT:
        raise GateError(f"text is longer than {MAX_TEXT} characters")
    if status_of(terminal(name)) == "blocked":
        out = _settled_reply(name, {"status": "blocked"})
        out["sent"] = False
        out["note"] = "Not sent: Claude is waiting for an answer first. " + out["note"]
        return out
    seconds = wait_seconds(args)
    sent = hc("send", name, text, "--wait", "--timeout", str(seconds), timeout=seconds + 20)
    if err(sent):
        raise GateError(f"could not send: {err(sent)}")
    out = _settled_reply(name, sent.get("wait") or {})
    out["sent"] = True
    return out


def op_wait(args: dict) -> dict:
    name = str(args.get("name") or "")
    terminal(name)
    seconds = wait_seconds(args)
    return _settled_reply(name, hc("wait", name, "--timeout", str(seconds), timeout=seconds + 20))


def op_read(args: dict) -> dict:
    name = str(args.get("name") or "")
    view = terminal_view(terminal(name))
    try:
        lines = max(5, min(400, int(args.get("lines") or 80)))
    except (TypeError, ValueError):
        lines = 80
    return {**view, "screen": screen(name, lines)}


def op_keys(args: dict) -> dict:
    name = str(args.get("name") or "")
    keys = args.get("keys") or []
    if isinstance(keys, str):
        keys = keys.split()
    keys = [str(k).lower() for k in keys]
    if not keys or len(keys) > 10:
        raise GateError("keys must be a list of 1 to 10 keys")
    bad = [k for k in keys if k not in KEYS_OK]
    if bad:
        raise GateError(f"keys not allowed: {', '.join(bad)}. Allowed: {', '.join(sorted(KEYS_OK))}")
    terminal(name)
    for key in keys:
        reply = hc("keys", name, key)
        if err(reply):
            raise GateError(f"key {key} failed: {err(reply)}")
        pause(0.3)
    pause(1.5)
    return {**terminal_view(terminal(name)), "screen": screen(name, 25)}


def op_type(args: dict) -> dict:
    name = str(args.get("name") or "")
    text = str(args.get("text") or "")
    if not text or len(text) > MAX_TEXT:
        raise GateError(f"text must be 1 to {MAX_TEXT} characters")
    if args.get("enter", True) is False:
        raise GateError("typing without Enter is not supported; use claude_code_keys for single keys")
    terminal(name)
    reply = hc("send", name, text, "--force")
    if err(reply):
        raise GateError(f"typing failed: {err(reply)}")
    pause(2)
    return {**terminal_view(terminal(name)), "screen": screen(name, 25)}


def op_close(args: dict) -> dict:
    """Close a terminal. Claude's session stays saved, so it can be resumed later with claude_code_open."""
    name = str(args.get("name") or "")
    t = terminal(name)
    view = terminal_view(t)
    reply = hc("kill", t["address"])
    if err(reply):
        raise GateError(f"could not close {name}: {err(reply)}")
    layout_remove(t["address"])
    return {"closed": view["name"], "project": view["project"], "session_id": view["session_id"],
            "note": "Closed. Resume it later with claude_code_open and this session_id."}


# A plain shell for quick checks, as the workspace user, inside a root. It is not checked by Claude
# Code's permission system, so it refuses the clearly dangerous commands below. Everything is logged.
# This is a guard rail against mistakes, not a sandbox: treat vps_shell as full access for that user.
SHELL_OFF = HOME / ".config/claude-voice-bridge/shell-off"     # touch this file to turn the shell off
SHELL_TIMEOUT = 60
SHELL_MAX_OUT = 12000
SHELL_MAX_CMD = 4000
_HOME_RE = r"(?:~|\$HOME|\$\{HOME\}|" + re.escape(str(HOME)) + r")"
SHELL_BLOCKED = [
    (r"(?:^|[;&|(`]|\$\()\s*(?:sudo|su|doas|pkexec)\b", "sudo and su are not allowed"),
    (r"\bgit\b[^;&|\n]*\bpush\b", "git push is not allowed here; ask the user, then let Claude Code push"),
    (r"\brm\b[^;&|\n]*\s(?:/|/\*|" + _HOME_RE + r"/?\*?)(?=\s|$|[;&|])", "deleting / or the home folder is not allowed"),
    (r"\b(?:mkfs|shutdown|reboot|poweroff|halt)\b|\bdd\b[^;&|\n]*\bof=/dev/", "system commands are not allowed"),
    (r":\s*\(\s*\)\s*\{", "fork bombs are not allowed"),
    (r"\.ssh\b|\.git-credentials|\.credentials\.json|\bauthorized_keys\b",
     "the SSH keys and login files are off limits"),
    (r"\bsystemctl\b[^;&|\n]*\b(?:stop|disable|mask|kill)\b[^;&|\n]*\b(?:herdr|hc-)",
     "herdr-core must keep running"),
    (r"\b(?:hc|herdr-core)\s+(?:server\s+(?:stop|restart)|kill|rm)\b",
     "use claude_code_close to close a terminal; the herdr-core server must keep running"),
]


def _clip(text: str) -> str:
    if len(text) <= SHELL_MAX_OUT:
        return text
    half = SHELL_MAX_OUT // 2
    return text[:half] + f"\n... [{len(text) - SHELL_MAX_OUT} characters cut] ...\n" + text[-half:]


def op_shell(args: dict) -> dict:
    if SHELL_OFF.exists():
        raise GateError(f"the shell is turned off (remove ~/{SHELL_OFF.relative_to(HOME)} to turn it on)")
    command = str(args.get("command") or "").strip()
    if not command or len(command) > SHELL_MAX_CMD:
        raise GateError(f"command must be 1 to {SHELL_MAX_CMD} characters")
    for pattern, why in SHELL_BLOCKED:
        if re.search(pattern, command):
            raise GateError(f"refused: {why}")
    cwd = project_path(args.get("cwd") or ROOTS[0])
    env = {**os.environ, "GIT_TERMINAL_PROMPT": "0", "PAGER": "cat", "GIT_PAGER": "cat", "TERM": "dumb",
           "PATH": f"{HOME}/.local/bin:/usr/local/bin:/usr/bin:/bin"}
    proc = subprocess.Popen(["/bin/bash", "-c", command], cwd=cwd, env=env, stdin=subprocess.DEVNULL,
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, errors="replace",
                            start_new_session=True)
    try:
        out, errs = proc.communicate(timeout=SHELL_TIMEOUT)
        timed_out = False
    except subprocess.TimeoutExpired:
        os.killpg(proc.pid, 9)
        out, errs = proc.communicate()
        timed_out = True
    reply = {"cwd": "~/" + str(cwd.relative_to(HOME.resolve())), "exit_code": proc.returncode,
             "stdout": _clip(out), "stderr": _clip(errs)}
    if timed_out:
        reply["note"] = f"stopped after {SHELL_TIMEOUT} seconds; for long work ask Claude Code instead"
    return reply


def op_check(args: dict) -> dict:
    """Used by install.sh: is everything the tools need in place?"""
    try:
        hc_ok = subprocess.run([HC, "--version"], capture_output=True, timeout=15,
                               stdin=subprocess.DEVNULL).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        hc_ok = False
    claude = shutil.which("claude", path=f"{HOME}/.local/bin:/usr/local/bin:/usr/bin:/bin")
    return {"ok": True, "user": pwd.getpwuid(os.getuid()).pw_name, "home": str(HOME), "roots": list(ROOTS),
            "hc": HC if hc_ok else "", "claude": claude or "", "workspaces": len(workspaces())}


OPS = {"overview": op_overview, "open": op_open, "prompt": op_prompt, "wait": op_wait, "read": op_read,
       "keys": op_keys, "type": op_type, "close": op_close, "shell": op_shell, "check": op_check}


def main() -> int:
    try:
        request = json.loads(sys.stdin.read() or "{}")
        if not isinstance(request, dict):
            raise ValueError
    except ValueError:
        print(json.dumps({"error": "the request must be one JSON object"}))
        return 0
    op = str(request.get("op", ""))
    if op not in OPS:
        print(json.dumps({"error": f"unknown op {op!r}; ops: {', '.join(OPS)}"}))
        return 0
    try:
        reply = OPS[op](request)
        log(op, request, "ok")
    except GateError as e:
        reply = {"error": str(e)}
        log(op, request, f"refused: {e}")
    except Exception as e:   # never a traceback to the caller
        reply = {"error": f"the gate failed: {type(e).__name__}: {e}"}
        log(op, request, f"failed: {type(e).__name__}: {e}")
    print(json.dumps(reply, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
