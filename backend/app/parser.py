"""Parse Caddy JSON access-log lines. Pure functions, no I/O.

Only lines whose `logger` starts with `http.log.access` are access events.
Other log lines are ignored (returns None). Malformed access lines raise BadLine.
"""
from __future__ import annotations

import ipaddress
import json
import math
import re
from dataclasses import dataclass
from typing import Any

ACCESS_LOGGER_PREFIX = "http.log.access"
MAX_URI = 2048
MAX_UA = 512
MAX_HOST = 255

# Path segments this long and made only of token characters are treated as
# secrets (e.g. Home Assistant webhook ids) and replaced before storage.
_SECRET_SEGMENT = re.compile(r"^[A-Za-z0-9_\-]{32,}$")
_CONTROL = re.compile(r"[\x00-\x1f\x7f]")


class BadLine(ValueError):
    """An access-log line that is present but cannot be used."""


@dataclass(frozen=True)
class AccessEvent:
    ts: float
    ip: str
    host: str
    method: str
    uri: str
    status: int
    duration: float
    size: int
    ua: str


def sanitize_uri(raw: str, redact_secrets: bool = True) -> str:
    """Drop query string and fragment; optionally redact token-like path segments."""
    path = raw.split("#", 1)[0].split("?", 1)[0]
    path = _CONTROL.sub("?", path)[:MAX_URI]
    if redact_secrets:
        path = "/".join(
            "<redacted>" if _SECRET_SEGMENT.match(seg) else seg for seg in path.split("/")
        )
    return path


def _text(value: Any, limit: int) -> str:
    if not isinstance(value, str):
        return ""
    return _CONTROL.sub("?", value)[:limit]


def _number(value: Any, name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise BadLine(f"{name} is not a number")
    if not math.isfinite(value):
        raise BadLine(f"{name} is not finite")
    return float(value)


def _user_agent(headers: Any) -> str:
    if not isinstance(headers, dict):
        return ""
    for key, values in headers.items():
        if isinstance(key, str) and key.lower() == "user-agent":
            if isinstance(values, list) and values:
                return _text(values[0], MAX_UA)
            return _text(values, MAX_UA)
    return ""


def parse_line(line: bytes | str, redact_secrets: bool = True) -> AccessEvent | None:
    """Return an AccessEvent, None for non-access lines or blank lines, or raise BadLine."""
    if isinstance(line, bytes):
        try:
            line = line.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise BadLine("line is not valid UTF-8") from exc
    text = line.strip()
    if not text:
        return None
    try:
        obj = json.loads(text)
    except json.JSONDecodeError as exc:
        raise BadLine(f"invalid JSON: {exc.msg}") from exc
    if not isinstance(obj, dict):
        raise BadLine("line is not a JSON object")

    logger = obj.get("logger")
    if not isinstance(logger, str) or not logger.startswith(ACCESS_LOGGER_PREFIX):
        return None

    req = obj.get("request")
    if not isinstance(req, dict):
        raise BadLine("access line has no request object")

    raw_ip = req.get("client_ip")
    if not isinstance(raw_ip, str):
        raise BadLine("request.client_ip missing")
    try:
        ip = str(ipaddress.ip_address(raw_ip.strip()))
    except ValueError as exc:
        raise BadLine("request.client_ip is not an IP address") from exc

    ts = _number(obj.get("ts"), "ts")
    status = _number(obj.get("status"), "status")
    duration = _number(obj.get("duration", 0), "duration")
    size = _number(obj.get("size", 0), "size")
    if not 100 <= status <= 599 or int(status) != status:
        raise BadLine("status out of range")
    if duration < 0 or size < 0:
        raise BadLine("negative duration or size")

    uri = req.get("uri", "")
    return AccessEvent(
        ts=ts,
        ip=ip,
        host=_text(req.get("host"), MAX_HOST).lower(),
        method=_text(req.get("method"), 16).upper(),
        uri=sanitize_uri(uri if isinstance(uri, str) else "", redact_secrets),
        status=int(status),
        duration=duration,
        size=int(size),
        ua=_user_agent(req.get("headers")),
    )
