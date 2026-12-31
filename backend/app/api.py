"""JSON API. Every route except /api/login and /api/session requires a session."""
from __future__ import annotations

import ipaddress
import time
from typing import Any, Literal, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from pydantic import BaseModel, Field, field_validator

from .auth import (SESSION_COOKIE, check_password, create_session, destroy_session,
                   require_auth)
from .blocking import BlockError
from .db import connect, meta_get, meta_set

router = APIRouter(prefix="/api")

RANGES = {"1h": 3600, "24h": 86400, "7d": 7 * 86400, "30d": 30 * 86400, "all": None}
SORTS = {"last_seen", "first_seen", "hits", "ip", "c4xx", "c5xx"}


# ---- helpers ----------------------------------------------------------------

def ctx(request: Request):
    return request.app.state.ctx


def _db(request: Request):
    # FastAPI runs this generator and the sync endpoint in separate worker-thread calls, so
    # the connection can change threads. It is still used by one request, one step at a time.
    conn = connect(ctx(request).settings.db_path, check_same_thread=False)
    try:
        yield conn
    finally:
        conn.close()


def _like(term: str) -> str:
    escaped = term.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return f"%{escaped}%"


def _canonical_ip(raw: str) -> str:
    try:
        return str(ipaddress.ip_address(raw.strip()))
    except ValueError:
        raise HTTPException(status_code=400, detail="Not an IP address")


def _blocked_by(ip: str, networks: list[tuple[str, Any]]) -> Optional[str]:
    addr = ipaddress.ip_address(ip)
    for text, net in networks:
        if addr in net:
            return text
    return None


def _block_networks(conn) -> list[tuple[str, Any]]:
    rows = conn.execute("SELECT ip FROM blocks").fetchall()
    return [(r["ip"], ipaddress.ip_network(r["ip"], strict=False)) for r in rows]


def require_json_write(request: Request) -> None:
    """Refuse cross-site form posts: writes must be JSON, and SameSite=Strict guards cookies."""
    if request.method in ("POST", "DELETE"):
        ctype = request.headers.get("content-type", "")
        if request.method == "POST" and not ctype.startswith("application/json"):
            raise HTTPException(status_code=415, detail="Expected application/json")


# ---- auth -------------------------------------------------------------------

class LoginIn(BaseModel):
    password: str = Field(min_length=1, max_length=512)


@router.post("/login")
def login(body: LoginIn, request: Request, response: Response):
    c = ctx(request)
    client = request.client.host if request.client else "unknown"
    wait = c.limiter.retry_after(client)
    if wait:
        raise HTTPException(status_code=429, detail=f"Too many attempts. Try again in {wait}s.",
                            headers={"Retry-After": str(wait)})
    if not check_password(body.password, c.settings.admin_password):
        c.limiter.failure(client)
        raise HTTPException(status_code=401, detail="Wrong password")
    c.limiter.success(client)
    token = create_session(c.settings.db_path, c.settings.session_hours * 3600)
    response.set_cookie(
        SESSION_COOKIE, token, max_age=c.settings.session_hours * 3600,
        httponly=True, samesite="strict", secure=c.settings.cookie_secure, path="/",
    )
    return {"ok": True}


@router.post("/logout")
def logout(request: Request, response: Response):
    destroy_session(ctx(request).settings.db_path, request.cookies.get(SESSION_COOKIE))
    response.delete_cookie(SESSION_COOKIE, path="/")
    return {"ok": True}


@router.get("/session")
def session(request: Request):
    from .auth import session_valid
    ok = session_valid(ctx(request).settings.db_path, request.cookies.get(SESSION_COOKIE))
    return {"authenticated": ok}


protected = APIRouter(dependencies=[Depends(require_auth), Depends(require_json_write)])


# ---- IP list and events -----------------------------------------------------

@protected.get("/ips")
def list_ips(
    request: Request,
    conn=Depends(_db),
    q: str = Query("", max_length=128),
    range: Literal["1h", "24h", "7d", "30d", "all"] = "24h",
    sort: str = "last_seen",
    order: Literal["asc", "desc"] = "desc",
    page: int = Query(1, ge=1, le=100000),
    page_size: int = Query(50, ge=1, le=200),
):
    if sort not in SORTS:
        raise HTTPException(status_code=400, detail="Unknown sort column")
    span = RANGES[range]
    since = 0.0 if span is None else time.time() - span
    term = q.strip()
    like = _like(term) if term else None

    agg = (
        "WITH agg AS ("
        " SELECT ip, COUNT(*) AS hits, MIN(ts) AS first_seen, MAX(ts) AS last_seen,"
        "  SUM(CASE WHEN status BETWEEN 400 AND 499 THEN 1 ELSE 0 END) AS c4xx,"
        "  SUM(CASE WHEN status >= 500 THEN 1 ELSE 0 END) AS c5xx,"
        "  group_concat(DISTINCT host) AS hosts"
        " FROM events WHERE ts >= ? GROUP BY ip)"
    )
    where = "WHERE (? IS NULL OR ip LIKE ? ESCAPE '\\' OR hosts LIKE ? ESCAPE '\\')"
    args = (since, like, like, like)

    total = conn.execute(f"{agg} SELECT COUNT(*) FROM agg {where}", args).fetchone()[0]
    # `sort` is checked against SORTS above, so this interpolation cannot inject SQL.
    rows = conn.execute(
        f"{agg} SELECT * FROM agg {where} ORDER BY {sort} {order.upper()}, ip ASC LIMIT ? OFFSET ?",
        (*args, page_size, (page - 1) * page_size),
    ).fetchall()

    nets = _block_networks(conn)
    items = []
    for r in rows:
        items.append({
            "ip": r["ip"],
            "hits": r["hits"],
            "first_seen": r["first_seen"],
            "last_seen": r["last_seen"],
            "c4xx": r["c4xx"],
            "c5xx": r["c5xx"],
            "hosts": sorted((r["hosts"] or "").split(",")) if r["hosts"] else [],
            "blocked": _blocked_by(r["ip"], nets) is not None,
            "blocked_by": _blocked_by(r["ip"], nets),
        })
    return {"items": items, "total": total, "page": page, "page_size": page_size}


@protected.get("/ips/{ip}/events")
def ip_events(ip: str, request: Request, conn=Depends(_db),
              limit: int = Query(100, ge=1, le=500),
              range: Literal["1h", "24h", "7d", "30d", "all"] = "7d"):
    canon = _canonical_ip(ip)
    span = RANGES[range]
    since = 0.0 if span is None else time.time() - span
    rows = conn.execute(
        "SELECT ts, host, method, uri, status, duration, size, ua FROM events "
        "WHERE ip=? AND ts>=? ORDER BY ts DESC LIMIT ?",
        (canon, since, limit),
    ).fetchall()
    return {"ip": canon, "items": [dict(r) for r in rows]}


# ---- blocks -----------------------------------------------------------------

class BlockIn(BaseModel):
    ip: str = Field(min_length=1, max_length=49)
    note: str = Field(default="", max_length=200)

    @field_validator("note")
    @classmethod
    def _strip_note(cls, v: str) -> str:
        return v.strip()


@protected.get("/blocks")
def list_blocks(request: Request, conn=Depends(_db)):
    rows = conn.execute("SELECT ip, note, created_at FROM blocks ORDER BY created_at DESC").fetchall()
    return {"items": [dict(r) for r in rows]}


def _apply_blocks(request: Request, conn, mutate) -> None:
    """Under the block lock: compute the new set, apply it, then update the database.

    The database changes only after a successful reload (see instructions: mark an IP
    as blocked only after a successful reload).
    """
    c = ctx(request)
    with c.block_lock:
        current = [r["ip"] for r in conn.execute("SELECT ip FROM blocks").fetchall()]
        new_set = mutate(set(current))
        try:
            message = c.blocker.apply(sorted(new_set))
        except BlockError as exc:
            meta_set(conn, "last_block_error", {"at": time.time(), "message": str(exc)})
            raise HTTPException(status_code=409, detail=str(exc))
        meta_set(conn, "last_block_error", None)
        meta_set(conn, "last_reload", {"at": time.time(), "message": message})
        return new_set


@protected.post("/blocks", status_code=201)
def add_block(body: BlockIn, request: Request, conn=Depends(_db)):
    try:
        canon = ctx(request).blocker.normalize(body.ip)
    except BlockError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    existing = conn.execute("SELECT 1 FROM blocks WHERE ip=?", (canon,)).fetchone()
    if existing:
        conn.execute("UPDATE blocks SET note=? WHERE ip=?", (body.note, canon))
        return {"ip": canon, "note": body.note, "already_blocked": True}

    def add(s: set[str]) -> set[str]:
        s.add(canon)
        return s

    _apply_blocks(request, conn, add)
    conn.execute("INSERT INTO blocks (ip, note, created_at) VALUES (?, ?, ?)",
                 (canon, body.note, time.time()))
    return {"ip": canon, "note": body.note, "already_blocked": False}


@protected.delete("/blocks/{ip:path}")
def remove_block(ip: str, request: Request, conn=Depends(_db)):
    # Removal only canonicalises and matches a stored entry. It does not re-run the
    # block rules, so an allowlist change made later cannot make a block impossible to lift.
    try:
        net = ipaddress.ip_network(ip.strip(), strict=False)
    except ValueError:
        raise HTTPException(status_code=400, detail="Not an IP address or CIDR range")
    # Single hosts are stored as plain addresses (see Blocker.normalize).
    canon = str(net.network_address) if net.prefixlen == net.max_prefixlen else net.with_prefixlen

    def remove(s: set[str]) -> set[str]:
        if canon not in s:
            raise HTTPException(status_code=404, detail="Not blocked")
        s.discard(canon)
        return s

    _apply_blocks(request, conn, remove)
    conn.execute("DELETE FROM blocks WHERE ip=?", (canon,))
    return {"ip": canon, "blocked": False}


# ---- status and refresh -----------------------------------------------------

@protected.get("/status")
def get_status(request: Request, conn=Depends(_db)):
    c = ctx(request)
    return {
        "last_poll": meta_get(conn, "last_poll"),
        "last_poll_files": meta_get(conn, "last_poll_files"),
        "last_error": meta_get(conn, "last_error"),
        "bad_lines": meta_get(conn, "bad_lines", 0),
        "poll_seconds": c.settings.poll_seconds,
        "retention_days": c.settings.retention_days,
        "reload_file": c.blocker.read_status(),
        "last_reload": meta_get(conn, "last_reload"),
        "last_block_error": meta_get(conn, "last_block_error"),
        "server_time": time.time(),
    }


@protected.post("/refresh", status_code=202)
def refresh(request: Request):
    ctx(request).poller.refresh()
    return {"queued": True}


router.include_router(protected)
