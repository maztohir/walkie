#!/usr/bin/env bash
# Claude Voice Bridge installer, for Ubuntu and Debian servers. Safe to run again (that is also how you update).
#
#   curl -fsSL https://raw.githubusercontent.com/YOUR_GITHUB_USER/claude-voice-bridge/main/install.sh \
#     | sudo bash -s -- --user alice --domain bridge.example.com
#
# Options:
#   --user NAME       the Linux user who owns your projects and runs Claude Code (default: the user who ran sudo)
#   --domain NAME     the public host name for HTTPS. Point its DNS A record at this server first.
#                     Leave it out to use <your-ip>.sslip.io, a free name that needs no DNS setup.
#   --roots A,B       folders in the user's home that Claude Code may open in (default: Projects)
#   --port N          local port of the server (default: 8787)
#   --no-caddy        don't install or configure Caddy; use your own HTTPS proxy. Needs --url.
#   --url URL         the public https:// address, when you use --no-caddy
#   --no-claude       don't install Claude Code for the user if it is missing
#
# What it does: installs herdr-core (the terminals) and Claude Code for the user, copies the server to
# /opt/claude-voice-bridge, runs it as the system user claude-bridge under systemd, links the two with an
# SSH key that may only run the terminal gate, and puts Caddy (automatic HTTPS) in front.
set -euo pipefail

REPO_URL="${BRIDGE_REPO_URL:-https://github.com/YOUR_GITHUB_USER/claude-voice-bridge.git}"
PREFIX=/opt/claude-voice-bridge
DATA=/var/lib/claude-voice-bridge
ETC=/etc/claude-voice-bridge
SVC_USER=claude-bridge
UNIT=/etc/systemd/system/claude-voice-bridge.service
CADDY_SITE=/etc/caddy/conf.d/claude-voice-bridge.caddy
KEY_COMMENT=claude-voice-bridge

WS_USER="${SUDO_USER:-}"
DOMAIN=""
ROOTS="Projects"
PORT=8787
USE_CADDY=1
PUBLIC_URL=""
INSTALL_CLAUDE=1

say()  { printf '\n\033[1m==> %s\033[0m\n' "$*"; }
warn() { printf '\033[33mwarning:\033[0m %s\n' "$*" >&2; }
die()  { printf '\033[31merror:\033[0m %s\n' "$*" >&2; exit 1; }

while [ $# -gt 0 ]; do
  case "$1" in
    --user) WS_USER="${2:?}"; shift 2 ;;
    --domain) DOMAIN="${2:?}"; shift 2 ;;
    --roots) ROOTS="${2:?}"; shift 2 ;;
    --port) PORT="${2:?}"; shift 2 ;;
    --no-caddy) USE_CADDY=0; shift ;;
    --url) PUBLIC_URL="${2:?}"; shift 2 ;;
    --no-claude) INSTALL_CLAUDE=0; shift ;;
    -h|--help) sed -n '2,20p' "$0" 2>/dev/null || true; exit 0 ;;
    *) die "unknown option $1 (see --help)" ;;
  esac
done

# --- checks ------------------------------------------------------------------------------------
[ "$(id -u)" = 0 ] || die "run it as root, with sudo"
command -v apt-get >/dev/null || die "this installer supports Ubuntu and Debian (apt-get) only"
[ -n "$WS_USER" ] || die "say which user owns your projects: --user NAME"
[ "$WS_USER" != root ] || die "use a normal user for Claude Code, not root (--user NAME)"
id "$WS_USER" >/dev/null 2>&1 || die "no such user: $WS_USER (create it first: adduser $WS_USER)"
WS_HOME="$(getent passwd "$WS_USER" | cut -d: -f6)"
[ -d "$WS_HOME" ] || die "the home folder of $WS_USER ($WS_HOME) does not exist"
[[ "$PORT" =~ ^[0-9]+$ ]] || die "--port must be a number"
[[ "$ROOTS" =~ ^[A-Za-z0-9._/,-]+$ ]] || die "--roots must be folder names separated by commas, e.g. Projects,Work"
case ",$ROOTS," in *",/"*|*".."*) die "--roots are folders inside the home folder, like Projects" ;; esac
if [ "$USE_CADDY" = 0 ]; then
  [[ "$PUBLIC_URL" =~ ^https://[A-Za-z0-9.-]+(:[0-9]+)?$ ]] || die "--no-caddy needs --url https://your.host (no path)"
fi
if [ -n "$DOMAIN" ]; then
  [[ "$DOMAIN" =~ ^[A-Za-z0-9]([A-Za-z0-9-]*[A-Za-z0-9])?(\.[A-Za-z0-9]([A-Za-z0-9-]*[A-Za-z0-9])?)+$ ]] \
    || die "--domain must be a host name like bridge.example.com"
fi
as_user() { sudo -u "$WS_USER" -H "$@"; }

# --- packages ------------------------------------------------------------------------------------
say "Installing packages"
export DEBIAN_FRONTEND=noninteractive
apt-get update -qq
apt-get install -y -qq python3 openssh-server openssh-client curl git ca-certificates sudo >/dev/null
python3 -c 'import sys; sys.exit(sys.version_info < (3, 10))' || die "Python 3.10 or newer is needed"
PYTHON="$(command -v python3)"
systemctl enable --now ssh >/dev/null 2>&1 || systemctl enable --now sshd >/dev/null 2>&1 \
  || warn "could not start the SSH server; the bridge reaches the terminals through it"
[ -f /etc/ssh/ssh_host_ed25519_key.pub ] || ssh-keygen -A >/dev/null

# --- the source --------------------------------------------------------------------------------
SRC="$(cd "$(dirname "${BASH_SOURCE[0]:-$0}")" 2>/dev/null && pwd || true)"
if [ -z "$SRC" ] || [ ! -f "$SRC/app/server.py" ]; then
  say "Downloading Claude Voice Bridge"
  SRC="$(mktemp -d)"
  trap 'rm -rf "$SRC"' EXIT
  git clone -q --depth 1 "$REPO_URL" "$SRC"
fi

# --- the workspace user: herdr-core, Claude Code, folders ------------------------------------------
say "Setting up $WS_USER: terminals (herdr-core) and Claude Code"
if ! as_user test -x "$WS_HOME/.local/bin/hc"; then
  as_user bash -c 'curl -fsSL https://releases.herdr.dev/core/install.sh | sh'
fi
as_user test -x "$WS_HOME/.local/bin/hc" || die "herdr-core did not install to $WS_HOME/.local/bin/hc"
# Keep the user's services (the herdr-core server, so the terminals) running after they log out.
loginctl enable-linger "$WS_USER" 2>/dev/null || warn "could not enable linger for $WS_USER; terminals may stop when they log out"

claude_path() { as_user bash -lc 'command -v claude || ls "$HOME/.local/bin/claude" 2>/dev/null' 2>/dev/null | head -1; }
if [ -z "$(claude_path)" ]; then
  if [ "$INSTALL_CLAUDE" = 1 ]; then
    as_user bash -c 'curl -fsSL https://claude.ai/install.sh | bash'
  else
    warn "Claude Code is not installed for $WS_USER; install it before you use the bridge"
  fi
fi
IFS=',' read -r -a ROOT_LIST <<< "$ROOTS"
for r in "${ROOT_LIST[@]}"; do as_user mkdir -p "$WS_HOME/$r"; done

# --- the server ------------------------------------------------------------------------------------
say "Installing the server in $PREFIX"
rm -rf "$PREFIX.new"
mkdir -p "$PREFIX.new"
cp -r "$SRC/app" "$PREFIX.new/app"
find "$PREFIX.new" -name __pycache__ -prune -exec rm -rf {} +
chown -R root:root "$PREFIX.new"
chmod -R a+rX,go-w "$PREFIX.new"
rm -rf "$PREFIX.old"
[ -d "$PREFIX" ] && mv "$PREFIX" "$PREFIX.old"
mv "$PREFIX.new" "$PREFIX"
rm -rf "$PREFIX.old"
GATE="$PREFIX/app/bin/term_gate.py"

if ! id "$SVC_USER" >/dev/null 2>&1; then
  useradd --system --home-dir "$DATA" --shell /usr/sbin/nologin "$SVC_USER"
fi
install -d -m 700 -o "$SVC_USER" -g "$SVC_USER" "$DATA" "$DATA/ssh"

NEW_PASSWORD=0
if [ ! -s "$DATA/password" ]; then
  (umask 077; "$PYTHON" -c 'import secrets; print(secrets.token_urlsafe(18))' > "$DATA/password")
  NEW_PASSWORD=1
fi
chown "$SVC_USER:$SVC_USER" "$DATA/password"
chmod 600 "$DATA/password"

# --- the SSH link: the server's key may run only the gate, as the workspace user -------------------------
say "Linking the server to $WS_USER's terminals"
KEY="$DATA/ssh/gate_ed25519"
if [ ! -f "$KEY" ]; then
  sudo -u "$SVC_USER" ssh-keygen -q -t ed25519 -N "" -C "$KEY_COMMENT" -f "$KEY"
fi
PUB="$(awk '{print $1, $2}' "$KEY.pub")"
HOSTKEY="$(awk '{print $1, $2}' /etc/ssh/ssh_host_ed25519_key.pub)"
echo "localhost $HOSTKEY" > "$DATA/ssh/known_hosts"
chown "$SVC_USER:$SVC_USER" "$DATA/ssh/known_hosts"

AUTH="$WS_HOME/.ssh/authorized_keys"
LINE="restrict,command=\"$PYTHON $GATE --roots $ROOTS\" $PUB $KEY_COMMENT"
as_user bash -c 'mkdir -p ~/.ssh && chmod 700 ~/.ssh && touch ~/.ssh/authorized_keys && chmod 600 ~/.ssh/authorized_keys'
{ grep -v " $KEY_COMMENT\$" "$AUTH" || true; printf '%s\n' "$LINE"; } > "$AUTH.new"
chown "$WS_USER:" "$AUTH.new"
chmod 600 "$AUTH.new"
mv "$AUTH.new" "$AUTH"

# --- HTTPS -------------------------------------------------------------------------------------------------
if [ "$USE_CADDY" = 1 ]; then
  if [ -z "$DOMAIN" ]; then
    IP="$(curl -4 -fsS --max-time 10 https://api.ipify.org || true)"
    [[ "$IP" =~ ^[0-9]+\.[0-9]+\.[0-9]+\.[0-9]+$ ]] || die "could not find this server's public IP; pass --domain"
    DOMAIN="${IP//./-}.sslip.io"
    echo "No --domain given, so the bridge uses $DOMAIN (sslip.io points it at $IP)."
  fi
  PUBLIC_URL="https://$DOMAIN"
fi

say "Starting the service"
install -d -m 755 "$ETC"
cat > "$ETC/bridge.env" <<EOF
# Written by install.sh. Run install.sh again to change these.
BRIDGE_PUBLIC_URL=$PUBLIC_URL
BRIDGE_HOST=127.0.0.1
BRIDGE_PORT=$PORT
BRIDGE_DATA=$DATA
BRIDGE_TERM_TARGET=$WS_USER@localhost
BRIDGE_TERM_KEY=$KEY
BRIDGE_TERM_KNOWN_HOSTS=$DATA/ssh/known_hosts
EOF
chmod 644 "$ETC/bridge.env"

cat > "$UNIT" <<EOF
[Unit]
Description=Claude Voice Bridge (MCP server for Claude Code terminals)
After=network-online.target ssh.service
Wants=network-online.target

[Service]
User=$SVC_USER
Group=$SVC_USER
EnvironmentFile=$ETC/bridge.env
ExecStart=$PYTHON $PREFIX/app/server.py
Restart=on-failure
RestartSec=3
UMask=0077
NoNewPrivileges=yes
ProtectSystem=strict
ProtectHome=yes
PrivateTmp=yes
ReadWritePaths=$DATA

[Install]
WantedBy=multi-user.target
EOF
systemctl daemon-reload
systemctl enable claude-voice-bridge >/dev/null 2>&1
systemctl restart claude-voice-bridge

if [ "$USE_CADDY" = 1 ]; then
  say "Setting up Caddy for https://$DOMAIN"
  if ! command -v caddy >/dev/null; then
    apt-get install -y -qq debian-keyring debian-archive-keyring apt-transport-https gnupg >/dev/null
    curl -1sLf https://dl.cloudsmith.io/public/caddy/stable/gpg.key \
      | gpg --batch --yes --dearmor -o /usr/share/keyrings/caddy-stable-archive-keyring.gpg
    curl -1sLf https://dl.cloudsmith.io/public/caddy/stable/debian.deb.txt > /etc/apt/sources.list.d/caddy-stable.list
    apt-get update -qq
    apt-get install -y -qq caddy >/dev/null
  fi
  mkdir -p /etc/caddy/conf.d
  cat > "$CADDY_SITE" <<EOF
# Claude Voice Bridge, written by install.sh
$DOMAIN {
	reverse_proxy 127.0.0.1:$PORT
}
EOF
  touch /etc/caddy/Caddyfile
  grep -q '^import /etc/caddy/conf.d/\*.caddy' /etc/caddy/Caddyfile \
    || printf '\nimport /etc/caddy/conf.d/*.caddy\n' >> /etc/caddy/Caddyfile
  caddy validate --config /etc/caddy/Caddyfile --adapter caddyfile >/dev/null 2>&1 \
    || die "the Caddy configuration is not valid: run caddy validate --config /etc/caddy/Caddyfile"
  systemctl enable caddy >/dev/null 2>&1
  systemctl reload caddy 2>/dev/null || systemctl restart caddy
  if command -v ufw >/dev/null && ufw status 2>/dev/null | grep -q "Status: active"; then
    ufw allow 80/tcp >/dev/null && ufw allow 443/tcp >/dev/null
  fi
fi

# --- checks ---------------------------------------------------------------------------------------------
say "Checking"
ok=1
for _ in $(seq 1 20); do
  curl -fsS -o /dev/null "http://127.0.0.1:$PORT/" && break
  sleep 0.5
done
if curl -fsS -o /dev/null "http://127.0.0.1:$PORT/"; then
  echo "  server:   running on 127.0.0.1:$PORT"
else
  ok=0; warn "the server does not answer; see: journalctl -u claude-voice-bridge -n 50"
fi

CHECK="$(echo '{"op":"check"}' | sudo -u "$SVC_USER" ssh -i "$KEY" -o BatchMode=yes -o IdentitiesOnly=yes \
  -o UserKnownHostsFile="$DATA/ssh/known_hosts" -o StrictHostKeyChecking=yes -o ConnectTimeout=10 \
  "$WS_USER@localhost" 2>&1 | tail -1 || true)"
if printf '%s' "$CHECK" | "$PYTHON" -c 'import json,sys; sys.exit(0 if json.load(sys.stdin).get("ok") else 1)' 2>/dev/null; then
  echo "  gate:     $WS_USER@localhost answers"
  printf '%s' "$CHECK" | "$PYTHON" -c '
import json, sys
d = json.load(sys.stdin)
print("  hc:      ", d["hc"] or "MISSING")
print("  claude:  ", d["claude"] or "MISSING")
print("  roots:   ", ", ".join("~/" + r for r in d["roots"]), "(%d workspaces)" % d["workspaces"])
'
else
  ok=0; warn "the SSH link to $WS_USER does not work: $CHECK"
  warn "check that sshd allows key logins for $WS_USER (AllowUsers, PubkeyAuthentication)"
fi

if [ "$USE_CADDY" = 1 ]; then
  https_ok=0
  for _ in $(seq 1 30); do
    if curl -fsS -o /dev/null --max-time 10 "$PUBLIC_URL/"; then https_ok=1; break; fi
    sleep 2
  done
  if [ "$https_ok" = 1 ]; then
    echo "  https:    $PUBLIC_URL answers"
  else
    ok=0; warn "$PUBLIC_URL does not answer yet. Check that DNS points at this server and that ports 80 and 443 are open in your cloud firewall. Logs: journalctl -u caddy -n 50"
  fi
fi

PW="$(cat "$DATA/password")"
cat <<EOF

$( [ "$ok" = 1 ] && echo "Done. Claude Voice Bridge is running." || echo "Installed, with the warnings above." )

  Connector URL:  $PUBLIC_URL/mcp
  Password:       $PW $( [ "$NEW_PASSWORD" = 1 ] && echo "(new)" || echo "(unchanged)" )

Next steps:
  1. Log in to Claude Code once as $WS_USER, if you have not yet:
       sudo -iu $WS_USER claude
     Finish the login, then type /exit.
  2. In claude.ai: Settings > Connectors > Add custom connector.
     Paste the connector URL, click Add, then Connect, and enter the password.
  3. Put your projects in ~$WS_USER/${ROOT_LIST[0]}/ (one folder each).

Show the password again:  sudo cat $DATA/password
Logs:                     journalctl -u claude-voice-bridge -f
EOF
