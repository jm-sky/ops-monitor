"""The "needs attention" rules for ``ops_overview`` (pure functions, unit-tested).

Rules (thresholds in :class:`~ops_monitor_mcp.config.Thresholds`):

* health status other than ``ok``;
* system status other than ``up_to_date`` / ``outdated`` / ``reboot_required`` (e.g.
  ``failed``) — plain ``outdated`` is normal and never alarms on its own;
* system: reboot required, ``security_updates`` > 0, disk ≥ threshold, memory ≥ threshold;
* ssl: ``days_remaining`` < threshold, or status other than ``ok``;
* the newest snapshot of a type older than ``stale_minutes`` (polling intervals are not in
  the external API, so this is a fixed, configurable value);
* no snapshot while the site has the matching URL (health / system);
* details could not be fetched (disk, updates and certificate are then unknown).

Disabled sites are not evaluated. A missing ``last_activity`` never alarms.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

from .config import Thresholds
from .render import as_number, format_age, format_percent, get_path, parse_dt, plural, status_text

SYSTEM_STATUSES_HANDLED = ("up_to_date", "outdated", "reboot_required")


def _snapshot_data(detail: dict[str, Any] | None, key: str) -> dict[str, Any]:
    data = get_path(detail, key, "data") if detail else None
    return data if isinstance(data, dict) else {}


def _stale(snapshot: dict[str, Any], now: datetime, thresholds: Thresholds) -> timedelta | None:
    polled = parse_dt(snapshot.get("polledAt"))
    if polled is None:
        return None
    age = now - polled
    return age if age > timedelta(minutes=thresholds.stale_minutes) else None


def needs_details(site: dict[str, Any]) -> bool:
    """Disk, updates, reboot and certificate days are only in ``/external/sites/{id}``."""
    return bool(site.get("enabled")) and (site.get("system") is not None or site.get("ssl") is not None)


def evaluate(site: dict[str, Any], detail: dict[str, Any] | None, thresholds: Thresholds, now: datetime, *, detail_failed: bool = False) -> list[str]:
    """Reasons why *site* needs attention (empty list = fine). Texts are written by this server."""
    if not site.get("enabled"):
        return []
    reasons: list[str] = []

    stale: dict[str, list[str]] = {}
    for kind, url_key in (("health", "healthUrl"), ("system", "systemUrl"), ("ssl", None)):
        snapshot = site.get(kind)
        if not isinstance(snapshot, dict):
            if url_key and site.get(url_key):
                reasons.append(f"{kind}: brak snapshotu")
            continue
        age = _stale(snapshot, now, thresholds)
        if age is not None:
            stale.setdefault(format_age(age), []).append(kind)
    reasons.extend(f"ostatni poll {age} temu ({', '.join(kinds)})" for age, kinds in stale.items())

    health = site.get("health")
    if isinstance(health, dict) and health.get("status") != "ok":
        reasons.append(f"health: {status_text(health.get('status'))}")

    system = site.get("system")
    if isinstance(system, dict):
        status = system.get("status")
        if status not in SYSTEM_STATUSES_HANDLED:
            reasons.append(f"system: {status_text(status)}")
        data = _snapshot_data(detail, "systemSnapshot")
        if status == "reboot_required" or data.get("reboot_required") is True:
            reasons.append("wymaga restartu")
        security = as_number(data.get("security_updates"))
        if security is not None and security > 0:
            n = int(security)
            reasons.append(f"{n} {plural(n, 'aktualizacja', 'aktualizacje', 'aktualizacji')} bezpieczeństwa")
        disk = as_number(get_path(data, "disk", "percent"))
        if disk is not None and disk >= thresholds.disk_percent:
            reasons.append(f"dysk {format_percent(disk)}")
        memory = as_number(get_path(data, "memory", "percent"))
        if memory is not None and memory >= thresholds.memory_percent:
            reasons.append(f"pamięć {format_percent(memory)}")

    ssl = site.get("ssl")
    if isinstance(ssl, dict):
        days = as_number(_snapshot_data(detail, "sslSnapshot").get("days_remaining"))
        days_alarm = days is not None and days < thresholds.ssl_days
        if days is not None and days_alarm:
            n = int(days)
            reasons.append("certyfikat SSL wygasł" if n < 0 else f"certyfikat SSL wygasa za {n} {plural(n, 'dzień', 'dni', 'dni')}")
        if ssl.get("status") != "ok" and not days_alarm:
            reasons.append(f"ssl: {status_text(ssl.get('status'))}")

    if detail_failed and needs_details(site):
        reasons.append("nie udało się pobrać szczegółów (dysk, aktualizacje, SSL nieznane)")
    return reasons
