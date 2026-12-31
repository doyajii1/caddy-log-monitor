import json
import os
import sqlite3
import time
from pathlib import Path

import pytest

from app.config import Settings
from app.db import connect
from app.ingest import Ingestor
from app.parser import BadLine, parse_line, sanitize_uri

PASSWORD = "correct-horse-battery"


def access(ip="203.0.113.5", uri="/api/ios/config", status=200, ts=None, host="ha.example.org"):
    return json.dumps({
        "level": "info",
        "ts": time.time() if ts is None else ts,
        "logger": "http.log.access.log0",
        "msg": "handled request",
        "request": {
            "remote_ip": ip, "client_ip": ip, "proto": "HTTP/2.0", "method": "GET",
            "host": host, "uri": uri,
            "headers": {"User-Agent": ["Home Assistant/2026.12.0"]},
        },
        "duration": 0.0035, "size": 14, "status": status,
    }) + "\n"


def make_settings(tmp_path: Path, log_dir: Path) -> Settings:
    return Settings(
        admin_password=PASSWORD,
        log_glob=str(log_dir / "*.log"),
        data_dir=tmp_path / "data",
        blocklist_dir=tmp_path / "blocklist",
    )


def count_events(settings: Settings) -> int:
    conn = connect(settings.db_path)
    try:
        return conn.execute("SELECT COUNT(*) FROM events").fetchone()[0]
    finally:
        conn.close()


def bad_lines(settings: Settings) -> int:
    conn = connect(settings.db_path)
    try:
        row = conn.execute("SELECT value FROM meta WHERE key='bad_lines'").fetchone()
        return int(json.loads(row[0])) if row else 0
    finally:
        conn.close()


@pytest.fixture
def env(tmp_path):
    log_dir = tmp_path / "logs"
    log_dir.mkdir()
    settings = make_settings(tmp_path, log_dir)
    return settings, log_dir, Ingestor(settings)


# ---- parser -----------------------------------------------------------------

def test_parses_access_line_and_strips_query():
    ev = parse_line(access(uri="/api/states?token=abc123&x=1").encode())
    assert ev.ip == "203.0.113.5"
    assert ev.uri == "/api/states"
    assert ev.status == 200
    assert ev.ua == "Home Assistant/2026.12.0"
    assert ev.host == "ha.example.org"


def test_ignores_non_access_logger():
    line = json.dumps({"logger": "tls.obtain", "ts": 1, "msg": "x"})
    assert parse_line(line) is None


def test_blank_line_is_none():
    assert parse_line("   \n") is None


@pytest.mark.parametrize("line", [
    "{not json",
    "[1,2]",
    json.dumps({"logger": "http.log.access.x", "ts": 1, "request": {"client_ip": "nope"}, "status": 200}),
    json.dumps({"logger": "http.log.access.x", "ts": 1, "request": {}, "status": 200}),
    json.dumps({"logger": "http.log.access.x", "ts": "soon", "request": {"client_ip": "1.2.3.4"}, "status": 200}),
    json.dumps({"logger": "http.log.access.x", "ts": 1, "request": {"client_ip": "1.2.3.4"}, "status": 999}),
])
def test_bad_access_lines_raise(line):
    with pytest.raises(BadLine):
        parse_line(line)


def test_invalid_utf8_is_bad():
    with pytest.raises(BadLine):
        parse_line(b"\xff\xfe\n")


def test_ip_is_normalised():
    ev = parse_line(access(ip="2001:DB8:0:0::0001"))
    assert ev.ip == "2001:db8::1"


def test_webhook_token_in_path_is_redacted():
    token = "0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef"
    assert sanitize_uri(f"/api/webhook/{token}") == "/api/webhook/<redacted>"


def test_control_chars_removed_from_uri():
    assert sanitize_uri("/a\x1b[31mb") == "/a?[31mb"


# ---- ingestion --------------------------------------------------------------

def test_reads_file_and_is_idempotent(env):
    settings, log_dir, ing = env
    (log_dir / "ha.log").write_text(access() + access(uri="/b"))
    ing.poll()
    ing.poll()
    ing.poll()
    assert count_events(settings) == 2


def test_partial_last_line_waits_for_newline(env):
    settings, log_dir, ing = env
    full = access(uri="/first")
    partial = access(uri="/second")
    p = log_dir / "ha.log"
    p.write_text(full + partial[:25])
    ing.poll()
    assert count_events(settings) == 1

    with open(p, "a") as f:
        f.write(partial[25:])
    ing.poll()
    assert count_events(settings) == 2
    assert bad_lines(settings) == 0


def test_rotation_reads_rest_of_renamed_file_then_new(env):
    settings, log_dir, ing = env
    cur = log_dir / "ha.log"
    cur.write_text(access(uri="/one") + access(uri="/two"))
    ing.poll()
    assert count_events(settings) == 2

    # Writer appends more to the old file, then Caddy rotates it.
    with open(cur, "a") as f:
        f.write(access(uri="/three"))
    os.rename(cur, log_dir / "ha-2026-12-28.log")
    cur.write_text(access(uri="/four"))

    ing.poll()
    assert count_events(settings) == 4
    ing.poll()
    assert count_events(settings) == 4  # no double insert


def test_truncation_starts_new_generation(env):
    settings, log_dir, ing = env
    p = log_dir / "ha.log"
    p.write_text(access(uri="/old-1") + access(uri="/old-2") + access(uri="/old-3"))
    ing.poll()
    assert count_events(settings) == 3

    p.write_text(access(uri="/new-1"))  # same inode, smaller size
    ing.poll()
    assert count_events(settings) == 4


def test_bad_lines_are_counted_and_skipped(env):
    settings, log_dir, ing = env
    (log_dir / "ha.log").write_text(access(uri="/ok") + "{garbage\n" + access(uri="/ok2"))
    res = ing.poll()
    assert count_events(settings) == 2
    assert res.bad == 1
    assert bad_lines(settings) == 1


def test_non_access_lines_not_counted_as_bad(env):
    settings, log_dir, ing = env
    other = json.dumps({"logger": "tls", "ts": 1, "msg": "x"}) + "\n"
    (log_dir / "ha.log").write_text(other + access())
    ing.poll()
    assert count_events(settings) == 1
    assert bad_lines(settings) == 0


def test_oversized_line_is_skipped(env, monkeypatch):
    import app.ingest as ingest_mod
    monkeypatch.setattr(ingest_mod, "MAX_LINE", 600)  # above a normal line (~330 bytes)
    settings, log_dir, ing = env
    big = "{" + "x" * 2000 + "}\n"
    (log_dir / "ha.log").write_text(big + access(uri="/after"))
    ing.poll()
    assert count_events(settings) == 1
    assert bad_lines(settings) == 1


def test_retention_deletes_old_events(env):
    settings, log_dir, ing = env
    old_ts = time.time() - 40 * 86400
    (log_dir / "ha.log").write_text(access(ts=old_ts, uri="/old") + access(uri="/new"))
    ing.poll()
    assert count_events(settings) == 1


def test_ingest_keeps_events_and_offset_consistent_on_reread(env):
    """Simulates a crash after events were written but before the poll ended."""
    settings, log_dir, ing = env
    (log_dir / "ha.log").write_text(access(uri="/a"))
    ing.poll()
    # Forget the offset (as if the state write was lost) and read again.
    conn = connect(settings.db_path)
    conn.execute("UPDATE file_state SET offset=0")
    conn.close()
    ing.poll()
    assert count_events(settings) == 1
