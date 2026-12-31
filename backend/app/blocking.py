"""Blocklist management: validate, write atomically, wait for Caddy reload, roll back.

The app owns <blocklist_dir>/blocked.caddy. Only parsed addresses are written, so
no user text ever reaches the Caddyfile (no config injection).

Reload protocol (host side, see host/caddy-blocklist.service):
  the systemd path unit notices blocked.caddy changed and runs a oneshot service that
  validates the Caddyfile, reloads Caddy, and writes reload.status in the same
  directory as key=value lines:
      status=ok|error
      sha256=<hex of the blocklist file that was applied>
      message=<one line, no secrets>
"""
from __future__ import annotations

import hashlib
import ipaddress
import os
import tempfile
import threading
import time
from pathlib import Path
from typing import Iterable

from .config import Settings

PLACEHOLDER = "192.0.2.1"  # documentation-only address; keeps the list non-empty

# Private and reserved space that must never be blocked (would lock out the LAN or
# the host). Documentation ranges (192.0.2.0/24, 198.51.100.0/24, 203.0.113.0/24)
# are deliberately NOT listed, so test addresses can be blocked.
_REFUSED_V4 = [ipaddress.ip_network(n) for n in (
    "0.0.0.0/8", "10.0.0.0/8", "100.64.0.0/10", "127.0.0.0/8", "169.254.0.0/16",
    "172.16.0.0/12", "192.168.0.0/16", "224.0.0.0/4", "240.0.0.0/4",
)]
_REFUSED_V6 = [ipaddress.ip_network(n) for n in (
    "::/128", "::1/128", "fc00::/7", "fe80::/10", "ff00::/8",
)]


class BlockError(Exception):
    """User-facing error (validation, reload failure, timeout)."""


def _read(path: Path) -> bytes | None:
    try:
        return path.read_bytes()
    except FileNotFoundError:
        return None


def _atomic_write(path: Path, data: bytes, mode: int = 0o644) -> None:
    """Write via a temp file in the same directory, fsync, then rename."""
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=path.name + ".", suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.chmod(tmp, mode)  # mkstemp creates 0600; Caddy on the host must read it
        os.replace(tmp, path)
        dir_fd = os.open(str(path.parent), os.O_RDONLY)
        try:
            os.fsync(dir_fd)
        finally:
            os.close(dir_fd)
    except BaseException:
        try:
            os.unlink(tmp)
        except FileNotFoundError:
            pass
        raise


class Blocker:
    def __init__(self, settings: Settings):
        self.settings = settings
        self._lock = threading.Lock()  # serializes all writes to the blocklist
        self.settings.blocklist_dir.mkdir(parents=True, exist_ok=True)
        if _read(settings.blocklist_file) is None:
            _atomic_write(settings.blocklist_file, self.render([]).encode())

    # ---- validation -------------------------------------------------------

    def normalize(self, raw: str) -> str:
        """Return the canonical form of an IP or CIDR, or raise BlockError."""
        text = (raw or "").strip()
        if not text or len(text) > 49 or any(c.isspace() for c in text):
            raise BlockError("Enter one IP address or CIDR range.")
        try:
            if "/" in text:
                net = ipaddress.ip_network(text, strict=True)
            else:
                addr = ipaddress.ip_address(text)
                net = ipaddress.ip_network(addr)
        except ValueError:
            raise BlockError(f"{text!r} is not a valid IP address or CIDR range.")

        if net.version == 4:
            if net.prefixlen < self.settings.min_prefix_v4:
                raise BlockError(f"Ranges broader than /{self.settings.min_prefix_v4} are not allowed.")
            refused = _REFUSED_V4
        else:
            if net.prefixlen < self.settings.min_prefix_v6:
                raise BlockError(f"IPv6 ranges broader than /{self.settings.min_prefix_v6} are not allowed.")
            refused = _REFUSED_V6

        for r in refused:
            if net.overlaps(r):
                raise BlockError("Private, loopback and link-local addresses cannot be blocked.")
        if net.is_multicast or net.is_unspecified:
            raise BlockError("Multicast and unspecified addresses cannot be blocked.")

        for allowed in self.settings.allowlist:
            allowed_net = ipaddress.ip_network(allowed, strict=False)
            if net.overlaps(allowed_net):
                raise BlockError(f"{text} overlaps the ALLOWLIST entry {allowed}.")

        if str(net.network_address) == PLACEHOLDER and net.prefixlen == 32:
            raise BlockError("That address is the reserved placeholder.")

        return str(net.network_address) if net.prefixlen == net.max_prefixlen else net.with_prefixlen

    # ---- rendering --------------------------------------------------------

    def render(self, entries: Iterable[str]) -> str:
        ips = sorted({PLACEHOLDER, *entries}, key=lambda s: (ipaddress.ip_network(s, strict=False).version,
                                                             ipaddress.ip_network(s, strict=False)))
        return (
            "(blocklist) {\n"
            f"    @blocked client_ip {' '.join(ips)}\n"
            "    abort @blocked\n"
            "}\n"
        )

    # ---- reload status ----------------------------------------------------

    def read_status(self) -> dict | None:
        path = self.settings.reload_status_file
        try:
            raw = path.read_text()
            mtime = path.stat().st_mtime
        except FileNotFoundError:
            return None
        out: dict = {"mtime": mtime}
        for line in raw.splitlines():
            key, _, value = line.partition("=")
            if key in ("status", "sha256", "message"):
                out[key] = value.strip()
        return out

    def _wait_for_reload(self, sha: str, since: float, timeout: float | None = None) -> tuple[bool, str]:
        deadline = time.monotonic() + (self.settings.reload_timeout if timeout is None else timeout)
        while True:
            st = self.read_status()
            if st and st.get("sha256") == sha and st["mtime"] >= since:
                ok = st.get("status") == "ok"
                return ok, st.get("message") or ("reloaded" if ok else "reload failed")
            if time.monotonic() >= deadline:
                return False, "timed out waiting for Caddy to reload the blocklist"
            time.sleep(0.5)

    # ---- apply ------------------------------------------------------------

    def apply(self, entries: Iterable[str]) -> str:
        """Make the blocklist equal `entries`. Returns the reload message.

        Raises BlockError after restoring the previous file if validation or the
        reload fails. Callers must update the database only after this returns.
        """
        new_text = self.render(entries)
        new_bytes = new_text.encode()
        new_sha = hashlib.sha256(new_bytes).hexdigest()

        with self._lock:
            s = self.settings
            old_bytes = _read(s.blocklist_file) or b""
            if old_bytes == new_bytes:
                return "no change"

            _atomic_write(s.blocklist_prev_file, old_bytes)  # keep the previous version
            since = time.time()
            _atomic_write(s.blocklist_file, new_bytes)

            ok, message = self._wait_for_reload(new_sha, since)
            if ok:
                return message

            # Roll back to the previous file so the running config matches what we know.
            _atomic_write(s.blocklist_file, old_bytes)
            rollback_since = time.time()
            old_sha = hashlib.sha256(old_bytes).hexdigest()
            # Short confirmation window: keeps the HTTP request from hanging for two timeouts.
            rb_ok, rb_msg = self._wait_for_reload(old_sha, rollback_since, timeout=min(10.0, s.reload_timeout))
            note = "previous blocklist restored" if rb_ok else f"restore may not have reloaded: {rb_msg}"
            raise BlockError(f"{message}. {note}.")
