"""Alert senders must not leak channel credentials through exception messages.

httpx embeds the full request URL in its exceptions. For Teams the URL *is* the
webhook secret, for Telegram it contains the bot token — and those messages reach
logs (dispatcher logs with exc_info) and the test-channel API response.
"""

from __future__ import annotations

from typing import Any

import httpx
import pytest

from app.modules.monitor.alerts.senders.base import AlertPayload
from app.modules.monitor.alerts.senders.teams import TeamsSender
from app.modules.monitor.alerts.senders.telegram import TelegramSender

_WEBHOOK = "https://example.webhook.office.com/webhookb2/very-secret-path"
_BOT_TOKEN = "123456:very-secret-bot-token"

_PAYLOAD = AlertPayload(site_name="s", alert_type="health", status="failed")


def _assert_sanitized(exc: BaseException, secret: str) -> None:
    assert secret not in str(exc)
    # `from None` — the original httpx exception (with the URL) must not ride along.
    assert exc.__cause__ is None
    assert exc.__suppress_context__ is True


@pytest.mark.asyncio
async def test_teams_http_status_error_does_not_leak_webhook(monkeypatch: pytest.MonkeyPatch) -> None:
    async def _post(self: httpx.AsyncClient, url: str, **_: Any) -> httpx.Response:
        return httpx.Response(400, request=httpx.Request("POST", url))

    monkeypatch.setattr(httpx.AsyncClient, "post", _post)

    with pytest.raises(RuntimeError) as exc_info:
        await TeamsSender().send({"webhook_url": _WEBHOOK}, _PAYLOAD)

    assert "HTTP 400" in str(exc_info.value)
    _assert_sanitized(exc_info.value, _WEBHOOK)


@pytest.mark.asyncio
async def test_teams_transport_error_does_not_leak_webhook(monkeypatch: pytest.MonkeyPatch) -> None:
    async def _post(self: httpx.AsyncClient, url: str, **_: Any) -> httpx.Response:
        raise httpx.ConnectError(f"cannot connect to {url}", request=httpx.Request("POST", url))

    monkeypatch.setattr(httpx.AsyncClient, "post", _post)

    with pytest.raises(RuntimeError) as exc_info:
        await TeamsSender().send({"webhook_url": _WEBHOOK}, _PAYLOAD)

    _assert_sanitized(exc_info.value, _WEBHOOK)


@pytest.mark.asyncio
async def test_telegram_transport_error_does_not_leak_bot_token(monkeypatch: pytest.MonkeyPatch) -> None:
    async def _post(self: httpx.AsyncClient, url: str, **_: Any) -> httpx.Response:
        raise httpx.ConnectError(f"cannot connect to {url}", request=httpx.Request("POST", url))

    monkeypatch.setattr(httpx.AsyncClient, "post", _post)

    with pytest.raises(RuntimeError) as exc_info:
        await TelegramSender().send({"bot_token": _BOT_TOKEN, "chat_id": "1"}, _PAYLOAD)

    _assert_sanitized(exc_info.value, _BOT_TOKEN)


@pytest.mark.asyncio
async def test_telegram_api_error_still_raised(monkeypatch: pytest.MonkeyPatch) -> None:
    """`ok: false` from the Bot API must still fail the send (and not leak the token)."""

    async def _post(self: httpx.AsyncClient, url: str, **_: Any) -> httpx.Response:
        return httpx.Response(200, json={"ok": False, "description": "chat not found"}, request=httpx.Request("POST", url))

    monkeypatch.setattr(httpx.AsyncClient, "post", _post)

    with pytest.raises(RuntimeError, match="chat not found") as exc_info:
        await TelegramSender().send({"bot_token": _BOT_TOKEN, "chat_id": "1"}, _PAYLOAD)

    assert _BOT_TOKEN not in str(exc_info.value)
