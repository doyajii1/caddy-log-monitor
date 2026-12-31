import hashlib
import threading
import time
from pathlib import Path

import pytest

from app.blocking import BlockError, Blocker
from app.config import Settings

PW = "correct-horse-battery"


def settings_for(tmp_path: Path, **over) -> Settings:
    base = dict(admin_password=PW, data_dir=tmp_path / "data",
                blocklist_dir=tmp_path / "blocklist", reload_timeout=3.0)
    base.update(over)
    return Settings(**base)


class FakeCaddy:
    """Stands in for the host path unit + oneshot service.

    Watches blocked.caddy and writes reload.status. Returns "error" when the file
    contains `fail_marker`, and stays silent when `silent` is set (to test timeout).
    """

    def __init__(self, s: Settings, fail_marker: str | None = None, silent: bool = False):
        self.s, self.fail_marker, self.silent = s, fail_marker, silent
        self.stop = threading.Event()
        self.thread = threading.Thread(target=self._run, daemon=True)

    def _run(self):
        last = None
        while not self.stop.is_set():
            try:
                data = self.s.blocklist_file.read_bytes()
            except FileNotFoundError:
                data = b""
            if data != last and not self.silent:
                last = data
                sha = hashlib.sha256(data).hexdigest()
                failed = self.fail_marker is not None and self.fail_marker.encode() in data
                status = "error" if failed else "ok"
                msg = "caddy validate failed" if failed else "reloaded"
                tmp = self.s.reload_status_file.with_suffix(".tmp")
                tmp.write_text(f"status={status}\nsha256={sha}\nmessage={msg}\n")
                tmp.replace(self.s.reload_status_file)
            time.sleep(0.05)

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *exc):
        self.stop.set()
        self.thread.join(timeout=2)


@pytest.fixture
def cfg(tmp_path):
    return settings_for(tmp_path)


# ---- validation -------------------------------------------------------------

@pytest.mark.parametrize("raw,expected", [
    ("203.0.113.5", "203.0.113.5"),
    ("203.0.113.0/24", "203.0.113.0/24"),
    ("2001:db8::1", "2001:db8::1"),
    ("2001:db8::/32", "2001:db8::/32"),
    ("  198.51.100.9  ", "198.51.100.9"),
])
def test_valid_entries_are_canonicalised(cfg, raw, expected):
    assert Blocker(cfg).normalize(raw) == expected


@pytest.mark.parametrize("raw", [
    "", "not-an-ip", "203.0.113.5; abort", "203.0.113.5\nhandle", "203.0.113.0/33",
    "203.0.113.0/8",           # broader than /16
    "2001:db8::/16",           # broader than /32
    "10.1.2.3", "192.168.0.10", "172.20.1.1", "127.0.0.1", "169.254.4.4",
    "100.64.1.1", "fe80::1", "::1", "fd00::5", "224.0.0.1",
    "0.0.0.0", "::",
])
def test_refused_entries(cfg, raw):
    with pytest.raises(BlockError):
        Blocker(cfg).normalize(raw)


def test_allowlist_blocks_overlap(tmp_path):
    s = settings_for(tmp_path, allowlist=("203.0.113.0/24",))
    with pytest.raises(BlockError):
        Blocker(s).normalize("203.0.113.5")
    assert Blocker(s).normalize("198.51.100.5") == "198.51.100.5"


def test_placeholder_cannot_be_blocked(cfg):
    with pytest.raises(BlockError):
        Blocker(cfg).normalize("192.0.2.1")


def test_render_contains_only_parsed_forms_and_placeholder(cfg):
    text = Blocker(cfg).render(["203.0.113.5", "2001:db8::1"])
    assert text == (
        "(blocklist) {\n"
        "    @blocked client_ip 192.0.2.1 203.0.113.5 2001:db8::1\n"
        "    abort @blocked\n"
        "}\n"
    )


def test_initial_file_has_only_placeholder(cfg):
    Blocker(cfg)
    assert "client_ip 192.0.2.1\n" in cfg.blocklist_file.read_text()


# ---- apply, reload and rollback ---------------------------------------------

def test_apply_writes_and_waits_for_reload(cfg):
    b = Blocker(cfg)
    with FakeCaddy(cfg):
        assert b.apply(["203.0.113.5"]) == "reloaded"
    assert "203.0.113.5" in cfg.blocklist_file.read_text()
    assert cfg.blocklist_prev_file.exists()


def test_unblock_removes_entry(cfg):
    b = Blocker(cfg)
    with FakeCaddy(cfg):
        b.apply(["203.0.113.5"])
        b.apply([])
    assert "203.0.113.5" not in cfg.blocklist_file.read_text()


def test_failed_reload_restores_previous_file(cfg):
    b = Blocker(cfg)
    with FakeCaddy(cfg):
        b.apply(["203.0.113.5"])
    good = cfg.blocklist_file.read_bytes()

    with FakeCaddy(cfg, fail_marker="198.51.100.77"):
        with pytest.raises(BlockError, match="caddy validate failed"):
            b.apply(["203.0.113.5", "198.51.100.77"])
    assert cfg.blocklist_file.read_bytes() == good


def test_timeout_restores_previous_file(tmp_path):
    s = settings_for(tmp_path, reload_timeout=0.5)
    b = Blocker(s)
    with FakeCaddy(s):
        b.apply(["203.0.113.5"])
    good = s.blocklist_file.read_bytes()

    with FakeCaddy(s, silent=True):
        with pytest.raises(BlockError, match="timed out"):
            b.apply(["203.0.113.5", "198.51.100.8"])
    assert s.blocklist_file.read_bytes() == good


def test_no_change_does_not_reload(cfg):
    b = Blocker(cfg)
    with FakeCaddy(cfg):
        b.apply(["203.0.113.5"])
    # Nothing is watching now; an identical apply must return without waiting.
    assert b.apply(["203.0.113.5"]) == "no change"


def test_stale_status_with_other_sha_is_ignored(cfg):
    b = Blocker(cfg)
    cfg.blocklist_dir.mkdir(parents=True, exist_ok=True)
    cfg.reload_status_file.write_text("status=ok\nsha256=deadbeef\nmessage=old\n")
    with FakeCaddy(cfg):
        assert b.apply(["203.0.113.5"]) == "reloaded"


def test_status_written_before_our_write_is_ignored(tmp_path):
    s = settings_for(tmp_path, reload_timeout=0.5)
    b = Blocker(s)
    # A status matching the sha we will write, but older than the write: must not count.
    text = b.render(["203.0.113.5"]).encode()
    s.blocklist_dir.mkdir(parents=True, exist_ok=True)
    s.reload_status_file.write_text(
        f"status=ok\nsha256={hashlib.sha256(text).hexdigest()}\nmessage=stale\n")
    old = time.time() - 100
    import os
    os.utime(s.reload_status_file, (old, old))
    with pytest.raises(BlockError):
        b.apply(["203.0.113.5"])
