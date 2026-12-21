"""Configuration from environment variables only.

The API key is wrapped in :class:`Secret` so that ``repr``/``str`` of the settings (in a
log line, a traceback, a debugger) never shows the value. Error messages never echo
``OPS_MONITOR_URL`` either, because a mistyped URL could carry credentials.
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlsplit

DEFAULT_TIMEOUT = 15.0
DEFAULT_DISK_PERCENT = 75.0
DEFAULT_MEMORY_PERCENT = 90.0
DEFAULT_SSL_DAYS = 30
DEFAULT_STALE_MINUTES = 15
_LOCAL_HOSTS = ("localhost", "127.0.0.1", "::1")


class ConfigError(Exception):
    """Invalid or missing configuration. The message is safe to show (no secret values)."""


class Secret:
    """A string that never shows its value in ``repr``/``str``."""

    __slots__ = ("_value",)

    def __init__(self, value: str) -> None:
        self._value = value

    def get(self) -> str:
        return self._value

    def __repr__(self) -> str:
        return "Secret('***')"

    __str__ = __repr__


@dataclass(frozen=True)
class Thresholds:
    """When a site "needs attention" (see ``attention.py``)."""

    disk_percent: float = DEFAULT_DISK_PERCENT
    memory_percent: float = DEFAULT_MEMORY_PERCENT
    ssl_days: int = DEFAULT_SSL_DAYS
    stale_minutes: int = DEFAULT_STALE_MINUTES


@dataclass(frozen=True)
class Settings:
    base_url: str
    api_key: Secret = field(repr=False)
    ca_file: Path | None = None
    timeout: float = DEFAULT_TIMEOUT
    thresholds: Thresholds = field(default_factory=Thresholds)


def _number(env: Mapping[str, str], name: str, default: float, *, minimum: float, maximum: float) -> float:
    raw = env.get(name, "").strip()
    if not raw:
        return default
    try:
        value = float(raw.replace(",", "."))
    except ValueError:
        raise ConfigError(f"{name} musi być liczbą") from None
    if not minimum <= value <= maximum:
        raise ConfigError(f"{name} musi być w zakresie {minimum:g}–{maximum:g}")
    return value


def validate_base_url(raw: str) -> str:
    """Return the normalized base URL or raise :class:`ConfigError` (without echoing *raw*)."""
    try:
        parts = urlsplit(raw.strip())
        host = parts.hostname
    except ValueError:
        raise ConfigError("OPS_MONITOR_URL nie jest poprawnym adresem URL") from None
    if parts.scheme not in ("https", "http") or not host:
        raise ConfigError("OPS_MONITOR_URL musi mieć postać https://host[:port]")
    if parts.username or parts.password or "@" in parts.netloc:
        raise ConfigError("OPS_MONITOR_URL nie może zawierać danych uwierzytelniających (user:hasło@)")
    if parts.query or parts.fragment:
        raise ConfigError("OPS_MONITOR_URL nie może zawierać query stringu ani fragmentu")
    if parts.scheme == "http" and host not in _LOCAL_HOSTS:
        raise ConfigError("OPS_MONITOR_URL musi używać https (http dozwolone tylko dla localhost)")
    return f"{parts.scheme}://{parts.netloc}{parts.path.rstrip('/')}"


def load_settings(env: Mapping[str, str] | None = None) -> Settings:
    env = os.environ if env is None else env
    url = env.get("OPS_MONITOR_URL", "").strip()
    if not url:
        raise ConfigError("Brak zmiennej OPS_MONITOR_URL")
    key = env.get("OPS_MONITOR_API_KEY", "").strip()
    if not key:
        raise ConfigError("Brak zmiennej OPS_MONITOR_API_KEY")
    if any(c.isspace() for c in key):
        raise ConfigError("OPS_MONITOR_API_KEY zawiera białe znaki")
    ca_raw = env.get("OPS_MONITOR_CA_FILE", "").strip()
    return Settings(
        base_url=validate_base_url(url),
        api_key=Secret(key),
        ca_file=Path(ca_raw).expanduser() if ca_raw else None,
        timeout=_number(env, "OPS_MONITOR_TIMEOUT", DEFAULT_TIMEOUT, minimum=1, maximum=120),
        thresholds=Thresholds(
            disk_percent=_number(env, "OPS_MONITOR_DISK_PERCENT", DEFAULT_DISK_PERCENT, minimum=1, maximum=100),
            memory_percent=_number(env, "OPS_MONITOR_MEMORY_PERCENT", DEFAULT_MEMORY_PERCENT, minimum=1, maximum=100),
            ssl_days=int(_number(env, "OPS_MONITOR_SSL_DAYS", DEFAULT_SSL_DAYS, minimum=1, maximum=365)),
            stale_minutes=int(_number(env, "OPS_MONITOR_STALE_MINUTES", DEFAULT_STALE_MINUTES, minimum=1, maximum=10080)),
        ),
    )
