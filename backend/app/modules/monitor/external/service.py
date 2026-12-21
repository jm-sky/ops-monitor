"""Build external (AI/MCP) status responses from sites and snapshots."""

import uuid

from sqlalchemy.ext.asyncio import AsyncSession

from ..db_models import SiteDB, SiteSnapshotDB
from ..repositories import SiteRepository, SnapshotRepository
from .sanitize import sanitize_snapshot_data, sanitize_text, strip_optional_url
from .schemas import (
    ExternalSiteDetail,
    ExternalSiteSummary,
    ExternalSnapshot,
    ExternalSnapshotHistory,
    ExternalSnapshotStatus,
    SnapshotType,
    UntrustedServiceText,
)

SNAPSHOT_TYPES: tuple[SnapshotType, ...] = ("health", "system", "ssl")


def _is_configured(site: SiteDB, snapshot_type: str) -> bool:
    """A snapshot is reported only while the site still has the matching URL (as in the UI)."""
    url = {"health": site.health_url, "system": site.system_url, "ssl": site.ssl_check_url}.get(snapshot_type)
    return bool(url)


def _meta_mismatch_keys(mismatches: list | None) -> list[str]:
    # Stored as "<key>: expected <value>, got <value>" — keep only the key.
    return [sanitize_text(str(item).split(":", 1)[0], 100) for item in mismatches or []]


def snapshot_status(snapshot: SiteSnapshotDB | None) -> ExternalSnapshotStatus | None:
    if snapshot is None:
        return None
    return ExternalSnapshotStatus(status=snapshot.status, polledAt=snapshot.polled_at)


def snapshot_response(snapshot: SiteSnapshotDB) -> ExternalSnapshot:
    sanitized = sanitize_snapshot_data(snapshot.raw_data)
    return ExternalSnapshot(
        id=str(snapshot.id),
        snapshotType=snapshot.snapshot_type,  # type: ignore[arg-type]
        status=snapshot.status,
        polledAt=snapshot.polled_at,
        error=sanitize_text(snapshot.error) if snapshot.error else None,
        metaMismatchKeys=_meta_mismatch_keys(snapshot.meta_mismatches),
        data=sanitized.data,
        serviceText=UntrustedServiceText(fields=sanitized.untrusted) if sanitized.untrusted else None,
        truncated=sanitized.truncated,
    )


def _site_fields(site: SiteDB) -> dict:
    """The allowlisted site fields — the only place site columns are read for this API."""
    return {
        "id": str(site.id),
        "name": site.name,
        "environment": site.environment,
        "serverLabel": site.server_label,
        "enabled": site.enabled,
        "internetFacing": site.internet_facing,
        "healthUrl": strip_optional_url(site.health_url),
        "systemUrl": strip_optional_url(site.system_url),
        "ip": site.ip,
        "tags": list(site.tags or []),
    }


def site_summary(site: SiteDB, latest: dict[str, SiteSnapshotDB]) -> ExternalSiteSummary:
    visible = {t: latest.get(t) if _is_configured(site, t) else None for t in SNAPSHOT_TYPES}
    return ExternalSiteSummary(
        **_site_fields(site),
        health=snapshot_status(visible["health"]),
        system=snapshot_status(visible["system"]),
        ssl=snapshot_status(visible["ssl"]),
    )


def site_detail(site: SiteDB, latest: dict[str, SiteSnapshotDB]) -> ExternalSiteDetail:
    visible = {t: latest.get(t) if _is_configured(site, t) else None for t in SNAPSHOT_TYPES}
    full = {t: snapshot_response(s) if s else None for t, s in visible.items()}
    return ExternalSiteDetail(
        **_site_fields(site),
        health=snapshot_status(visible["health"]),
        system=snapshot_status(visible["system"]),
        ssl=snapshot_status(visible["ssl"]),
        healthSnapshot=full["health"],
        systemSnapshot=full["system"],
        sslSnapshot=full["ssl"],
    )


class ExternalStatusService:
    def __init__(self, db: AsyncSession) -> None:
        self.sites = SiteRepository(db)
        self.snapshots = SnapshotRepository(db)

    async def list_sites(self) -> list[ExternalSiteSummary]:
        sites = await self.sites.get_all()
        latest = await self.snapshots.get_latest_for_sites([site.id for site in sites])
        return [site_summary(site, latest.get(site.id, {})) for site in sites]

    async def get_site(self, site_id: uuid.UUID) -> ExternalSiteDetail | None:
        site = await self.sites.get_by_id(site_id)
        if site is None:
            return None
        latest = (await self.snapshots.get_latest_for_sites([site.id])).get(site.id, {})
        return site_detail(site, latest)

    async def history(self, site_id: uuid.UUID, snapshot_type: SnapshotType, limit: int) -> ExternalSnapshotHistory | None:
        site = await self.sites.get_by_id(site_id)
        if site is None:
            return None
        # Same rule as summary/detail: no snapshots for a type whose URL was removed.
        snaps = await self.snapshots.get_history(site_id, snapshot_type, limit=limit) if _is_configured(site, snapshot_type) else []
        return ExternalSnapshotHistory(siteId=str(site.id), snapshotType=snapshot_type, items=[snapshot_response(s) for s in snaps])
