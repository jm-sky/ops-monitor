"""Manual smoke test against a running Ops Monitor. Run it yourself; it is not part of pytest.

    cd mcp && source .venv/bin/activate
    export OPS_MONITOR_URL=… OPS_MONITOR_API_KEY=… OPS_MONITOR_CA_FILE=…
    python smoke_test.py

GET requests only (the same allowlisted client as the MCP server). Prints the number of
sites, the size of ``/external/sites`` and of every ``/external/sites/{id}``, the size of
the ``ops_overview`` result and whether the key has ``read:package-updates``. Never prints
the key. Sizes are compact UTF-8 JSON, the encoding FastAPI uses for these responses.
"""

from __future__ import annotations

import json
import statistics
import sys
from typing import Any

import anyio

from ops_monitor_mcp import tools
from ops_monitor_mcp.client import PACKAGE_UPDATES_PATH, OpsMonitorClient, OpsMonitorError, site_path, sites_path
from ops_monitor_mcp.config import ConfigError, load_settings


def _size(payload: Any) -> int:
    return len(json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))


async def main() -> int:
    try:
        settings = load_settings()
        client = OpsMonitorClient(settings)
    except ConfigError as exc:
        print(f"Błąd konfiguracji: {exc}", file=sys.stderr)
        return 2
    async with client:
        try:
            sites = await client.get_json(sites_path())
            print(f"Serwisy: {len(sites)}")
            print(f"/external/sites: {_size(sites)} B")
            sizes: list[tuple[int, str]] = []
            for site in sites:
                detail = await client.get_json(site_path(site["id"]))
                sizes.append((_size(detail), str(site.get("name"))[:40]))
            if sizes:
                values = [s for s, _ in sizes]
                largest = max(sizes)
                print(f"/external/sites/{{id}}: min {min(values)} B, mediana {int(statistics.median(values))} B, max {largest[0]} B ({largest[1]}), suma {sum(values)} B")
            overview = await tools.ops_overview(client, settings.thresholds)
            print(f"ops_overview: {len(overview.encode('utf-8'))} B (cel < 8192 B)")
            print("--- ops_overview ---")
            print(overview)
        except OpsMonitorError as exc:
            print(f"Błąd: {exc.message}", file=sys.stderr)
            return 1
        try:
            await client.get_json(PACKAGE_UPDATES_PATH, {"limit": 1})
            print("Zakres read:package-updates: tak")
        except OpsMonitorError as exc:
            print(f"Zakres read:package-updates: nie ({exc.message})")
    return 0


if __name__ == "__main__":
    sys.exit(anyio.run(main))
