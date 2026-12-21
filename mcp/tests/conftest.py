from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Any

import httpx
import pytest

from ops_monitor_mcp.client import OpsMonitorClient
from ops_monitor_mcp.config import Settings, load_settings

from .fixtures import API_KEY, BASE_URL, FakeApi


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


@pytest.fixture
def settings() -> Settings:
    return load_settings({"OPS_MONITOR_URL": BASE_URL, "OPS_MONITOR_API_KEY": API_KEY})


@pytest.fixture
def api() -> FakeApi:
    return FakeApi()


@pytest.fixture
def sleeps() -> list[float]:
    return []


@pytest.fixture
async def client(settings: Settings, api: FakeApi, sleeps: list[float]) -> AsyncIterator[OpsMonitorClient]:
    async def fake_sleep(seconds: float) -> None:
        sleeps.append(seconds)

    async with OpsMonitorClient(settings, transport=httpx.MockTransport(api.handler), sleep=fake_sleep) as c:
        yield c


def text_of(result: Any) -> str:
    """Concatenated text content of an MCP CallToolResult."""
    return "\n".join(getattr(part, "text", "") for part in result.content)
