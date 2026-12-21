"""History change summary, package updates and response-size measurements."""

from __future__ import annotations

import json

import pytest

from ops_monitor_mcp.client import OpsMonitorClient, OpsMonitorError
from ops_monitor_mcp.config import Thresholds
from ops_monitor_mcp.tools import MSG_PACKAGES_SCOPE, ops_overview, ops_package_updates, ops_site_status, ops_snapshot_history

from .fixtures import NOW, FakeApi, snapshot, summary


@pytest.mark.anyio
async def test_history_summarizes_status_changes(client: OpsMonitorClient, api: FakeApi) -> None:
    site = next(s for s in api.sites if s["name"] == "bsm-ksef-prod01")
    statuses = ["ok", "ok", "degraded", "degraded", "failed", "ok"]  # chronological
    items = [snapshot("health", st, minutes_ago=(len(statuses) - i) * 5, data={"status": st}) for i, st in enumerate(statuses)]
    api.history[(site["id"], "health")] = list(reversed(items))  # API: newest first
    text = await ops_snapshot_history(client, "ksef-prod", "health", 20)
    assert "6 snapshotów" in text
    assert "Zmiany statusu (chronologicznie, 3):" in text
    changes = [line for line in text.splitlines() if "→" in line]
    assert changes == ["- 2026-12-21 07:45 UTC: ok → degraded", "- 2026-12-21 07:55 UTC: degraded → failed", "- 2026-12-21 08:00 UTC: failed → ok"]
    assert "Obecny status: ok." in text
    table = text.split("| czas (UTC) |")[1]
    assert table.index("08:00") < table.index("07:35")  # newest first


@pytest.mark.anyio
async def test_history_no_changes_and_limit_is_passed(client: OpsMonitorClient, api: FakeApi) -> None:
    site = api.sites[0]
    api.history[(site["id"], "system")] = [snapshot("system", "reboot_required", i, {"disk": {"percent": 40.0}, "reboot_required": True}) for i in range(30)]
    text = await ops_snapshot_history(client, "bsm-ai01", "system", 7)
    assert "7 snapshotów" in text and "Brak zmian statusu" in text and "dysk 40%, restart" in text
    assert api.requests[-1].url.params["limit"] == "7"


@pytest.mark.anyio
async def test_history_empty(client: OpsMonitorClient) -> None:
    text = await ops_snapshot_history(client, "bsm-ai01", "ssl", 20)
    assert "brak snapshotów" in text


@pytest.mark.anyio
async def test_history_rejects_unknown_type(client: OpsMonitorClient) -> None:
    with pytest.raises(OpsMonitorError):
        await ops_snapshot_history(client, "bsm-ai01", "logs", 20)


@pytest.mark.anyio
async def test_package_updates_params_and_render(client: OpsMonitorClient, api: FakeApi) -> None:
    api.package_updates = {
        "total": 3,
        "items": [
            {
                "id": "1",
                "siteId": api.sites[1]["id"],
                "siteName": "bsm-api01",
                "startedAt": "2026-12-20T10:00:00+00:00",
                "durationSeconds": 300,
                "commandline": "apt-get upgrade",
                "requestedBy": "admin (1000)",
                "automatic": False,
                "packages": {"upgrade": [{"name": f"pkg{i}", "from_version": "1", "to_version": "2"} for i in range(20)]},
            }
        ],
    }
    text = await ops_package_updates(client, site="bsm-api01", date_from="2026-12-01", date_to="2026-12-21T00:00:00Z", include_automatic=True, limit=10)
    request = api.requests[-1]
    assert request.url.path == "/api/monitor/package-updates"
    params = dict(request.url.params)
    assert params == {
        "limit": "10",
        "include_automatic": "true",
        "site_id": api.sites[1]["id"],
        "from": "2026-12-01T00:00:00+00:00",
        "to": "2026-12-21T00:00:00+00:00",
    }
    assert text.startswith("Aktualizacje pakietów: pokazano 1, łącznie 3 (serwis bsm-api01")
    assert "| 2026-12-20 10:00 UTC | bsm-api01 | nie | 5 min | upgrade 20 |" in text
    assert "(+5)" in text


@pytest.mark.anyio
@pytest.mark.parametrize("status", [401, 403])
async def test_package_updates_without_scope(client: OpsMonitorClient, api: FakeApi, status: int) -> None:
    api.package_status = status
    with pytest.raises(OpsMonitorError) as info:
        await ops_package_updates(client)
    assert info.value.message == MSG_PACKAGES_SCOPE
    assert "read:package-updates" in info.value.message and "nie jest awaria" in info.value.message


@pytest.mark.anyio
async def test_package_updates_validates_dates(client: OpsMonitorClient, api: FakeApi) -> None:
    with pytest.raises(OpsMonitorError, match="ISO 8601"):
        await ops_package_updates(client, date_from="wczoraj")
    with pytest.raises(OpsMonitorError, match="późniejszy"):
        await ops_package_updates(client, date_from="2026-12-10", date_to="2026-12-01")
    assert api.requests == []


@pytest.mark.anyio
async def test_measure_response_sizes(client: OpsMonitorClient, api: FakeApi, capsys: pytest.CaptureFixture[str]) -> None:
    """Prints the sizes reported in the README (run with ``pytest -s -k measure``)."""
    list_bytes = len(json.dumps([summary(s) for s in api.sites], separators=(",", ":")).encode())
    detail_sizes = sorted(len(json.dumps(s, separators=(",", ":")).encode()) for s in api.sites)
    overview = await ops_overview(client, Thresholds(), NOW)
    status = await ops_site_status(client, "bsm-ksef-prod01", Thresholds(), NOW)
    with capsys.disabled():
        print(
            f"\n/external/sites ({len(api.sites)} sites): {list_bytes} B; /external/sites/{{id}}: min {detail_sizes[0]} B, "
            f"median {detail_sizes[len(detail_sizes) // 2]} B, max {detail_sizes[-1]} B; "
            f"ops_overview: {len(overview.encode())} B; ops_site_status(bsm-ksef-prod01): {len(status.encode())} B"
        )
    assert len(overview.encode()) < 8 * 1024
