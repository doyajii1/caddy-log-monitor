"""Password login, server-side sessions, login rate limiting."""
from __future__ import annotations

import hashlib
import hmac
import secrets
import threading
import time
from collections import defaultdict, deque

from fastapi import HTTPException, Request

from .db import connect

SESSION_COOKIE = "clm_session"


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def check_password(supplied: str, expected: str) -> bool:
    # Hash both sides so the comparison is constant-time and length-independent.
    a = hashlib.sha256(supplied.encode()).digest()
    b = hashlib.sha256(expected.encode()).digest()
    return hmac.compare_digest(a, b)


def create_session(db_path, ttl_seconds: int) -> str:
    token = secrets.token_urlsafe(32)
    conn = connect(db_path)
    try:
        conn.execute("DELETE FROM sessions WHERE expires_at < ?", (time.time(),))
        conn.execute("INSERT INTO sessions (token_hash, expires_at) VALUES (?, ?)",
                     (_hash(token), time.time() + ttl_seconds))
    finally:
        conn.close()
    return token


def session_valid(db_path, token: str | None) -> bool:
    if not token:
        return False
    conn = connect(db_path)
    try:
        row = conn.execute("SELECT expires_at FROM sessions WHERE token_hash=?",
                           (_hash(token),)).fetchone()
        return bool(row and row["expires_at"] > time.time())
    finally:
        conn.close()


def destroy_session(db_path, token: str | None) -> None:
    if not token:
        return
    conn = connect(db_path)
    try:
        conn.execute("DELETE FROM sessions WHERE token_hash=?", (_hash(token),))
    finally:
        conn.close()


class LoginLimiter:
    """Sliding-window limiter on failed logins, per client and overall."""

    def __init__(self, per_client: int = 5, overall: int = 30, window: float = 900.0):
        self.per_client, self.overall, self.window = per_client, overall, window
        self._fails: dict[str, deque[float]] = defaultdict(deque)
        self._all: deque[float] = deque()
        self._lock = threading.Lock()

    def _trim(self, q: deque[float], now: float) -> None:
        while q and q[0] < now - self.window:
            q.popleft()

    def retry_after(self, client: str) -> int:
        """Seconds to wait, or 0 if the client may try."""
        now = time.time()
        with self._lock:
            mine, everyone = self._fails[client], self._all
            self._trim(mine, now)
            self._trim(everyone, now)
            waits = []
            if len(mine) >= self.per_client:
                waits.append(mine[0] + self.window - now)
            if len(everyone) >= self.overall:
                waits.append(everyone[0] + self.window - now)
            return int(max(waits)) + 1 if waits else 0

    def failure(self, client: str) -> None:
        now = time.time()
        with self._lock:
            self._fails[client].append(now)
            self._all.append(now)

    def success(self, client: str) -> None:
        with self._lock:
            self._fails.pop(client, None)


def require_auth(request: Request) -> None:
    ctx = request.app.state.ctx
    token = request.cookies.get(SESSION_COOKIE)
    if not session_valid(ctx.settings.db_path, token):
        raise HTTPException(status_code=401, detail="Not authenticated")
