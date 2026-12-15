#!/usr/bin/env bash
# Remove Walkie. Keeps herdr-core, Claude Code, Caddy and your projects.
#
#   sudo bash uninstall.sh            # remove the service, the app and the SSH link
#   sudo bash uninstall.sh --purge    # also delete the password, the OAuth logins and the service user
set -euo pipefail

PREFIX=/opt/walkie
DATA=/var/lib/walkie
ETC=/etc/walkie
SVC_USER=walkie
UNIT=/etc/systemd/system/walkie.service
CADDY_SITE=/etc/caddy/conf.d/walkie.caddy
KEY_COMMENT=walkie
PURGE=0
[ "${1:-}" = "--purge" ] && PURGE=1
[ "$(id -u)" = 0 ] || { echo "run it as root, with sudo" >&2; exit 1; }

# Take the gate's key out of every user's authorized_keys.
target="$(sed -n 's/^WALKIE_TERM_TARGET=\(.*\)@.*/\1/p' "$ETC/walkie.env" 2>/dev/null || true)"
if [ -n "$target" ] && id "$target" >/dev/null 2>&1; then
  auth="$(getent passwd "$target" | cut -d: -f6)/.ssh/authorized_keys"
  if [ -f "$auth" ]; then
    grep -v " $KEY_COMMENT\$" "$auth" > "$auth.new" || true
    chown "$target:" "$auth.new"; chmod 600 "$auth.new"; mv "$auth.new" "$auth"
    echo "removed the Walkie key from $auth"
  fi
fi

systemctl disable --now walkie 2>/dev/null || true
rm -f "$UNIT"
systemctl daemon-reload
rm -rf "$PREFIX" "$ETC"
if [ -f "$CADDY_SITE" ]; then
  rm -f "$CADDY_SITE"
  systemctl reload caddy 2>/dev/null || true
fi
if [ "$PURGE" = 1 ]; then
  rm -rf "$DATA"
  userdel "$SVC_USER" 2>/dev/null || true
  echo "deleted $DATA and the user $SVC_USER"
else
  echo "kept $DATA (password and logins); run with --purge to delete it"
fi
echo "Walkie is removed. Remove the connector in claude.ai too (Settings > Connectors)."
