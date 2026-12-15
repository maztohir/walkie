#!/usr/bin/env python3
"""Claude Voice Bridge: an MCP server that lets claude.ai (web, desktop and mobile voice mode) drive
real Claude Code terminals on this machine.

One endpoint, POST /mcp, speaks the Model Context Protocol (Streamable HTTP, JSON replies). Login is
OAuth 2.1 with PKCE and dynamic client registration, built in below, with a password login page.
The tools live in tools_term.py; they reach the terminals through bin/term_gate.py.

Python standard library only.
"""
import base64
import hashlib
import hmac
import html
import json
import os
import re
import secrets
import threading
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import tools_term
from settings import DATA, HOST, PORT, PUBLIC_URL, REDIRECT_HOSTS, SECRET_NAMES, secret

VERSION = "0.1.0"
SCOPE = "claude-code"

# The login password: BRIDGE_PASSWORD, or else the one line in this file (read on every request).
TOKEN_FILE = DATA / "password"
MAX_BODY = 16_000


def password() -> str:
    try:
        return secret("BRIDGE_PASSWORD") or TOKEN_FILE.read_text().strip()
    except OSError:
        return ""


def token_ok(header: str, code: str = "") -> bool:
    """The password, from a Bearer header or a login form field."""
    want = password()
    got = header[len("Bearer "):] if header.startswith("Bearer ") else code
    return bool(want) and hmac.compare_digest(got.encode(), want.encode())


# --- Tools. Each tools_ module has TOOLS, NAMES and call(). ---
_MODULES = (tools_term,)
TOOLS = [t for m in _MODULES for t in m.TOOLS]
OWNER = {n: m for m in _MODULES for n in m.NAMES}
INSTRUCTIONS = (
    "This server drives the user's real Claude Code terminals on their own server. To work with code, use "
    "the claude_code_ tools: start with claude_code_overview, then open or resume a session with "
    "claude_code_open, give it the task with claude_code_prompt, and wait for the answer with "
    "claude_code_wait. Claude Code in the terminal reads, edits, tests and commits the code; don't try to "
    "do that work yourself. When a terminal is blocked on a permission or a question, tell the user the "
    "question and the choices, and press keys only after they answer; never approve on your own. Never "
    "ask Claude Code to push, merge, deploy or message other people unless the user said so in this "
    "conversation. Use vps_shell for quick read-only checks; before a command that changes or deletes "
    "anything, say what it does and wait for the user's yes. Close a terminal only when the user says so. "
    "Keep replies short and spoken when the user talks by voice.")

TOKEN_SHAPES = [re.compile(x, re.S) for x in (
    r"gh[pousr]_[A-Za-z0-9]{20,}", r"github_pat_[A-Za-z0-9_]{20,}",
    r"gl(?:pat|cbt|dt|ptt|rt|oas|ft|imt|agent|soat|ffct|cf|rtr)-[A-Za-z0-9_\-]{10,}",
    r"xox[abprs]-[A-Za-z0-9\-]{10,}", r"pk_\d+_[A-Z0-9]{20,}", r"AKIA[0-9A-Z]{16}",
    r"sk-[A-Za-z0-9_\-]{20,}", r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?-----END [A-Z ]*PRIVATE KEY-----")]


def secret_values() -> set[str]:
    """Secret values this server holds, read fresh on each call."""
    found = {secret(name) for name in SECRET_NAMES}
    found |= {v for k, v in os.environ.items() if re.search(r"TOKEN|SECRET|PASSWORD|CREDENTIAL", k)}
    found.add(password())
    return {v for v in found if len(v) >= 8}


def redact(text: str) -> str:
    for value in sorted(secret_values(), key=len, reverse=True):
        text = text.replace(value, "[hidden]")
    for shape in TOKEN_SHAPES:
        text = shape.sub("[hidden]", text)
    return text


def mcp_call(name: str, args: dict):
    return OWNER[name].call(name, args)


def mcp_handle(msg: dict):
    """Returns a JSON-RPC reply dict, or None for a notification."""
    if not isinstance(msg, dict):
        return {"jsonrpc": "2.0", "id": None, "error": {"code": -32600, "message": "invalid request"}}
    mid, method = msg.get("id"), msg.get("method", "")
    if mid is None:
        return None
    def ok(result): return {"jsonrpc": "2.0", "id": mid, "result": result}
    def err(code, text): return {"jsonrpc": "2.0", "id": mid, "error": {"code": code, "message": text}}
    if method == "initialize":
        return ok({"protocolVersion": (msg.get("params") or {}).get("protocolVersion", "2025-03-26"),
                   "capabilities": {"tools": {}},
                   "serverInfo": {"name": "claude-voice-bridge", "version": VERSION},
                   "instructions": INSTRUCTIONS})
    if method == "ping":
        return ok({})
    if method == "tools/list":
        return ok({"tools": TOOLS})
    if method == "tools/call":
        params = msg.get("params") or {}
        name = params.get("name", "")
        if name not in OWNER:
            return err(-32602, "unknown tool")
        try:
            data = mcp_call(name, params.get("arguments") or {})
        except Exception as e:   # a broken tool must give an error result, never a dead request
            data = {"error": f"{type(e).__name__}: {e}"}
        text = redact(json.dumps(data, ensure_ascii=False))   # no tool may return a secret
        return ok({"content": [{"type": "text", "text": text}], "isError": "error" in data})
    return err(-32601, "method not found")


# --- OAuth for /mcp: open client registration, a password login page, PKCE tokens. ---
# The login password is the same one as above. Tokens are stored hashed.
OAUTH_FILE = DATA / "oauth.json"
ACCESS_TTL, REFRESH_TTL, CODE_TTL = 3600, 30 * 86400, 300
MAX_CLIENTS = 50
MAX_LOGIN_FAILS, LOGIN_WINDOW = 5, 600
RESOURCE_META = f"{PUBLIC_URL}/.well-known/oauth-protected-resource"
oauth_lock = threading.Lock()
auth_codes: dict[str, dict] = {}
login_fails: list[float] = []

LOGIN_HTML = """<!doctype html><html lang="en"><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta name="color-scheme" content="light dark"><title>Claude Voice Bridge login</title>
<style>body{font:16px system-ui,sans-serif;max-width:26rem;margin:12vh auto;padding:0 16px}
input,button{font:inherit;padding:.6rem;width:100%;box-sizing:border-box;margin-top:.6rem}
.err{color:#c0392b}</style>
<h1>Claude Voice Bridge</h1>
<p>%%WHO%% wants to open, prompt and read the Claude Code terminals on this server, and run shell
commands there. Enter the bridge password to allow it.</p>
<p class="err">%%ERR%%</p>
<form method="post" action="/authorize">%%HIDDEN%%
<input type="password" name="password" placeholder="Password" autofocus required>
<button type="submit">Allow</button></form></html>"""


def _hash(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


def oauth_load() -> dict:
    try:
        data = json.loads(OAUTH_FILE.read_text())
    except (OSError, ValueError):
        data = {}
    for key in ("clients", "access", "refresh"):
        data.setdefault(key, {})
    return data


def oauth_save(data: dict) -> None:
    OAUTH_FILE.parent.mkdir(parents=True, exist_ok=True)
    tmp = OAUTH_FILE.with_suffix(".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump(data, f)
    os.replace(tmp, OAUTH_FILE)


def redirect_ok(uri: str) -> bool:
    u = urllib.parse.urlparse(uri)
    if u.scheme == "https" and u.hostname in REDIRECT_HOSTS:
        return True
    return u.scheme == "http" and u.hostname in ("localhost", "127.0.0.1")


def oauth_metadata() -> dict:
    return {
        "issuer": PUBLIC_URL,
        "authorization_endpoint": PUBLIC_URL + "/authorize",
        "token_endpoint": PUBLIC_URL + "/token",
        "registration_endpoint": PUBLIC_URL + "/register",
        "response_types_supported": ["code"],
        "grant_types_supported": ["authorization_code", "refresh_token"],
        "code_challenge_methods_supported": ["S256"],
        "token_endpoint_auth_methods_supported": ["none"],
        "scopes_supported": [SCOPE],
    }


def oauth_register(body: dict) -> tuple[int, dict]:
    uris = body.get("redirect_uris")
    if not isinstance(uris, list) or not uris or not all(isinstance(u, str) and redirect_ok(u) for u in uris):
        return 400, {"error": "invalid_redirect_uri"}
    name = str(body.get("client_name", ""))[:80]
    with oauth_lock:
        data = oauth_load()
        if len(data["clients"]) >= MAX_CLIENTS:
            oldest = min(data["clients"], key=lambda c: data["clients"][c]["created"])
            del data["clients"][oldest]
        client_id = secrets.token_urlsafe(16)
        data["clients"][client_id] = {"redirect_uris": uris, "name": name, "created": time.time()}
        oauth_save(data)
    return 201, {"client_id": client_id, "client_name": name, "redirect_uris": uris,
                 "token_endpoint_auth_method": "none", "response_types": ["code"],
                 "grant_types": ["authorization_code", "refresh_token"]}


def authorize_params(q: dict) -> tuple[dict | None, str, str]:
    """Returns (params, client name, error). Never redirect on an error here."""
    client = oauth_load()["clients"].get(q.get("client_id", ""))
    if not client or q.get("redirect_uri") not in client["redirect_uris"]:
        return None, "", "Unknown app or redirect address."
    if q.get("response_type") != "code" or q.get("code_challenge_method") != "S256" \
            or not q.get("code_challenge"):
        return None, "", "The app must use the code flow with PKCE (S256)."
    keys = ("client_id", "redirect_uri", "state", "code_challenge", "scope")
    params = {k: q.get(k, "") for k in keys}
    params.update(response_type="code", code_challenge_method="S256")  # checked above; the form must repeat them
    return params, client["name"] or "An app", ""


def login_page(params: dict, who: str, error: str = "") -> bytes:
    hidden = "".join(f'<input type="hidden" name="{k}" value="{html.escape(v, quote=True)}">'
                     for k, v in params.items())
    page = LOGIN_HTML.replace("%%WHO%%", html.escape(who)).replace("%%ERR%%", html.escape(error))
    return page.replace("%%HIDDEN%%", hidden).encode()


def message_page(text: str) -> bytes:
    return f"<!doctype html><meta charset=utf-8><p>{html.escape(text)}</p>".encode()


def oauth_token(form: dict) -> tuple[int, dict]:
    grant = form.get("grant_type")
    now = time.time()
    with oauth_lock:
        data = oauth_load()
        for kind in ("access", "refresh"):
            data[kind] = {k: v for k, v in data[kind].items() if v["exp"] > now}
        if grant == "authorization_code":
            c = auth_codes.pop(form.get("code", ""), None)
            if not c or c["exp"] < now or c["client_id"] != form.get("client_id"):
                return 400, {"error": "invalid_grant"}
            if form.get("redirect_uri") and form["redirect_uri"] != c["redirect_uri"]:
                return 400, {"error": "invalid_grant"}
            digest = hashlib.sha256(form.get("code_verifier", "").encode()).digest()
            want = base64.urlsafe_b64encode(digest).rstrip(b"=").decode()
            if not hmac.compare_digest(want, c["code_challenge"]):
                return 400, {"error": "invalid_grant"}
            client = c["client_id"]
        elif grant == "refresh_token":
            r = data["refresh"].pop(_hash(form.get("refresh_token", "")), None)
            if not r or r["client"] != form.get("client_id"):
                return 400, {"error": "invalid_grant"}
            client = r["client"]
        else:
            return 400, {"error": "unsupported_grant_type"}
        access, refresh = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
        data["access"][_hash(access)] = {"client": client, "exp": now + ACCESS_TTL}
        data["refresh"][_hash(refresh)] = {"client": client, "exp": now + REFRESH_TTL}
        oauth_save(data)
    return 200, {"access_token": access, "token_type": "Bearer", "expires_in": ACCESS_TTL,
                 "refresh_token": refresh, "scope": SCOPE}


def oauth_access_ok(header: str) -> bool:
    """A valid OAuth access token, or the plain password (for scripts and tests)."""
    if token_ok(header):
        return True
    if not header.startswith("Bearer "):
        return False
    with oauth_lock:
        entry = oauth_load()["access"].get(_hash(header[len("Bearer "):]))
    return bool(entry) and entry["exp"] > time.time()


def parse_form(raw: bytes) -> dict:
    text = raw.decode(errors="replace")
    if text.lstrip().startswith("{"):
        try:
            obj = json.loads(text)
            return {k: str(v) for k, v in obj.items()} if isinstance(obj, dict) else {}
        except ValueError:
            return {}
    return dict(urllib.parse.parse_qsl(text))


def oauth_route(method: str, path: str, query: str, raw: bytes, auth: str):
    """Returns (status, content type, body bytes, extra headers), or None if not an OAuth path."""
    js = "application/json; charset=utf-8"
    html_type = "text/html; charset=utf-8"
    page_headers = {"Cache-Control": "no-store", "X-Frame-Options": "DENY"}
    def as_json(code, payload, headers=None):
        return code, js, json.dumps(payload).encode(), {"Cache-Control": "no-store", **(headers or {})}

    if path.startswith("/.well-known/oauth-protected-resource") and method == "GET":
        return as_json(200, {"resource": PUBLIC_URL + "/mcp", "authorization_servers": [PUBLIC_URL],
                             "bearer_methods_supported": ["header"], "scopes_supported": [SCOPE]})
    if path.startswith("/.well-known/oauth-authorization-server") and method == "GET":
        return as_json(200, oauth_metadata())
    if path.startswith("/.well-known/openid-configuration") and method == "GET":
        return as_json(200, oauth_metadata())
    if path == "/mcp" and method == "GET":
        if oauth_access_ok(auth):
            return as_json(405, {"error": "use POST"})
        return as_json(401, {"error": "unauthorized"},
                       {"WWW-Authenticate": f'Bearer resource_metadata="{RESOURCE_META}"'})
    if path == "/register" and method == "POST":
        try:
            body = json.loads(raw)
        except ValueError:
            body = parse_form(raw)
        return as_json(*oauth_register(body if isinstance(body, dict) else {}))
    if path == "/token" and method == "POST":
        return as_json(*oauth_token(parse_form(raw)))
    if path == "/authorize" and method == "GET":
        params, who, err = authorize_params(dict(urllib.parse.parse_qsl(query)))
        if err:
            return 400, html_type, message_page(err), page_headers
        return 200, html_type, login_page(params, who), page_headers
    if path == "/authorize" and method == "POST":
        form = parse_form(raw)
        params, who, err = authorize_params(form)
        if err:
            return 400, html_type, message_page(err), page_headers
        now = time.time()
        login_fails[:] = [t for t in login_fails if now - t < LOGIN_WINDOW]
        if len(login_fails) >= MAX_LOGIN_FAILS:
            return 429, html_type, login_page(params, who, "Too many wrong tries. Wait 10 minutes."), page_headers
        if not token_ok("", form.get("password", "")):
            login_fails.append(now)
            return 401, html_type, login_page(params, who, "Wrong password."), page_headers
        for k in [k for k, v in auth_codes.items() if v["exp"] < now]:
            del auth_codes[k]
        code = secrets.token_urlsafe(32)
        auth_codes[code] = {**params, "exp": now + CODE_TTL}
        back = {"code": code}
        if params["state"]:
            back["state"] = params["state"]
        sep = "&" if "?" in params["redirect_uri"] else "?"
        return 302, html_type, b"", {**page_headers,
                                     "Location": params["redirect_uri"] + sep + urllib.parse.urlencode(back)}
    return None


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "claude-voice-bridge"

    def _send_raw(self, code: int, ctype: str, body: bytes, headers: dict | None = None) -> None:
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Expose-Headers", "WWW-Authenticate")
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def _send(self, code: int, payload) -> None:
        body = json.dumps(payload, ensure_ascii=False, indent=1).encode()
        self._send_raw(code, "application/json; charset=utf-8", body)

    def do_OPTIONS(self) -> None:
        self.send_response(204)
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Headers",
                         "Authorization, Content-Type, Mcp-Session-Id, Mcp-Protocol-Version")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_GET(self) -> None:
        path = self.path.split("?", 1)[0].rstrip("/") or "/"
        routed = oauth_route("GET", path, self.path.partition("?")[2], b"",
                             self.headers.get("Authorization", ""))
        if routed:
            self._send_raw(*routed)
        elif path == "/robots.txt":
            self._send_raw(200, "text/plain; charset=utf-8", b"User-agent: *\nDisallow: /\n")
        elif path == "/":
            self._send(200, {"name": "Claude Voice Bridge", "version": VERSION, "mcp": PUBLIC_URL + "/mcp"})
        else:
            self._send(404, {"error": "no such endpoint", "try": "the MCP at /mcp"})

    def do_POST(self) -> None:
        # Read the body before any reply. A proxy reuses the connection, so an
        # unread body would be taken as the start of the next request.
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            length = -1
        if length < 0 or length > MAX_BODY:
            self.close_connection = True
            self._send(400, {"error": f"body must be at most {MAX_BODY} bytes of JSON"})
            return
        raw = self.rfile.read(length)

        path = self.path.split("?", 1)[0].rstrip("/")
        routed = oauth_route("POST", path, "", raw, self.headers.get("Authorization", ""))
        if routed:
            self._send_raw(*routed)
            return
        if path != "/mcp":
            self._send(404, {"error": "no such endpoint", "try": "the MCP at /mcp"})
            return
        if not oauth_access_ok(self.headers.get("Authorization", "")):
            self._send_raw(401, "application/json; charset=utf-8", b'{"error": "unauthorized"}',
                           {"WWW-Authenticate": f'Bearer resource_metadata="{RESOURCE_META}"'})
            return
        try:
            msg = json.loads(raw)
        except ValueError:
            self._send(400, {"error": "body is not JSON"})
            return
        if isinstance(msg, list):
            out = [r for r in map(mcp_handle, msg) if r] or None
        else:
            out = mcp_handle(msg)
        if out is None:
            self.send_response(202)
            self.send_header("Content-Length", "0")
            self.end_headers()
        else:
            self._send(200, out)

    def log_message(self, fmt, *args):
        print(f"{self.address_string()} {fmt % args}", flush=True)


def main() -> None:
    if not password():
        print(f"warning: no password set (BRIDGE_PASSWORD or {TOKEN_FILE}); nobody can log in", flush=True)
    print(f"Claude Voice Bridge {VERSION} on {HOST}:{PORT}, public address {PUBLIC_URL}", flush=True)
    ThreadingHTTPServer((HOST, PORT), Handler).serve_forever()


if __name__ == "__main__":
    main()
