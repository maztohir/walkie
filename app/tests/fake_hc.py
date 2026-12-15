#!/usr/bin/env python3
"""A stand-in for herdr-core's `hc`, for test_term.py. Keeps its state in $FAKE_HC_STATE (JSON).

It answers the commands bin/term_gate.py uses, the way hc 0.1 does: one JSON object on stdout, an
error as {"error": {"kind", "message"}} with exit code 3, and `hc connect` as line-based JSON-RPC
(terminal.list, doc.get, doc.set). A sent prompt writes a Claude-style transcript (user prompt, then
an assistant answer "echo: <prompt>") under $HOME/.claude/projects/, so the gate can read it back.
A prompt with "slow" keeps working; one with "permission" makes Claude ask a question (blocked).
"""
import json
import os
import sys
from pathlib import Path

STATE = Path(os.environ["FAKE_HC_STATE"])
HOME = Path(os.environ["WALKIE_TERM_HOME"])
TRUST = "Quick safety check\n❯ 1. Yes, I trust this folder\n  2. No, exit"


def load() -> dict:
    if STATE.exists():
        return json.loads(STATE.read_text())
    return {"terminals": {}, "docs": {}, "log": [], "next": 1}


def save(state: dict) -> None:
    STATE.write_text(json.dumps(state))


def out(result: dict) -> None:
    print(json.dumps(result))
    sys.exit(0)


def fail(kind: str, message: str) -> None:
    print(json.dumps({"error": {"kind": kind, "message": message, "hint": "see `hc --help`"}}))
    sys.exit(3)


def find(state: dict, name: str) -> dict:
    for t in state["terminals"].values():
        if t["state"] == "live" and name in (t["name"], t["address"]):
            return t
    fail("not_found", f'no terminal "{name}"')


def public(t: dict) -> dict:
    status = {"app": "claude-code", "state": t["status"]} if t["status"] else None
    if status and t.get("msg"):
        status.update(kind="question", msg=t["msg"])
    return {"address": t["address"], "name": t["name"], "cwd": t["cwd"], "state": t["state"],
            "labels": t["labels"], "status": status, "argv": t["argv"]}


def transcript(t: dict) -> Path:
    folder = HOME / ".claude" / "projects" / t["cwd"].replace("/", "-")
    folder.mkdir(parents=True, exist_ok=True)
    return folder / f"{t['labels'].get('walkie.session', 'none')}.jsonl"


def append(t: dict, *entries: dict) -> None:
    with transcript(t).open("a") as f:
        for e in entries:
            f.write(json.dumps({"cwd": t["cwd"], **e}) + "\n")


def flag(argv: list, name: str):
    return argv[argv.index(name) + 1] if name in argv else None


def wait_result(t: dict) -> dict:
    working = t["status"] == "working"
    return {"ended": not working, "reason": "timeout" if working else "status", "status": t["status"],
            "terminal": t["address"]}


def connect(state: dict) -> None:
    for line in sys.stdin:
        msg = json.loads(line)
        method, params = msg["method"], msg.get("params") or {}
        if method == "terminal.list":
            result = {"terminals": [public(t) for t in state["terminals"].values() if t["state"] == "live"]}
        elif method == "doc.get":
            result = state["docs"].get(params["name"], {"value": None, "version": 0})
        elif method == "doc.set":
            doc = state["docs"].get(params["name"], {"value": None, "version": 0})
            if params["version"] != doc["version"]:
                print(json.dumps({"jsonrpc": "2.0", "id": msg["id"], "error": {
                    "code": -32000, "message": f"conflict: version is {doc['version']}"}}))
                continue
            state["docs"][params["name"]] = {"value": params["value"], "version": doc["version"] + 1}
            save(state)
            result = {"version": doc["version"] + 1}
        else:
            result = None
        print(json.dumps({"jsonrpc": "2.0", "id": msg["id"], "result": result}))


def main(argv: list) -> None:
    state = load()
    state["log"].append(argv)
    save(state)
    argv = [a for a in argv if a != "--json"]
    cmd = argv[0] if argv else ""
    if cmd == "--version":
        print("hc 0.0.0-fake")
        sys.exit(0)
    if cmd == "connect":
        return connect(state)
    if cmd == "run":
        rest, labels, i = [], {}, 1
        while i < len(argv):
            a = argv[i]
            if a in ("--name", "--cwd"):
                i += 2
                continue
            if a == "--label":
                k, _, v = argv[i + 1].partition("=")
                labels[k] = v
                i += 2
                continue
            if a.startswith("--"):
                i += 1
                continue
            rest.append(a)
            i += 1
        address = f"t{state['next']}"
        state["next"] += 1
        t = {"address": address, "name": flag(argv, "--name") or address, "cwd": flag(argv, "--cwd"),
             "state": "live", "labels": labels, "status": None, "screen": TRUST, "argv": rest,
             "keys": [], "typed": []}
        state["terminals"][address] = t
        save(state)
        out({"address": address, "name": t["name"], "cwd": t["cwd"], "state": "live"})
    t = find(state, argv[1]) if len(argv) > 1 else fail("usage", "terminal missing")
    if cmd == "keys":
        t["keys"].extend(argv[2:])
        if t["keys"][-2:] == ["down", "enter"] and "trust this folder" in t["screen"]:
            t["screen"], t["status"] = "❯ \n  auto mode on", "idle"
        elif t["status"] == "blocked" and argv[2:] and argv[2] in "123456789":
            append(t, {"type": "assistant", "message": {"role": "assistant", "content": [
                {"type": "text", "text": f"you chose {argv[2]}"}]}})
            t["status"], t["msg"], t["screen"] = "done", "", "❯ "
        save(state)
        out({"status": t["status"]})
    if cmd == "read":
        out({"complete": True, "how": "screen", "text": t["screen"]})
    if cmd == "label":
        for kv in argv[2:]:
            k, _, v = kv.partition("=")
            t["labels"][k] = v
        save(state)
        out({"labels": t["labels"]})
    if cmd == "kill":
        t["state"] = "finished"
        save(state)
        out({"terminal": t["address"], "state": "finished"})
    if cmd == "wait":
        out(wait_result(t))
    if cmd == "send":
        text = argv[2]
        if t["status"] == "blocked" and "--force" not in argv:
            fail("blocked", "the program is blocked; answer it first or use --force")
        t["typed"].append(text)
        if "--wait" not in argv:
            save(state)
            out({"started": True, "status": t["status"]})
        append(t, {"type": "user", "message": {"role": "user", "content": text}})
        if "slow" in text:
            t["status"] = "working"
        elif "permission" in text:
            t["status"], t["msg"] = "blocked", "answer: Run this command? (Yes · No)"
            t["screen"] = "Do you want to run this command?\n❯ 1. Yes\n  2. No"
        else:
            append(t, {"type": "assistant", "message": {"role": "assistant", "content": [
                {"type": "thinking", "thinking": "hm"}, {"type": "text", "text": f"echo: {text}"}]}})
            t["status"] = "done"
        save(state)
        out({"started": True, "status": "idle", "wait": wait_result(t)})
    fail("usage", f"unknown command {cmd}")


if __name__ == "__main__":
    main(sys.argv[1:])
