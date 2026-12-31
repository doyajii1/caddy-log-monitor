"""SQLite access (stdlib sqlite3, WAL mode)."""
from __future__ import annotations

import json
import sqlite3
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

SCHEMA = """
CREATE TABLE IF NOT EXISTS file_state (
    id       INTEGER PRIMARY KEY AUTOINCREMENT,  -- "generation": never reused
    dev      INTEGER NOT NULL,
    inode    INTEGER NOT NULL,
    path     TEXT    NOT NULL,
    offset   INTEGER NOT NULL DEFAULT 0,
    size     INTEGER NOT NULL DEFAULT 0,
    fp_hash  TEXT,                               -- hash of the file's first bytes
    fp_len   INTEGER NOT NULL DEFAULT 0,
    updated  REAL    NOT NULL,
    UNIQUE (dev, inode)
);

CREATE TABLE IF NOT EXISTS events (
    id        INTEGER PRIMARY KEY AUTOINCREMENT,
    file_id   INTEGER NOT NULL,
    line_off  INTEGER NOT NULL,
    ts        REAL    NOT NULL,
    ip        TEXT    NOT NULL,
    host      TEXT    NOT NULL DEFAULT '',
    method    TEXT    NOT NULL DEFAULT '',
    uri       TEXT    NOT NULL DEFAULT '',
    status    INTEGER NOT NULL DEFAULT 0,
    duration  REAL    NOT NULL DEFAULT 0,
    size      INTEGER NOT NULL DEFAULT 0,
    ua        TEXT    NOT NULL DEFAULT '',
    UNIQUE (file_id, line_off)
);
CREATE INDEX IF NOT EXISTS idx_events_ts ON events (ts);
CREATE INDEX IF NOT EXISTS idx_events_ip_ts ON events (ip, ts);

CREATE TABLE IF NOT EXISTS blocks (
    ip         TEXT PRIMARY KEY,
    note       TEXT NOT NULL DEFAULT '',
    created_at REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS meta (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS sessions (
    token_hash TEXT PRIMARY KEY,
    expires_at REAL NOT NULL
);
"""


def connect(path: Path | str, check_same_thread: bool = True) -> sqlite3.Connection:
    """Open a connection in autocommit mode; use `tx()` for explicit transactions.

    Pass check_same_thread=False only for a connection that is used by one caller at a
    time but may hop between worker threads (see the `_db` request dependency).
    """
    conn = sqlite3.connect(str(path), timeout=10, isolation_level=None,
                           check_same_thread=check_same_thread)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA synchronous=NORMAL")
    conn.execute("PRAGMA busy_timeout=10000")
    return conn


def init_db(path: Path | str) -> None:
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    conn = connect(path)
    try:
        conn.executescript(SCHEMA)
    finally:
        conn.close()


@contextmanager
def tx(conn: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    conn.execute("BEGIN IMMEDIATE")
    try:
        yield conn
    except BaseException:
        conn.execute("ROLLBACK")
        raise
    else:
        conn.execute("COMMIT")


def meta_get(conn: sqlite3.Connection, key: str, default: Any = None) -> Any:
    row = conn.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
    if row is None:
        return default
    try:
        return json.loads(row["value"])
    except ValueError:
        return default


def meta_set(conn: sqlite3.Connection, key: str, value: Any) -> None:
    conn.execute(
        "INSERT INTO meta(key, value) VALUES(?, ?) "
        "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
        (key, json.dumps(value)),
    )


def meta_incr(conn: sqlite3.Connection, key: str, by: int) -> int:
    total = int(meta_get(conn, key, 0)) + by
    meta_set(conn, key, total)
    return total


def now() -> float:
    return time.time()
