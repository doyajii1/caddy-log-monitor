# Caddy Log Monitor

![Caddy Log Monitor: IPs tab with hits, first/last seen, 4xx/5xx counts, hosts and a Block button](caddy-log-monitor.png)

A LAN-only web app that reads Caddy's JSON access logs, lists the IPs that
connect, and lets you block and unblock them. Blocks are written to a Caddy
snippet and applied with a reload. The app runs in one container on the Pi.
Caddy itself stays on the host, as before.

```
backend/   FastAPI + stdlib sqlite3 (ingestion, API, blocking)   pytest: 83 tests
frontend/  React + TypeScript + Vite + MUI, served by FastAPI
host/      install/uninstall scripts, systemd units, Caddyfile patcher
Dockerfile, docker-compose.yml, .env.example
```

## Quick setup

Full steps are in [Setup](#setup). Before you start, the Pi needs:

- Caddy, see [CADDY-PI-SETUP.md](CADDY-PI-SETUP.md): Caddy as an HTTPS reverse proxy with a working Caddyfile.
- Docker, see [INSTALL_DOCKER_ON_PI.md](INSTALL_DOCKER_ON_PI.md): Docker Engine and the Compose plugin.

Then:

1. **On your computer:** tar the project and copy it to the Pi.
2. **On the Pi:** extract it, then run `sudo ./install.sh` in `host/` to choose the sites to monitor.
3. **On the Pi:** create `.env` from `.env.example` and fill in `ADMIN_PASSWORD`, `LISTEN_ADDR`, the group IDs and `ALLOWLIST` (your home IP). Then run `docker compose up -d`.

## Firewall and this app

Blocking happens in two layers:

- **Broad blocking is done at the firewall.** An optional `nftables` setup on the Pi
  allows web traffic (ports 80 and 443) only from the countries you list and drops
  everything else before it reaches Caddy. See [COUNTRY_FIREWALL.md](COUNTRY_FIREWALL.md).
- **This container monitors the log and also allows finer-grained blocking.** It works on
  traffic that is already inside the allowed countries: you see which IPs connect and
  block or unblock single addresses or small ranges.

Traffic dropped by the firewall never reaches Caddy, so it does not appear in this app's log.
The two parts are independent, and either can be used without the other.

## Security model

- Login required. `ADMIN_PASSWORD` has no default; the app refuses to start without it.
  Sessions are random tokens stored hashed in SQLite, sent in an HttpOnly, SameSite=Strict cookie.
  Failed logins are rate-limited (5 per client per 15 min, 30 overall).
- Log content is untrusted. It is rendered as text only (no HTML anywhere).
- Query strings are dropped before storage. Token-like path segments (32+ url-safe
  characters, e.g. the Home Assistant webhook id) are replaced with `<redacted>`.
  Authorization headers are never stored.
- The container runs as UID 10001, read-only root filesystem, all capabilities dropped,
  `no-new-privileges`. Mounts: `/var/log/caddy` read-only, `/etc/caddy/blocklist` read-write,
  `./data` for SQLite. The Caddy config directory, TLS keys and tokens are not mounted.
  No Docker socket, no privileged mode, no host networking.
- Published only on `LISTEN_ADDR:8000` (the Pi's LAN IP, set in `.env`). Do not add a public Caddy site for it.
- Blocks are validated with `ipaddress`. Only the parsed form is written, so no user text
  reaches the Caddyfile. Private, loopback, link-local, multicast, and reserved space
  is refused, as is anything in `ALLOWLIST`, and anything broader than /16 (IPv4) or /32 (IPv6).
  Documentation ranges (203.0.113.0/24 etc.) are allowed, so test addresses work.

## How blocking works

1. The app writes `blocked.caddy` to a temporary file in the same directory, fsyncs it,
   and renames it into place. The previous version is kept as `blocked.caddy.prev`.
2. A systemd path unit notices the change and runs `caddy-blocklist.service`. It validates
   the whole Caddyfile, reloads Caddy if valid, and writes `reload.status`
   (`status`, `sha256` of the applied file, a redacted `message`).
3. The app waits for a `reload.status` whose SHA-256 matches the new file and whose mtime is
   newer than the write. On error or timeout it restores the previous file and returns the error.
4. The database is updated, and the IP marked blocked, only after a successful reload.

Writes are serialized, so concurrent requests cannot overwrite each other.

## Ingestion

- Every `POLL_SECONDS` (default 300), plus "Refresh now".
- Only lines whose `logger` starts with `http.log.access` are read. Other lines are ignored.
- Each file is tracked by (device, inode) with a byte offset. Offsets and events are
  committed in the same transaction, and `UNIQUE(file_id, line_off)` prevents double inserts.
- Rotation: Caddy renames `ha.log`, and the renamed file keeps its inode. The rest of it is read,
  then the new `ha.log` from offset 0. Truncation and inode reuse start a new generation.
- A partial last line is left for the next poll. Malformed lines are skipped and counted
  (shown in the UI). Lines over 1 MiB are skipped.
- Events older than `RETENTION_DAYS` (default 30) are deleted each poll.

## Setup

Everything runs on the **same Raspberry Pi**: Caddy (on the host), Docker with the monitor
container, and the host scripts and systemd units. The monitor reads Caddy's log files and writes
its blocklist through local file mounts, so it cannot run on a different machine from Caddy.

Caddy and Docker must already be installed on that Pi:

- If Caddy is not set up yet, follow [CADDY-PI-SETUP.md](CADDY-PI-SETUP.md) first (Caddy as an
  HTTPS reverse proxy with DuckDNS certificates).
- If the Docker CLI is not configured (`docker compose version` fails), follow
  [INSTALL_DOCKER_ON_PI.md](INSTALL_DOCKER_ON_PI.md) first.

Step 1 runs on your computer. Steps 2 to 4 run on the Pi.

### 1. Copy the project to the Pi

The image is built on the Pi itself (no cross-build, no image transfer), and the host scripts
also run there, so the Pi needs the whole project folder. Pack it on your computer and upload
the archive. Run this on your computer, in the folder that contains `caddy-log-monitor/`:

```sh
COPYFILE_DISABLE=1 tar --no-xattrs -czf caddy-log-monitor.tar.gz \
  --exclude=node_modules --exclude=data --exclude=.env --exclude=.DS_Store \
  caddy-log-monitor
scp caddy-log-monitor.tar.gz pi@{192._pi_addr}:~/
```

`COPYFILE_DISABLE=1` stops macOS from adding `._*` files. The excludes keep `node_modules`,
the Pi's `data/` and `.env` out of the archive. Do not pack a `.env` or `data/` from another
machine. Repeat this step whenever you change the code.

On the Pi, extract the archive in your home folder:

```sh
cd ~
tar -xzmf caddy-log-monitor.tar.gz --exclude='caddy-log-monitor/data' --exclude='caddy-log-monitor/.env'
```

`-m` skips restoring timestamps. Without it, tar can fail with `Cannot utime: Operation not
permitted` on `data/`, because the folder is owned by the container user (UID 10001). The
excludes make sure an extract never touches the Pi's `data/` or `.env`. Existing code files
are overwritten, which is what you want on an update.

### 2. Host install, once

```sh
cd ~/caddy-log-monitor/host
chmod u+x install.sh uninstall.sh   # only needed if the copy lost the execute bit
sudo ./install.sh # lists every site block, you pick which to monitor, shows the diff, asks before applying
```

Non-interactive: `sudo ./install.sh --sites ha.example.org,jelly.example.org --yes`.
`--yes` alone keeps the sites already monitored. Re-run install.sh at any time to add or
remove sites. Sites you leave unselected are not touched.

The script:
- creates the `caddylog` and `caddyblock` groups;
- makes `/var/log/caddy` setgid `caddylog` (so new logs are group-readable, mode 0640);
- creates `/etc/caddy/blocklist/blocked.caddy` with only the placeholder `192.0.2.1`;
- saves the pristine Caddyfile as `/etc/caddy/backups/Caddyfile.original` (kept, never overwritten);
- generates a candidate Caddyfile for the selected sites: `import /etc/caddy/blocklist/blocked.caddy`
  at the top; `import blocklist` as the first directive of each selected site; a `log` block with
  JSON output to `/var/log/caddy/<name>.log` only where a selected site has no logging of its own
  (an existing `log` directive or `import logging ...` snippet is kept). Every line the script adds
  ends in `# clm-managed`, so deselecting a site removes exactly those lines. Your own lines are kept;
- runs `caddy validate` on the candidate, and applies it only after you confirm (or `--yes`);
- installs the path unit, the service, and `/usr/local/sbin/caddy-blocklist-apply`;
- runs a **self-test**: it renames a test blocklist into place and checks that
  `reload.status` changes, then restores the placeholder.

If the self-test fails, the script says so and exits non-zero. See "Known risks" below.

Read the Caddyfile diff before you confirm. Afterwards, check the monitored sites in a browser.

The script ends by printing the two group IDs for `.env` (step 4):

```
CADDYLOG_GID=<number>
CADDYBLOCK_GID=<number>
```

They are the numeric IDs of the `caddylog` and `caddyblock` groups that `install.sh` created.
The numbers differ per machine, so do not copy values from another Pi. To read them again later:

```sh
getent group caddylog   | cut -d: -f3
getent group caddyblock | cut -d: -f3
```

Note these values now, together with the other settings you need for the first `.env` in step 4:

| Setting | What to prepare |
|---|---|
| `CADDYLOG_GID`, `CADDYBLOCK_GID` | The two numbers printed above. |
| `LISTEN_ADDR` | The Pi's LAN IP (the reserved IP from the Caddy guide). The UI is published only there. |
| `ADMIN_PASSWORD` | A password of at least 8 characters. The app does not start without it. |
| `ALLOWLIST` | Your own home public IP, so you cannot block yourself. Comma-separated for several. |

All other settings have working defaults. The full list is in [Configuration (`.env`)](#configuration-env).

### 3. Build the image on the Pi

```sh
cd ~/caddy-log-monitor
docker compose build
```

Docker builds for the Pi's own architecture, so no `--platform` flag is needed. The first
build takes several minutes on a Pi 3 B+ (it installs the Node and Python dependencies).
Later builds reuse cached layers.

### 4. Configure and run on the Pi

Still in `~/caddy-log-monitor` on the Pi (steps 1 to 3 done):

```sh
cp .env.example .env && chmod 600 .env
nano .env        # set ADMIN_PASSWORD, LISTEN_ADDR (the Pi's LAN IP), CADDYLOG_GID and CADDYBLOCK_GID (from step 2), and ALLOWLIST (your home IP)
mkdir -p data && sudo chown 10001:10001 data
docker compose up -d
docker compose logs -f
```

`.env.example` is only a template for the `.env` you create here. `ADMIN_PASSWORD` has no
default, and the app does not start without it. `docker-compose.yml` refuses to start if
either group ID is empty.

Open `http://<LISTEN_ADDR>:8000` from the LAN.

### Updating

Pack and upload a new archive (step 1), then on the Pi:

```sh
cd ~
tar -xzmf caddy-log-monitor.tar.gz --exclude='caddy-log-monitor/data' --exclude='caddy-log-monitor/.env'
cd ~/caddy-log-monitor
docker compose up -d --build
```

Your `.env` and `data/` stay in place. Re-run `sudo host/install.sh` only if you want to change
which sites are monitored.

### Permissions

The container user (UID 10001) gets read access to logs and write access to the blocklist
directory through supplementary groups (`group_add` in compose), not by running as root.
If a log is not readable, check that `ls -l /var/log/caddy` shows group `caddylog`, mode 0640,
and that `CADDYLOG_GID` in `.env` matches `getent group caddylog | cut -d: -f3`.

## Configuration (`.env`)

`.env.example` is the template. Copy it to `.env`, set `chmod 600`, and fill in the values. Never commit `.env`.
Values are read at startup, so run `docker compose up -d` after changing them.

| Variable | Default | Meaning |
|---|---|---|
| `ADMIN_PASSWORD` | none (required) | Login password. At least 8 characters. Values starting with `change-me` are refused. |
| `LISTEN_ADDR` | none (required) | The Pi's LAN IP. The web UI is published only on `LISTEN_ADDR:8000`. Never a public address. |
| `CADDYLOG_GID` | none (required) | Numeric ID of the `caddylog` group, for read access to the logs. Get it with `getent group caddylog \| cut -d: -f3`. |
| `CADDYBLOCK_GID` | none (required) | Numeric ID of the `caddyblock` group, for write access to the blocklist. Get it with `getent group caddyblock \| cut -d: -f3`. |
| `POLL_SECONDS` | `300` | How often the logs are read. Allowed range 5 to 86400. |
| `RETENTION_DAYS` | `30` | Events older than this are deleted on each poll. Allowed range 1 to 3650. |
| `REDACT_PATH_SECRETS` | `true` | Replace token-like path segments (32+ url-safe characters) with `<redacted>`. |
| `ALLOWLIST` | empty | Comma-separated IPs or CIDRs that must never be blocked, for example your own home IP. Blocks that overlap an entry are refused. |
| `RELOAD_TIMEOUT_SECONDS` | `60` | How long a block waits for Caddy to reload and confirm. Allowed range 1 to 600. |
| `MIN_PREFIX_V4` | `16` | Widest IPv4 range that can be blocked, as a prefix length. Allowed range 8 to 32. |
| `MIN_PREFIX_V6` | `32` | Widest IPv6 range that can be blocked, as a prefix length. Allowed range 16 to 128. |
| `SESSION_HOURS` | `12` | How long a login session lasts. Allowed range 1 to 720. |
| `COOKIE_SECURE` | `false` | Keep `false`. The app is served over plain HTTP on the LAN, so a Secure cookie would not be sent back. |

Two more variables exist in the code for advanced use: `LOG_GLOB` (default `/var/log/caddy/*.log`),
`DATA_DIR` (default `/data`) and `BLOCKLIST_DIR` (default `/etc/caddy/blocklist`). The container sets
these, so you normally leave them alone.

## Tests

```sh
cd backend && python3 -m venv .venv && . .venv/bin/activate
pip install -r requirements-dev.txt && pytest -q          # 83 tests
cd ../host && python3 -m pytest -q tests                  # Caddyfile patcher, 15 tests
cd ../frontend && npm ci && npm run typecheck && npm run build
```

Covered by tests: parsing (including the real Home Assistant sample in `backend/tests/fixtures`),
partial lines, rotation, truncation, idempotency, oversized and malformed lines, retention,
IP validation and refusals, allowlist, reload success, reload failure and rollback, reload
timeout, stale status, login rate limiting, the block/unblock API, and security headers.

The blocking tests use a fake Caddy agent.

## Uninstall

```sh
chmod u+x host/uninstall.sh       # only needed if the copy lost the execute bit
sudo host/uninstall.sh            # restores /etc/caddy/backups/Caddyfile.original and reloads
                                  # (warns if the Caddyfile was edited after the last install)
sudo host/uninstall.sh --purge    # also deletes /etc/caddy/blocklist
docker compose down
```

## Known risks and what to check on the Pi

1. **Rename and `PathChanged=`.** The systemd documentation says `PathChanged=` fires when a
   file open for writing is closed. It does not explicitly say that an atomic rename into place
   triggers it. The install self-test checks this on the real host. If it fails, blocks are
   rolled back with an error and nothing gets blocked, which is the safe failure. The fix is to
   change the trigger (for example, a `PathModified=` or directory watch), and I have not made
   that change yet.
2. **`abort` ordering.** Caddy's directive order decides whether `import blocklist` is
   processed correctly with `abort`. `caddy validate` in the install script catches an ordering
   error, but check that both sites still work after install.
3. **Existing `log` blocks.** If a site already logs somewhere other than `/var/log/caddy/<name>.log`,
   the patcher keeps it, and the monitor will not see that site's traffic. Point that log at the
   expected path. The installer reports these sites as "already logs elsewhere".
4. **Caddy's `reload` and `validate`** were checked against the docs for `--config` and the
   `Caddyfile` adapter. The DuckDNS plugin build was not exercised from here.
5. `mode 0640` for logs assumes Caddy runs as user `caddy` and that the group setup works on
   your Pi OS image. Check with `ls -l /var/log/caddy`.

## License

MIT. See [LICENSE](LICENSE).
