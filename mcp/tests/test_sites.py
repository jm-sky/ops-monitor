from __future__ import annotations

import pytest

from ops_monitor_mcp.client import OpsMonitorClient
from ops_monitor_mcp.config import Thresholds
from ops_monitor_mcp.sites import resolve_site
from ops_monitor_mcp.tools import ops_site_status

from .fixtures import NOW, FakeApi, build_sites, summary

SITES = [summary(s) for s in build_sites()]


def test_exact_name_case_insensitive() -> None:
    assert resolve_site("BSM-API01", SITES).site["name"] == "bsm-api01"  # type: ignore[index]


def test_exact_name_wins_over_fragment() -> None:
    # "bsm-crm01" is also a fragment of "bsm-crm01-old".
    assert resolve_site("bsm-crm01", SITES).site["name"] == "bsm-crm01"  # type: ignore[index]


def test_unique_fragment() -> None:
    assert resolve_site("ksef-prod", SITES).site["name"] == "bsm-ksef-prod01"  # type: ignore[index]


def test_several_matches_return_candidates_not_a_guess() -> None:
    result = resolve_site("ksef", SITES)
    assert result.site is None
    assert {s["name"] for s in result.candidates} == {"bsm-ksef-prod01", "bsm-ksef-demo01"}


def test_uuid() -> None:
    target = SITES[3]
    assert resolve_site(target["id"].upper(), SITES).site is target


def test_unknown_uuid_and_name() -> None:
    assert resolve_site("00000000-0000-0000-0000-000000000000", SITES).site is None
    nothing = resolve_site("nie-ma-takiego", SITES)
    assert nothing.site is None and nothing.candidates == []
    assert resolve_site("   ", SITES).site is None


@pytest.mark.anyio
async def test_tool_lists_candidates(client: OpsMonitorClient) -> None:
    text = await ops_site_status(client, "ksef", Thresholds(), NOW)
    assert "pasuje kilka serwisów (2)" in text
    assert "bsm-ksef-prod01 (prod)" in text and "bsm-ksef-demo01 (demo)" in text
    assert "## health" not in text


@pytest.mark.anyio
async def test_tool_not_found_lists_available(client: OpsMonitorClient) -> None:
    text = await ops_site_status(client, "zzz", Thresholds(), NOW)
    assert text.startswith("Nie znaleziono serwisu pasującego do „zzz”")
    assert "bsm-ai01" in text


@pytest.mark.anyio
async def test_tool_by_uuid_skips_the_list(client: OpsMonitorClient, api: FakeApi) -> None:
    site = api.sites[0]
    text = await ops_site_status(client, site["id"], Thresholds(), NOW)
    assert "Serwis: bsm-ai01" in text and "Wymaga uwagi: wymaga restartu" in text
    assert [r.url.path for r in api.requests] == [f"/api/monitor/external/sites/{site['id']}"]


@pytest.mark.anyio
async def test_tool_unknown_uuid(client: OpsMonitorClient) -> None:
    text = await ops_site_status(client, "00000000-0000-0000-0000-000000000000", Thresholds(), NOW)
    assert text.startswith("Nie znaleziono serwisu o id")
