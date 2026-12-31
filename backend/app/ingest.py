"""Incremental, rotation-aware ingestion of Caddy access logs into SQLite.

Design:
- Each file is identified by (st_dev, st_ino). Its byte offset is stored with the
  events, in one transaction per batch, so a crash never leaves events and offset
  out of step. UNIQUE(file_id, line_off) makes re-reads idempotent.
- Rotation: Caddy renames ha.log -> ha-<stamp>.log and creates a new ha.log. The
  renamed file keeps its inode, so its saved offset still applies and the rest of
  it is read; the new file starts at 0. Both match the glob, so both are read.
- Truncation (size < offset) and inode reuse (head fingerprint changed) start a new
  "generation" (new file_state id) so old events are never confused with new ones.
- Partial last line: not consumed; the offset stops before it.
- Streaming: lines are read one at a time; memory use does not depend on file size.
"""
from __future__ import annotations

import glob
import hashlib
import logging
import os
import sqlite3
import threading
import time
from dataclasses import dataclass
from typing import BinaryIO

from .config import Settings
from .db import connect, init_db, meta_incr, meta_set, tx
from .parser import BadLine, parse_line

log = logging.getLogger(__name__)

FP_BYTES = 256
MAX_LINE = 1 << 20  # 1 MiB; longer lines are counted as bad and skipped
BATCH = 1000

_INSERT = (
    "INSERT OR IGNORE INTO events "
    "(file_id, line_off, ts, ip, host, method, uri, status, duration, size, ua) "
    "VALUES (?,?,?,?,?,?,?,?,?,?,?)"
)


@dataclass
class PollResult:
    files: int = 0
    lines: int = 0
    inserted: int = 0
    bad: int = 0
    error: str | None = None


def _fingerprint(f: BinaryIO, size: int) -> tuple[str, int]:
    n = min(size, FP_BYTES)
    f.seek(0)
    return hashlib.sha256(f.read(n)).hexdigest(), n


def _skip_to_newline(f: BinaryIO) -> tuple[int, bool]:
    """Consume an oversized line. Returns (bytes consumed, found newline)."""
    total = 0
    while True:
        chunk = f.readline(65536)
        if not chunk:
            return total, False
        total += len(chunk)
        if chunk.endswith(b"\n"):
            return total, True


class Ingestor:
    def __init__(self, settings: Settings):
        self.settings = settings
        self._lock = threading.Lock()
        init_db(settings.db_path)

    # ---- state management -------------------------------------------------

    def _new_generation(self, conn: sqlite3.Connection, f: BinaryIO, path: str,
                        dev: int, ino: int, size: int) -> int:
        fp, fp_len = _fingerprint(f, size)
        with tx(conn):
            conn.execute("DELETE FROM file_state WHERE dev=? AND inode=?", (dev, ino))
            cur = conn.execute(
                "INSERT INTO file_state (dev, inode, path, offset, size, fp_hash, fp_len, updated) "
                "VALUES (?,?,?,0,?,?,?,?)",
                (dev, ino, path, size, fp, fp_len, time.time()),
            )
            return int(cur.lastrowid)

    def _resolve_state(self, conn: sqlite3.Connection, f: BinaryIO, path: str,
                       dev: int, ino: int, size: int) -> tuple[int, int]:
        row = conn.execute(
            "SELECT id, offset, fp_hash, fp_len FROM file_state WHERE dev=? AND inode=?",
            (dev, ino),
        ).fetchone()
        if row is None:
            return self._new_generation(conn, f, path, dev, ino, size), 0

        fid, offset = int(row["id"]), int(row["offset"])
        if size < offset:
            log.info("truncation detected for %s; starting new generation", path)
            return self._new_generation(conn, f, path, dev, ino, size), 0

        if row["fp_len"] > 0:
            fp, _ = _fingerprint(f, int(row["fp_len"]))
            if fp != row["fp_hash"]:
                log.info("inode reuse detected for %s; starting new generation", path)
                return self._new_generation(conn, f, path, dev, ino, size), 0
        elif size > 0:
            # File was empty when first seen; record its head now.
            fp, fp_len = _fingerprint(f, size)
            with tx(conn):
                conn.execute("UPDATE file_state SET fp_hash=?, fp_len=? WHERE id=?",
                             (fp, fp_len, fid))
        return fid, offset

    # ---- ingestion --------------------------------------------------------

    def _flush(self, conn: sqlite3.Connection, fid: int, rows: list[tuple],
               new_offset: int, bad: int, now: float) -> int:
        with tx(conn):
            inserted = 0
            if rows:
                c = conn.executemany(_INSERT, rows)
                inserted = max(c.rowcount, 0)
            conn.execute("UPDATE file_state SET offset=?, updated=? WHERE id=?",
                         (new_offset, now, fid))
            if bad:
                meta_incr(conn, "bad_lines", bad)
        return inserted

    def _ingest_file(self, conn: sqlite3.Connection, path: str, res: PollResult) -> None:
        st = os.stat(path)
        if not os.path.isfile(path):
            return
        res.files += 1
        with open(path, "rb") as f:
            fid, offset = self._resolve_state(conn, f, path, st.st_dev, st.st_ino, st.st_size)
            f.seek(offset)
            rows: list[tuple] = []
            bad = 0
            pending_offset = offset

            while True:
                line = f.readline(MAX_LINE)
                if not line:
                    break
                complete = line.endswith(b"\n")
                if not complete and len(line) < MAX_LINE:
                    break  # partial last line: leave it for the next poll

                if not complete:  # oversized line: skip the rest of it
                    extra, found = _skip_to_newline(f)
                    if not found:
                        break  # wait until the writer finishes the line
                    bad += 1
                    pending_offset += len(line) + extra
                    continue

                line_off = pending_offset
                pending_offset += len(line)
                res.lines += 1
                try:
                    ev = parse_line(line, self.settings.redact_path_secrets)
                except BadLine as exc:
                    log.debug("bad line in %s at %d: %s", path, line_off, exc)
                    bad += 1
                    ev = None
                if ev is not None:
                    rows.append((fid, line_off, ev.ts, ev.ip, ev.host, ev.method,
                                 ev.uri, ev.status, ev.duration, ev.size, ev.ua))

                if len(rows) >= BATCH or bad >= BATCH:
                    res.inserted += self._flush(conn, fid, rows, pending_offset, bad, time.time())
                    res.bad += bad
                    rows, bad = [], 0

            if rows or bad or pending_offset != offset:
                res.inserted += self._flush(conn, fid, rows, pending_offset, bad, time.time())
                res.bad += bad

    def _prune(self, conn: sqlite3.Connection) -> None:
        cutoff = time.time() - self.settings.retention_days * 86400
        with tx(conn):
            conn.execute("DELETE FROM events WHERE ts < ?", (cutoff,))
            # file_state is deliberately not pruned: an idle but present log must keep
            # its offset, or it would be re-read and its events inserted again.

    def poll(self) -> PollResult:
        """Read every matching log file once. Safe to call from any thread."""
        res = PollResult()
        with self._lock:
            conn = connect(self.settings.db_path)
            try:
                for path in sorted(glob.glob(self.settings.log_glob)):
                    try:
                        self._ingest_file(conn, path, res)
                    except OSError as exc:
                        # Typical cause: Caddy log not readable by this user (see README).
                        res.error = f"{path}: {exc.strerror or exc}"
                        log.warning("cannot read %s: %s", path, exc)
                self._prune(conn)
                meta_set(conn, "last_poll", time.time())
                meta_set(conn, "last_poll_files", res.files)
                meta_set(conn, "last_error", res.error)
            except Exception as exc:  # keep the poller alive; surface in /api/status
                res.error = f"{type(exc).__name__}: {exc}"
                log.exception("poll failed")
                meta_set(conn, "last_error", res.error)
            finally:
                conn.close()
        return res


class Poller:
    """Background thread that polls on an interval; `refresh()` polls now."""

    def __init__(self, ingestor: Ingestor):
        self.ingestor = ingestor
        self._stop = threading.Event()
        self._wake = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        self._thread = threading.Thread(target=self._run, name="log-poller", daemon=True)
        self._thread.start()

    def _run(self) -> None:
        while not self._stop.is_set():
            self.ingestor.poll()
            self._wake.wait(self.ingestor.settings.poll_seconds)
            self._wake.clear()

    def refresh(self) -> None:
        self._wake.set()

    def stop(self) -> None:
        self._stop.set()
        self._wake.set()
        if self._thread:
            self._thread.join(timeout=10)
