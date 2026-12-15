"""Server settings. Everything comes from environment variables; install.sh writes them to
/etc/claude-voice-bridge/bridge.env, which systemd loads.

BRIDGE_DATA        server state: the password file and the OAuth logins
BRIDGE_PUBLIC_URL  the public HTTPS address of this server, without a trailing slash
BRIDGE_HOST, BRIDGE_PORT  where the HTTP server listens (Caddy proxies to it)
BRIDGE_PASSWORD    optional: the login password. Without it, the server reads BRIDGE_DATA/password.
BRIDGE_REDIRECT_HOSTS  comma-separated hosts that may receive the OAuth redirect (default: Claude's)
"""
import os
from pathlib import Path

APP = Path(__file__).resolve().parent
DATA = Path(os.environ.get("BRIDGE_DATA", "/var/lib/claude-voice-bridge"))
PUBLIC_URL = os.environ.get("BRIDGE_PUBLIC_URL", "http://localhost:8787").rstrip("/")
HOST = os.environ.get("BRIDGE_HOST", "127.0.0.1")
PORT = int(os.environ.get("BRIDGE_PORT", "8787"))
REDIRECT_HOSTS = {h.strip().lower() for h in
                  os.environ.get("BRIDGE_REDIRECT_HOSTS", "claude.ai,claude.com").split(",") if h.strip()}
# Names of the environment variables that hold secrets. Their values never leave a tool.
SECRET_NAMES = ("BRIDGE_PASSWORD",)


def secret(name: str) -> str:
    return os.environ.get(name, "").strip()
