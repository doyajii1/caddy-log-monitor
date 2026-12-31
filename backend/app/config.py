"""Runtime configuration, read from environment variables."""
from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from typing import Mapping


class ConfigError(RuntimeError):
    """Raised when the configuration is invalid; the app refuses to start."""


def _int(env: Mapping[str, str], name: str, default: int, minimum: int, maximum: int) -> int:
    raw = env.get(name, "").strip()
    if not raw:
        return default
    try:
        value = int(raw)
    except ValueError as exc:
        raise ConfigError(f"{name} must be an integer, got {raw!r}") from exc
    if not minimum <= value <= maximum:
        raise ConfigError(f"{name} must be between {minimum} and {maximum}, got {value}")
    return value


def _bool(env: Mapping[str, str], name: str, default: bool) -> bool:
    raw = env.get(name, "").strip().lower()
    if not raw:
        return default
    return raw in {"1", "true", "yes", "on"}


@dataclass(frozen=True)
class Settings:
    admin_password: str
    log_glob: str = "/var/log/caddy/*.log"
    data_dir: Path = Path("/data")
    blocklist_dir: Path = Path("/etc/caddy/blocklist")
    static_dir: Path | None = None
    poll_seconds: int = 300
    retention_days: int = 30
    reload_timeout: float = 60.0
    allowlist: tuple[str, ...] = ()
    min_prefix_v4: int = 16
    min_prefix_v6: int = 32
    cookie_secure: bool = False
    session_hours: int = 12
    redact_path_secrets: bool = True

    @property
    def db_path(self) -> Path:
        return self.data_dir / "monitor.db"

    @property
    def blocklist_file(self) -> Path:
        return self.blocklist_dir / "blocked.caddy"

    @property
    def blocklist_prev_file(self) -> Path:
        return self.blocklist_dir / "blocked.caddy.prev"

    @property
    def reload_status_file(self) -> Path:
        return self.blocklist_dir / "reload.status"

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> "Settings":
        env = os.environ if env is None else env
        password = env.get("ADMIN_PASSWORD", "")
        if not password.strip():
            raise ConfigError("ADMIN_PASSWORD is not set. Put it in .env (see .env.example).")
        if len(password) < 8 or password.startswith("change-me"):
            raise ConfigError("ADMIN_PASSWORD must be at least 8 characters and not the example value.")

        static = env.get("STATIC_DIR", "").strip()
        allow = tuple(x.strip() for x in env.get("ALLOWLIST", "").split(",") if x.strip())
        return cls(
            admin_password=password,
            log_glob=env.get("LOG_GLOB", "/var/log/caddy/*.log"),
            data_dir=Path(env.get("DATA_DIR", "/data")),
            blocklist_dir=Path(env.get("BLOCKLIST_DIR", "/etc/caddy/blocklist")),
            static_dir=Path(static) if static else None,
            poll_seconds=_int(env, "POLL_SECONDS", 300, 5, 86400),
            retention_days=_int(env, "RETENTION_DAYS", 30, 1, 3650),
            reload_timeout=float(_int(env, "RELOAD_TIMEOUT_SECONDS", 60, 1, 600)),
            allowlist=allow,
            min_prefix_v4=_int(env, "MIN_PREFIX_V4", 16, 8, 32),
            min_prefix_v6=_int(env, "MIN_PREFIX_V6", 32, 16, 128),
            cookie_secure=_bool(env, "COOKIE_SECURE", False),
            session_hours=_int(env, "SESSION_HOURS", 12, 1, 720),
            redact_path_secrets=_bool(env, "REDACT_PATH_SECRETS", True),
        )
