"""Server settings. Everything comes from environment variables; install.sh writes them to
/etc/walkie/walkie.env, which systemd loads.

WALKIE_DATA        server state: the password file and the OAuth logins
WALKIE_PUBLIC_URL  the public HTTPS address of this server, without a trailing slash
WALKIE_HOST, WALKIE_PORT  where the HTTP server listens (Caddy proxies to it)
WALKIE_PASSWORD    optional: the login password. Without it, the server reads WALKIE_DATA/password.
WALKIE_REDIRECT_HOSTS  comma-separated hosts that may receive the OAuth redirect (default: Claude's)
"""
import os
from pathlib import Path

APP = Path(__file__).resolve().parent
DATA = Path(os.environ.get("WALKIE_DATA", "/var/lib/walkie"))
PUBLIC_URL = os.environ.get("WALKIE_PUBLIC_URL", "http://localhost:8787").rstrip("/")
HOST = os.environ.get("WALKIE_HOST", "127.0.0.1")
PORT = int(os.environ.get("WALKIE_PORT", "8787"))
REDIRECT_HOSTS = {h.strip().lower() for h in
                  os.environ.get("WALKIE_REDIRECT_HOSTS", "claude.ai,claude.com").split(",") if h.strip()}
# Names of the environment variables that hold secrets. Their values never leave a tool.
SECRET_NAMES = ("WALKIE_PASSWORD",)


def secret(name: str) -> str:
    return os.environ.get(name, "").strip()
