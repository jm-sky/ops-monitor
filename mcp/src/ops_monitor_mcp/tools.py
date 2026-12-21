"""Tool logic, independent of the MCP layer: fetch from Ops Monitor, return compact text.

Every function returns plain text built by :mod:`ops_monitor_mcp.render` rules, or raises
:class:`~ops_monitor_mcp.client.OpsMonitorError` with a message safe to show.
"""

from __future__ import annotations

import uuid
from collections import Counter
from datetime import UTC, datetime
from typing import Any

import anyio

from .attention import evaluate, needs_details
from .client import MSG_BAD_BODY, PACKAGE_UPDATES_PATH, OpsMonitorClient, OpsMonitorError, history_path, site_path, sites_path
from .config import Thresholds
from .render import (
    as_number,
    clean_label,
    format_age,
    format_dt,
    format_percent,
    get_path,
    parse_dt,
    plural,
    render_data,
    safe_token,
    service_text_lines,
    status_text,
    truncate,
    untrusted_block,
    untrusted_value,
)
from .sites import resolve_site

DETAIL_CONCURRENCY = 5
HISTORY_MAX_LIMIT = 50
PACKAGES_MAX_LIMIT = 100
MAX_LISTED_SITES = 40
MAX_UNTRUSTED_GROUPS = 5
MAX_PACKAGES_PER_EVENT = 15

MSG_PACKAGES_SCOPE = "Klucz API nie ma zakresu read:package-updates (albo jest nieprawidłowy lub wygasły), więc historia aktualizacji pakietów " "jest niedostępna. To nie jest awaria Ops Monitor: admin może utworzyć klucz z tym zakresem."
FOOTER = "Źródło: Ops Monitor /api/monitor/external (czasy w UTC)."
PACKAGES_FOOTER = "Źródło: Ops Monitor /api/monitor/package-updates (czasy w UTC)."


def _now(now: datetime | None) -> datetime:
    return now or datetime.now(UTC)


def _sites_list(payload: Any) -> list[dict[str, Any]]:
    if not isinstance(payload, list):
        raise OpsMonitorError(MSG_BAD_BODY, "invalid")
    return [s for s in payload if isinstance(s, dict) and s.get("id")]


def _site_ref(site: dict[str, Any]) -> str:
    env = site.get("environment")
    return f"{clean_label(site.get('name'))} ({clean_label(env, 20)})" if env else clean_label(site.get("name"))


def _newest_poll(site: dict[str, Any]) -> datetime | None:
    times = [parse_dt(get_path(site, kind, "polledAt")) for kind in ("health", "system", "ssl")]
    known = [t for t in times if t is not None]
    return max(known) if known else None


# --------------------------------------------------------------------------- ops_overview


async def ops_overview(client: OpsMonitorClient, thresholds: Thresholds, now: datetime | None = None) -> str:
    now = _now(now)
    sites = sorted(_sites_list(await client.get_json(sites_path())), key=lambda s: str(s.get("name", "")).casefold())
    details: dict[str, dict[str, Any]] = {}
    failed: set[str] = set()
    limiter = anyio.CapacityLimiter(DETAIL_CONCURRENCY)

    async def fetch(site: dict[str, Any]) -> None:
        site_id = str(site["id"])
        async with limiter:
            try:
                payload = await client.get_json(site_path(site_id))
            except (OpsMonitorError, ValueError):
                failed.add(site_id)
                return
        if isinstance(payload, dict):
            details[site_id] = payload
        else:
            failed.add(site_id)

    async with anyio.create_task_group() as tg:
        for site in sites:
            if needs_details(site):
                tg.start_soon(fetch, site)

    attention: list[tuple[dict[str, Any], list[str]]] = []
    for site in sites:
        site_id = str(site["id"])
        reasons = evaluate(site, details.get(site_id), thresholds, now, detail_failed=site_id in failed)
        if reasons:
            attention.append((site, reasons))

    total, flagged = len(sites), len(attention)
    disabled = sum(1 for s in sites if not s.get("enabled"))
    head = f"{total} {plural(total, 'serwis', 'serwisy', 'serwisów')}, {flagged} {plural(flagged, 'wymaga', 'wymagają', 'wymaga')} uwagi"
    head += f" (w tym {disabled} {plural(disabled, 'wyłączony', 'wyłączone', 'wyłączonych')}, nieoceniane)." if disabled else "."
    lines = [head, f"Stan na {format_dt(now)}.", ""]

    if attention:
        lines.append("Wymaga uwagi:")
        lines.extend(f"- {_site_ref(site)}: {'; '.join(reasons)}" for site, reasons in attention)
    else:
        lines.append("Wymaga uwagi: nic.")
    lines += ["", "| serwis | środ. | health | system | ssl | ostatni poll |", "|---|---|---|---|---|---|"]
    for site in sites:
        detail = details.get(str(site["id"]))
        ssl_cell = status_text(get_path(site, "ssl", "status"))
        days = as_number(get_path(detail, "sslSnapshot", "data", "days_remaining"))
        if days is not None:
            ssl_cell += f" ({int(days)} d)"
        newest = _newest_poll(site)
        if not site.get("enabled"):
            poll = "wyłączony"
        else:
            poll = format_age(now - newest) if newest else "—"
        lines.append(f"| {clean_label(site.get('name'), 40)} | {clean_label(site.get('environment'), 12)} | {status_text(get_path(site, 'health', 'status'))} " f"| {status_text(get_path(site, 'system', 'status'))} | {ssl_cell} | {poll} |")
    lines += ["", "Szczegóły: ops_site_status(site), historia: ops_snapshot_history(site, type). " + FOOTER]
    return "\n".join(lines)


# --------------------------------------------------------------------------- site lookup


async def _resolve(client: OpsMonitorClient, query: str) -> dict[str, Any] | str:
    """The site dict, or a message (not found / several candidates) to return as the result."""
    text = query.strip()
    try:
        uuid.UUID(text)
        return {"id": text}
    except ValueError:
        pass
    sites = _sites_list(await client.get_json(sites_path()))
    resolution = resolve_site(text, sites)
    if resolution.site is not None:
        return resolution.site
    shown = clean_label(text, 60)
    if resolution.candidates:
        lines = [f"Do „{shown}” pasuje kilka serwisów ({len(resolution.candidates)}). Podaj pełną nazwę lub UUID:"]
        lines.extend(f"- {_site_ref(s)} — id {clean_label(s.get('id'), 40)}" for s in resolution.candidates[:MAX_LISTED_SITES])
        return "\n".join(lines)
    names = ", ".join(clean_label(s.get("name"), 40) for s in sites[:MAX_LISTED_SITES])
    return f"Nie znaleziono serwisu pasującego do „{shown}”. Dostępne serwisy: {names or 'brak'}."


async def _get_detail(client: OpsMonitorClient, site_id: str, query: str) -> dict[str, Any] | str:
    try:
        payload = await client.get_json(site_path(site_id))
    except OpsMonitorError as exc:
        if exc.kind == "not_found":
            return f"Nie znaleziono serwisu o id „{clean_label(query, 60)}”."
        raise
    if not isinstance(payload, dict):
        raise OpsMonitorError(MSG_BAD_BODY, "invalid")
    return payload


# --------------------------------------------------------------------------- ops_site_status


def _render_snapshot(kind: str, snapshot: Any, now: datetime) -> list[str]:
    if not isinstance(snapshot, dict):
        return [f"## {kind}: brak snapshotu"]
    polled = parse_dt(snapshot.get("polledAt"))
    age = f" ({format_age(now - polled)} temu)" if polled else ""
    lines = [f"## {kind}: {status_text(snapshot.get('status'))} — poll {format_dt(polled)}{age}"]
    untrusted: list[str] = []
    lines.extend(render_data(snapshot.get("data"), untrusted))
    mismatch = [safe_token(k, 60) or "?" for k in snapshot.get("metaMismatchKeys") or []]
    if mismatch:
        lines.append(f"metaMismatchKeys (niezgodne z oczekiwanymi): {', '.join(mismatch)}")
    if snapshot.get("truncated"):
        lines.append("(dane snapshotu przycięte przez Ops Monitor — limit rozmiaru)")
    untrusted = service_text_lines(snapshot.get("serviceText")) + untrusted
    if snapshot.get("error"):
        untrusted.append(f"błąd pollu (Ops Monitor): {untrusted_value(snapshot.get('error'))}")
    block = untrusted_block(untrusted)
    if block:
        lines.append(block)
    return lines


async def ops_site_status(client: OpsMonitorClient, site: str, thresholds: Thresholds, now: datetime | None = None) -> str:
    now = _now(now)
    resolved = await _resolve(client, site)
    if isinstance(resolved, str):
        return resolved
    detail = await _get_detail(client, str(resolved["id"]), site)
    if isinstance(detail, str):
        return detail
    reasons = evaluate(detail, detail, thresholds, now)
    tags = ", ".join(clean_label(t, 30) for t in detail.get("tags") or []) or "—"
    lines = [
        f"Serwis: {clean_label(detail.get('name'))} — id {clean_label(detail.get('id'), 40)}",
        f"Środowisko: {clean_label(detail.get('environment'), 20)} · serwer: {clean_label(detail.get('serverLabel'), 40)} · IP: {clean_label(detail.get('ip'), 45)}"
        f" · włączony: {'tak' if detail.get('enabled') else 'nie'} · z internetu: {'tak' if detail.get('internetFacing') else 'nie'}",
        f"healthUrl: {clean_label(detail.get('healthUrl'), 120)} · systemUrl: {clean_label(detail.get('systemUrl'), 120)}",
        f"Tagi: {tags}",
        ("Wymaga uwagi: " + "; ".join(reasons)) if reasons else ("Wymaga uwagi: nic." if detail.get("enabled") else "Serwis wyłączony — nieoceniany."),
        "",
    ]
    for kind in ("health", "system", "ssl"):
        lines.extend(_render_snapshot(kind, detail.get(f"{kind}Snapshot"), now))
        lines.append("")
    lines.append(FOOTER)
    return "\n".join(lines)


# --------------------------------------------------------------------------- ops_snapshot_history


def _row_details(kind: str, item: dict[str, Any]) -> str:
    data = item.get("data") if isinstance(item.get("data"), dict) else {}
    parts: list[str] = []
    if kind == "system":
        disk = as_number(get_path(data, "disk", "percent"))
        memory = as_number(get_path(data, "memory", "percent"))
        security = as_number(get_path(data, "security_updates"))
        if disk is not None:
            parts.append(f"dysk {format_percent(disk)}")
        if memory is not None:
            parts.append(f"RAM {format_percent(memory)}")
        if security:
            parts.append(f"bezp. {int(security)}")
        if get_path(data, "reboot_required") is True:
            parts.append("restart")
    elif kind == "ssl":
        days = as_number(get_path(data, "days_remaining"))
        if days is not None:
            parts.append(f"{int(days)} dni")
    mismatch = [safe_token(k, 40) or "?" for k in item.get("metaMismatchKeys") or []]
    if mismatch:
        parts.append(f"meta≠ {','.join(mismatch)}")
    if item.get("error"):
        parts.append("błąd pollu")
    if item.get("serviceText"):
        parts.append("tekst serwisu ↓")
    if item.get("truncated"):
        parts.append("przycięte")
    return ", ".join(parts) or "—"


async def ops_snapshot_history(client: OpsMonitorClient, site: str, snapshot_type: str, limit: int) -> str:
    if snapshot_type not in ("health", "system", "ssl"):
        raise OpsMonitorError("Nieznany typ snapshotu (dozwolone: health, system, ssl).", "invalid")
    limit = max(1, min(int(limit), HISTORY_MAX_LIMIT))
    resolved = await _resolve(client, site)
    if isinstance(resolved, str):
        return resolved
    site_id = str(resolved["id"])
    try:
        payload = await client.get_json(history_path(site_id, snapshot_type), {"limit": limit})
    except OpsMonitorError as exc:
        if exc.kind == "not_found":
            return f"Nie znaleziono serwisu „{clean_label(site, 60)}”."
        raise
    items = [i for i in (payload.get("items") if isinstance(payload, dict) else None) or [] if isinstance(i, dict)]
    name = clean_label(resolved.get("name") or site_id)
    if not items:
        return f"Historia {snapshot_type} dla {name}: brak snapshotów (albo serwis nie ma skonfigurowanego URL dla tego typu)."

    chronological = list(reversed(items))  # API returns newest first
    first, last = parse_dt(chronological[0].get("polledAt")), parse_dt(chronological[-1].get("polledAt"))
    lines = [
        f"Historia {snapshot_type} dla {name}: {len(items)} {plural(len(items), 'snapshot', 'snapshoty', 'snapshotów')}, " f"od {format_dt(first)} do {format_dt(last)}.",
    ]
    changes: list[str] = []
    previous: str | None = None
    for item in chronological:
        current = status_text(item.get("status"))
        if previous is not None and current != previous:
            changes.append(f"- {format_dt(parse_dt(item.get('polledAt')))}: {previous} → {current}")
        previous = current
    if changes:
        lines.append(f"Zmiany statusu (chronologicznie, {len(changes)}):")
        lines.extend(changes)
    else:
        lines.append(f"Brak zmian statusu w tym okresie: cały czas „{previous}”.")
    counts = Counter(status_text(i.get("status")) for i in items)
    lines.append("Rozkład: " + ", ".join(f"{status} ×{n}" for status, n in counts.most_common()))
    lines.append(f"Obecny status: {status_text(items[0].get('status'))}.")
    lines += ["", "| czas (UTC) | status | szczegóły |", "|---|---|---|"]
    groups: dict[tuple[str, ...], list[str]] = {}
    for item in items:
        polled = parse_dt(item.get("polledAt"))
        stamp = polled.astimezone(UTC).strftime("%m-%d %H:%M") if polled else "—"
        lines.append(f"| {stamp} | {status_text(item.get('status'))} | {_row_details(snapshot_type, item)} |")
        text = service_text_lines(item.get("serviceText"))
        if item.get("error"):
            text.append(f"błąd pollu (Ops Monitor): {untrusted_value(item.get('error'))}")
        if text:
            groups.setdefault(tuple(text), []).append(stamp)
    if groups:
        lines += ["", f"Teksty serwisu (bez powtórzeń, najnowsze pierwsze, maks. {MAX_UNTRUSTED_GROUPS} wersji):"]
        block_lines: list[str] = []
        for group_text, stamps in list(groups.items())[:MAX_UNTRUSTED_GROUPS]:
            shown = ", ".join(stamps[:5]) + (f" (+{len(stamps) - 5})" if len(stamps) > 5 else "")
            block_lines.append(f"--- snapshoty: {shown}")
            block_lines.extend(group_text)
        lines.append(untrusted_block(block_lines, max_chars=3000))
    lines += ["", FOOTER]
    return "\n".join(lines)


# --------------------------------------------------------------------------- ops_package_updates


def _parse_date_param(value: str | None, name: str) -> datetime | None:
    if value is None or not value.strip():
        return None
    parsed = parse_dt(value.strip())
    if parsed is None:
        raise OpsMonitorError(f"Parametr „{name}” musi być datą ISO 8601 (np. 2026-12-01 albo 2026-12-01T08:00:00Z).", "invalid")
    return parsed


def _format_duration(seconds: Any) -> str:
    value = as_number(seconds)
    if value is None:
        return "—"
    return f"{int(value)} s" if value < 120 else f"{int(value // 60)} min"


async def ops_package_updates(
    client: OpsMonitorClient,
    site: str | None = None,
    date_from: str | None = None,
    date_to: str | None = None,
    include_automatic: bool = False,
    limit: int = 30,
) -> str:
    started_from, started_to = _parse_date_param(date_from, "from"), _parse_date_param(date_to, "to")
    if started_from and started_to and started_from > started_to:
        raise OpsMonitorError("Parametr „from” nie może być późniejszy niż „to”.", "invalid")
    limit = max(1, min(int(limit), PACKAGES_MAX_LIMIT))
    params: dict[str, str | int | bool] = {"limit": limit, "include_automatic": include_automatic}
    site_name: str | None = None
    if site and site.strip():
        resolved = await _resolve(client, site)
        if isinstance(resolved, str):
            return resolved
        params["site_id"] = str(uuid.UUID(str(resolved["id"])))
        site_name = clean_label(resolved.get("name") or resolved["id"])
    if started_from:
        params["from"] = started_from.isoformat()
    if started_to:
        params["to"] = started_to.isoformat()
    try:
        payload = await client.get_json(PACKAGE_UPDATES_PATH, params)
    except OpsMonitorError as exc:
        if exc.kind == "unauthorized":
            raise OpsMonitorError(MSG_PACKAGES_SCOPE, "unauthorized", exc.status_code) from None
        raise
    if not isinstance(payload, dict):
        raise OpsMonitorError(MSG_BAD_BODY, "invalid")
    items = [i for i in payload.get("items") or [] if isinstance(i, dict)]
    total = as_number(payload.get("total"))
    filters = [f"serwis {site_name}" if site_name else "wszystkie serwisy"]
    if started_from:
        filters.append(f"od {format_dt(started_from)}")
    if started_to:
        filters.append(f"do {format_dt(started_to)}")
    filters.append("z automatycznymi" if include_automatic else "bez automatycznych (unattended-upgrades)")
    total_text = f", łącznie {int(total)}" if total is not None else ""
    lines = [f"Aktualizacje pakietów: pokazano {len(items)}{total_text} ({', '.join(filters)}), najnowsze pierwsze."]
    if not items:
        lines += ["", PACKAGES_FOOTER]
        return "\n".join(lines)
    lines += ["", "| start (UTC) | serwis | auto | czas | pakiety |", "|---|---|---|---|---|"]
    untrusted: list[str] = []
    for item in items:
        started = format_dt(parse_dt(item.get("startedAt")))
        raw_packages = item.get("packages")
        packages: dict[str, Any] = raw_packages if isinstance(raw_packages, dict) else {}
        counts = [f"{safe_token(action, 20) or 'inne'} {len(pkgs)}" for action, pkgs in packages.items() if isinstance(pkgs, list)]
        lines.append(f"| {started} | {clean_label(item.get('siteName'), 40)} | {'tak' if item.get('automatic') else 'nie'} " f"| {_format_duration(item.get('durationSeconds'))} | {', '.join(counts) or '—'} |")
        detail = [f"--- {started} {clean_label(item.get('siteName'), 40)}"]
        if item.get("requestedBy"):
            detail.append(f"requestedBy: {untrusted_value(item.get('requestedBy'))}")
        if item.get("commandline"):
            detail.append(f"commandline: {untrusted_value(item.get('commandline'))}")
        for action, pkgs in packages.items():
            if not isinstance(pkgs, list):
                continue
            names = []
            for pkg in pkgs[:MAX_PACKAGES_PER_EVENT]:
                if isinstance(pkg, dict):
                    versions = "→".join(str(v) for v in (pkg.get("from_version"), pkg.get("to_version")) if v)
                    names.append(f"{pkg.get('name')} {versions}".strip())
            more = f" (+{len(pkgs) - MAX_PACKAGES_PER_EVENT})" if len(pkgs) > MAX_PACKAGES_PER_EVENT else ""
            detail.append(truncate(f"{action}: {', '.join(names)}{more}", 600))
        untrusted.extend(detail)
    lines += ["", "Szczegóły (polecenia i pakiety pochodzą z historii apt monitorowanych serwerów):", untrusted_block(untrusted, max_chars=4000)]
    lines += ["", PACKAGES_FOOTER]
    return "\n".join(lines)
