#!/usr/bin/env bash
# Host install for caddy-log-monitor. Run on the Pi, as root, from the host/ directory:
#   sudo ./install.sh                          # pick sites, shows the Caddyfile diff, asks before applying
#   sudo ./install.sh --sites ha.example.org,jelly.example.org --yes
#                                              # non-interactive: exactly these sites, no prompts
#   sudo ./install.sh --yes                    # no prompts: keep the sites already monitored
#
# Safe to re-run. Re-running lets you select or deselect sites. Nothing Caddy reads changes
# until the diff has been approved and the candidate has passed `caddy validate`.
#
# Backups in /etc/caddy/backups:
#   Caddyfile.original   the first Caddyfile seen by this installer. Never overwritten.
#                        uninstall.sh restores it.
#   Caddyfile.<time>.bak a copy taken before every run (safety copy only).
#   Caddyfile.applied    the Caddyfile this installer last wrote (uninstall warns if it changed since).
set -euo pipefail

CADDYFILE=/etc/caddy/Caddyfile
BLOCK_DIR=/etc/caddy/blocklist
LOG_DIR=/var/log/caddy
BACKUP_DIR=/etc/caddy/backups
UNIT_DIR=/etc/systemd/system
APPLY_BIN=/usr/local/sbin/caddy-blocklist-apply
HERE="$(cd "$(dirname "$0")" && pwd)"
ORIGINAL="$BACKUP_DIR/Caddyfile.original"
APPLIED="$BACKUP_DIR/Caddyfile.applied"

ASSUME_YES=0
SITES_GIVEN=0
SITES_ARG=""

die() { echo "install: $*" >&2; exit 1; }
say() { echo "==> $*"; }

while [ $# -gt 0 ]; do
    case "$1" in
        --yes) ASSUME_YES=1 ;;
        --sites) SITES_GIVEN=1; shift; SITES_ARG="${1:-}" ;;
        --sites=*) SITES_GIVEN=1; SITES_ARG="${1#--sites=}" ;;
        -h|--help) sed -n '2,12p' "$0"; exit 0 ;;
        *) die "unknown option: $1" ;;
    esac
    shift
done

[ "$(id -u)" -eq 0 ] || die "run as root: sudo $0"
say "Architecture: $(uname -m)"
[ -x /usr/bin/caddy ] || die "/usr/bin/caddy not found (this setup expects the custom build there)"
command -v python3 >/dev/null || die "python3 is required"
systemctl is-active --quiet caddy || echo "warning: caddy.service is not active" >&2

CADDY_USER="$(systemctl show -p User --value caddy 2>/dev/null || true)"
[ -n "$CADDY_USER" ] || CADDY_USER=root

# ---- 1. Groups: read access to logs, write access to the blocklist directory ----
getent group caddylog >/dev/null || groupadd --system caddylog
getent group caddyblock >/dev/null || groupadd --system caddyblock
say "Groups: caddylog=$(getent group caddylog | cut -d: -f3)  caddyblock=$(getent group caddyblock | cut -d: -f3)"

# ---- 2. Backups of the Caddyfile (before anything else changes) ----
mkdir -p "$BACKUP_DIR"
if [ ! -e "$ORIGINAL" ]; then
    first_bak="$(ls -1tr "$BACKUP_DIR"/Caddyfile.*.bak 2>/dev/null | head -n 1 || true)"
    if [ -n "$first_bak" ]; then
        # An earlier installer run already happened, so the oldest backup is the pristine one.
        cp -a "$first_bak" "$ORIGINAL"
        say "Saved $ORIGINAL from the oldest existing backup ($first_bak)"
    else
        cp -a "$CADDYFILE" "$ORIGINAL"
        say "Saved original Caddyfile to $ORIGINAL (kept for uninstall)"
    fi
fi
BACKUP="$BACKUP_DIR/Caddyfile.$(date +%Y%m%d-%H%M%S).bak"
cp -a "$CADDYFILE" "$BACKUP"
say "Caddyfile safety copy: $BACKUP"

# ---- 3. Log directory: setgid so Caddy's new files inherit group caddylog ----
mkdir -p "$LOG_DIR"
chown "$CADDY_USER":caddylog "$LOG_DIR"
chmod 2750 "$LOG_DIR"
for f in "$LOG_DIR"/*.log; do
    [ -e "$f" ] || continue
    chgrp caddylog "$f"
    chmod 0640 "$f"
done

# ---- 4. Blocklist directory and placeholder file ----
mkdir -p "$BLOCK_DIR"
chown root:caddyblock "$BLOCK_DIR"
chmod 2775 "$BLOCK_DIR"

placeholder() {
    printf '(blocklist) {\n    @blocked client_ip 192.0.2.1\n    abort @blocked\n}\n'
}

if [ ! -e "$BLOCK_DIR/blocked.caddy" ]; then
    tmp="$(mktemp "$BLOCK_DIR/.blocked.XXXXXX")"
    placeholder > "$tmp"
    chmod 0644 "$tmp"
    chgrp caddyblock "$tmp"
    mv -f "$tmp" "$BLOCK_DIR/blocked.caddy"
    say "Created $BLOCK_DIR/blocked.caddy with the placeholder only"
fi

# ---- 5. Choose the sites to monitor ----
SITE_LIST="$(python3 "$HERE/caddy_patch.py" list "$CADDYFILE")" \
    || die "could not read the site blocks in $CADDYFILE (your backup is $BACKUP)"
[ -n "$SITE_LIST" ] || die "no site blocks found in $CADDYFILE"

HOSTS=(); MANAGED=(); OWN=()
while IFS=$'\t' read -r h m o; do
    HOSTS+=("$h"); MANAGED+=("$m"); OWN+=("$o")
done <<< "$SITE_LIST"

SELECTED=()
if [ "$SITES_GIVEN" -eq 1 ]; then
    IFS=',' read -r -a SELECTED <<< "$SITES_ARG"
elif [ "$ASSUME_YES" -eq 0 ] && [ -t 0 ]; then
    echo
    echo "Site blocks in $CADDYFILE  ([x] = monitored now):"
    for i in "${!HOSTS[@]}"; do
        mark=" "; [ "${MANAGED[$i]}" = 1 ] && mark="x"
        note=""; [ "${OWN[$i]}" = 1 ] && note="  (already logs elsewhere; its log block is kept)"
        printf '  %2d) [%s] %s%s\n' "$((i + 1))" "$mark" "${HOSTS[$i]}" "$note"
    done
    read -r -p "Numbers to monitor, separated by spaces (or 'none'; Enter keeps the [x] ones): " answer
    if [ -z "$answer" ]; then
        for i in "${!HOSTS[@]}"; do
            [ "${MANAGED[$i]}" = 1 ] && SELECTED+=("${HOSTS[$i]}")
        done
    elif [ "$answer" != "none" ]; then
        for tok in $answer; do
            case "$tok" in
                ''|*[!0-9]*) die "not a number: $tok" ;;
            esac
            [ "$tok" -ge 1 ] && [ "$tok" -le "${#HOSTS[@]}" ] || die "no site number $tok"
            SELECTED+=("${HOSTS[$((tok - 1))]}")
        done
    fi
else
    # Non-interactive without --sites: keep whatever is monitored now.
    for i in "${!HOSTS[@]}"; do
        [ "${MANAGED[$i]}" = 1 ] && SELECTED+=("${HOSTS[$i]}")
    done
    if [ "${#SELECTED[@]}" -eq 0 ]; then
        die "no sites selected; pass --sites host1,host2 (see: caddy_patch.py list $CADDYFILE)"
    fi
fi

echo "Monitoring: ${SELECTED[*]:-(none)}"
echo "Not monitored: unselected sites are left exactly as they were before this installer."

# ---- 6. Candidate Caddyfile: generate, show diff, validate ----
CANDIDATE="$(mktemp /tmp/Caddyfile.candidate.XXXXXX)"
trap 'rm -f "$CANDIDATE"' EXIT
if ! python3 "$HERE/caddy_patch.py" apply "$CADDYFILE" "$CANDIDATE" ${SELECTED[@]+"${SELECTED[@]}"}; then
    die "could not patch the Caddyfile automatically; edit it by hand as described in README.md (your backup is $BACKUP)"
fi

echo
say "Proposed changes to $CADDYFILE (backup: $BACKUP):"
if diff -u "$CADDYFILE" "$CANDIDATE"; then
    say "No changes needed to the Caddyfile."
fi
echo

HOME=/etc/caddy /usr/bin/caddy validate --config "$CANDIDATE" \
    || die "candidate Caddyfile failed validation; nothing was changed (backup: $BACKUP)"
say "Candidate passes caddy validate."

if ! diff -q "$CADDYFILE" "$CANDIDATE" >/dev/null; then
    if [ "$ASSUME_YES" -ne 1 ]; then
        if [ ! -t 0 ]; then
            die "no terminal to confirm; re-run with --yes after reviewing the diff"
        fi
        read -r -p "Apply this Caddyfile and reload Caddy? [y/N] " answer
        [ "$answer" = "y" ] || [ "$answer" = "Y" ] || die "not applied (backup: $BACKUP)"
    fi
    # cat keeps the file's owner and mode.
    cat "$CANDIDATE" > "$CADDYFILE"
    say "Caddyfile updated"
fi
cp -a "$CADDYFILE" "$APPLIED"

# ---- 7. Units and reload helper ----
install -m 0755 "$HERE/caddy-blocklist-apply" "$APPLY_BIN"
install -m 0644 "$HERE/caddy-blocklist.service" "$HERE/caddy-blocklist.path" "$UNIT_DIR/"
systemctl daemon-reload
systemctl enable --now caddy-blocklist.path
say "caddy-blocklist.path enabled"

# ---- 8. Self-test: does a rename into blocked.caddy really trigger a reload? ----
# PathChanged= is documented for write-and-close; the app writes by rename, so verify.
STATUS_FILE="$BLOCK_DIR/reload.status"

wait_for_status() { # $1 = sha256 expected, $2 = epoch the write happened
    local i s m st msg
    for i in $(seq 1 60); do
        if [ -f "$STATUS_FILE" ]; then
            s="$(sed -n 's/^sha256=//p' "$STATUS_FILE")"
            m="$(stat -c %Y "$STATUS_FILE")"
            if [ "$s" = "$1" ] && [ "$m" -ge "$2" ]; then
                st="$(sed -n 's/^status=//p' "$STATUS_FILE")"
                msg="$(sed -n 's/^message=//p' "$STATUS_FILE")"
                echo "    reload.status: $st - $msg"
                [ "$st" = "ok" ]
                return
            fi
        fi
        sleep 0.5
    done
    echo "    timed out waiting for reload.status" >&2
    return 1
}

rename_into_place() { # $1 = source file, writes via same-directory rename
    local tmp
    tmp="$(mktemp "$BLOCK_DIR/.blocked.XXXXXX")"
    cat "$1" > "$tmp"
    chmod 0644 "$tmp"
    chgrp caddyblock "$tmp"
    mv -f "$tmp" "$BLOCK_DIR/blocked.caddy"
    sha256sum "$BLOCK_DIR/blocked.caddy" | cut -d' ' -f1
}

TEST_FILE="$(mktemp)"
printf '(blocklist) {\n    @blocked client_ip 192.0.2.1 198.51.100.1\n    abort @blocked\n}\n' > "$TEST_FILE"
say "Self-test: adding documentation address 198.51.100.1 by rename"
since="$(date +%s)"
sha_test="$(rename_into_place "$TEST_FILE")"
rm -f "$TEST_FILE"
test_ok=0
wait_for_status "$sha_test" "$since" && test_ok=1 || true

say "Self-test: restoring placeholder-only blocklist"
TEST_FILE="$(mktemp)"
placeholder > "$TEST_FILE"
since="$(date +%s)"
sha_ph="$(rename_into_place "$TEST_FILE")"
rm -f "$TEST_FILE"
wait_for_status "$sha_ph" "$since" || die "could not restore the placeholder blocklist; check: journalctl -u caddy-blocklist.service"

if [ "$test_ok" -ne 1 ]; then
    cat >&2 <<EOF

SELF-TEST FAILED: renaming a file into $BLOCK_DIR did not trigger caddy-blocklist.service.
The monitor app would show a reload timeout and roll every block back, so nothing
gets blocked until this is fixed. Check:
  systemctl status caddy-blocklist.path caddy-blocklist.service
  journalctl -u caddy-blocklist.service -n 50
Then re-run this script.
EOF
    exit 1
fi

# ---- 9. Summary ----
echo
say "Host install complete."
echo "Monitored sites: ${SELECTED[*]:-(none)}"
echo "Set these in .env (group ids for the container):"
echo "  CADDYLOG_GID=$(getent group caddylog | cut -d: -f3)"
echo "  CADDYBLOCK_GID=$(getent group caddyblock | cut -d: -f3)"
echo "Original Caddyfile (restored by uninstall.sh): $ORIGINAL"
echo "Both monitored sites should still answer. Check them in a browser before you walk away."
