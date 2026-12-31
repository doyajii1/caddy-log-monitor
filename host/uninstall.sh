#!/usr/bin/env bash
# Reverses host/install.sh. Run as root on the Pi:
#   sudo ./uninstall.sh            # restores the original Caddyfile and reloads
#   sudo ./uninstall.sh --purge    # also deletes /etc/caddy/blocklist
#
# Restores /etc/caddy/backups/Caddyfile.original, the Caddyfile as it was before the first
# install. Log files, the groups, and the Caddy binary are left alone.
set -euo pipefail

CADDYFILE=/etc/caddy/Caddyfile
BLOCK_DIR=/etc/caddy/blocklist
BACKUP_DIR=/etc/caddy/backups
ORIGINAL="$BACKUP_DIR/Caddyfile.original"
APPLIED="$BACKUP_DIR/Caddyfile.applied"
APPLY_BIN=/usr/local/sbin/caddy-blocklist-apply
PURGE=0
[ "${1:-}" = "--purge" ] && PURGE=1

die() { echo "uninstall: $*" >&2; exit 1; }
say() { echo "==> $*"; }

[ "$(id -u)" -eq 0 ] || die "run as root: sudo $0"

systemctl disable --now caddy-blocklist.path 2>/dev/null || true
systemctl stop caddy-blocklist.service 2>/dev/null || true
rm -f /etc/systemd/system/caddy-blocklist.path /etc/systemd/system/caddy-blocklist.service "$APPLY_BIN"
systemctl daemon-reload
say "Blocklist units removed"

[ -f "$ORIGINAL" ] || die "no original Caddyfile at $ORIGINAL; remove the clm-managed lines by hand (grep -n 'clm-managed' $CADDYFILE)"

CANDIDATE="$(mktemp /tmp/Caddyfile.restore.XXXXXX)"
trap 'rm -f "$CANDIDATE"' EXIT
cp "$ORIGINAL" "$CANDIDATE"
HOME=/etc/caddy /usr/bin/caddy validate --config "$CANDIDATE" \
    || die "original Caddyfile does not validate; left the current Caddyfile unchanged"

if [ -f "$APPLIED" ] && ! diff -q "$APPLIED" "$CADDYFILE" >/dev/null 2>&1; then
    echo "warning: $CADDYFILE was edited after the last install. Restoring the original discards those edits." >&2
    echo "         Edited copy is kept at $BACKUP_DIR/Caddyfile.edited-at-uninstall" >&2
    cp -a "$CADDYFILE" "$BACKUP_DIR/Caddyfile.edited-at-uninstall"
fi

cat "$CANDIDATE" > "$CADDYFILE"
systemctl reload caddy
say "Caddyfile restored from $ORIGINAL and reloaded"

if [ "$PURGE" -eq 1 ]; then
    rm -rf "$BLOCK_DIR"
    say "Deleted $BLOCK_DIR"
else
    say "Kept $BLOCK_DIR (use --purge to delete it)"
fi
echo "The app can keep running, but without the Caddy import its blocks have no effect."
