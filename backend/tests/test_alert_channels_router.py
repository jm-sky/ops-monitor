"""Alert-channel secrets never leave through regular responses (issue 015, same pattern as 008)."""

from __future__ import annotations

import asyncio
import logging
import uuid
from collections.abc import Generator, Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from typing import Any

import pytest
from fastapi import status
from fastapi.testclient import TestClient

from app.modules.logs.repositories import LogRepository
from app.modules.monitor.alerts import dispatcher
from app.modules.monitor.alerts.channel_config import merge_config_update, public_config
from app.modules.monitor.alerts.db_models import AlertChannelDB
from app.modules.monitor.alerts.repositories import AlertChannelRepository
from app.modules.monitor.alerts.schemas import AlertChannelResponse
from app.modules.monitor.alerts.senders.base import AlertPayload, BaseSender
from main import app
from tests.test_monitor_router import (
    _client_as,
    _csrf_headers,
    _FakeNonAdminUser,
    _FakeOwnerUser,
    _FakeUser,
)

_WEBHOOK = "https://example.webhook.office.com/webhookb2/secret-webhook-path"
_BOT_TOKEN = "123456:secret-bot-token-value"
_CHAT_ID = "-1001234567890"
_SECRETS = (_WEBHOOK, _BOT_TOKEN)

_ROLES = [_FakeUser, _FakeOwnerUser, _FakeNonAdminUser]
_ROLE_IDS = ["admin", "owner", "user"]


def _channel(channel_type: str, config: dict[str, Any], name: str | None = None) -> AlertChannelDB:
    """A real AlertChannelDB so the actual serialization path is exercised."""
    now = datetime.now(UTC)
    return AlertChannelDB(
        id=uuid.uuid4(),
        name=name or f"{channel_type}-channel",
        type=channel_type,
        enabled=True,
        config=config,
        filters={},
        created_at=now,
        updated_at=now,
    )


def _teams() -> AlertChannelDB:
    return _channel("teams", {"webhook_url": _WEBHOOK})


def _telegram() -> AlertChannelDB:
    return _channel("telegram", {"bot_token": _BOT_TOKEN, "chat_id": _CHAT_ID})


def _email() -> AlertChannelDB:
    return _channel("email", {"to": ["ops@example.com"], "subject_prefix": "[Ops]"})


_AUDIT_DB_WRITES: list[dict[str, object]] = []


@contextmanager
def _patched_channel_repos(*channels: AlertChannelDB) -> Iterator[list[dict[str, Any]]]:
    """Serve `channels` from the repository; yields the list of `create` payloads."""
    _AUDIT_DB_WRITES.clear()
    created: list[dict[str, Any]] = []

    async def _get_all(_: AlertChannelRepository) -> list[AlertChannelDB]:
        return list(channels)

    async def _get_by_id(_: AlertChannelRepository, cid: uuid.UUID) -> AlertChannelDB | None:
        return next((c for c in channels if c.id == cid), None)

    async def _create(_: AlertChannelRepository, data: dict[str, Any]) -> AlertChannelDB:
        created.append(data)
        now = datetime.now(UTC)
        return AlertChannelDB(id=uuid.uuid4(), created_at=now, updated_at=now, **data)

    async def _update(_: AlertChannelRepository, current: AlertChannelDB, data: dict[str, Any]) -> AlertChannelDB:
        for key, value in data.items():
            setattr(current, key, value)
        return current

    async def _create_log(_: LogRepository, **kwargs: object) -> None:
        _AUDIT_DB_WRITES.append(kwargs)

    patches: list[tuple[type, str, object]] = [
        (LogRepository, "create_log", _create_log),
        (AlertChannelRepository, "get_all", _get_all),
        (AlertChannelRepository, "get_by_id", _get_by_id),
        (AlertChannelRepository, "create", _create),
        (AlertChannelRepository, "update", _update),
    ]
    originals = [(cls, name, getattr(cls, name)) for cls, name, _ in patches]
    for cls, name, fn in patches:
        setattr(cls, name, fn)
    try:
        yield created
    finally:
        for cls, name, fn in originals:
            setattr(cls, name, fn)


@pytest.fixture(params=_ROLES, ids=_ROLE_IDS)
def any_role_client(request: pytest.FixtureRequest) -> Generator[TestClient, None, None]:
    with _client_as(request.param) as client:
        yield client


@pytest.fixture
def admin_client() -> Generator[TestClient, None, None]:
    with _client_as(_FakeUser) as client:
        yield client


@pytest.fixture
def user_client() -> Generator[TestClient, None, None]:
    with _client_as(_FakeNonAdminUser) as client:
        yield client


def _assert_no_secret_values(raw_body: str) -> None:
    for secret in _SECRETS:
        assert secret not in raw_body
    assert "webhook_url" not in raw_body
    assert "bot_token" not in raw_body


class _LeakySender(BaseSender):
    """Simulates a sender bug that embeds the credential in its exception message."""

    async def send(self, config: dict[str, Any], payload: AlertPayload) -> None:
        raise RuntimeError(f"failed for {config.get('webhook_url') or config.get('bot_token')}")

    async def test(self, config: dict[str, Any]) -> str:
        await self.send(config, AlertPayload("t", "health", "ok"))
        return "unreachable"


# ---------------------------------------------------------------------------
# Serialization (unit)
# ---------------------------------------------------------------------------


def test_to_response_exposes_only_flags_and_public_fields() -> None:
    assert _teams().to_response()["config"] == {"hasWebhookUrl": True}
    assert _telegram().to_response()["config"] == {"chat_id": _CHAT_ID, "hasBotToken": True}
    assert _email().to_response()["config"] == {"to": ["ops@example.com"], "subject_prefix": "[Ops]"}


def test_to_response_flags_false_when_unset_and_unknown_keys_dropped() -> None:
    channel = _channel("teams", {"webhook_url": "", "unexpected_api_key": "x"})
    assert channel.to_response()["config"] == {"hasWebhookUrl": False}
    # A secret key stored under the "wrong" type is still never serialized.
    assert "bot_token" not in public_config("email", {"to": [], "bot_token": _BOT_TOKEN})


def test_response_schema_rejects_raw_secret_config() -> None:
    raw = {**_teams().to_response(), "config": {"webhook_url": _WEBHOOK}}
    with pytest.raises(ValueError):
        AlertChannelResponse(**raw)


def test_merge_config_update_keeps_secret_when_missing_or_empty() -> None:
    current = {"bot_token": _BOT_TOKEN, "chat_id": "1"}
    assert merge_config_update("telegram", current, {"chat_id": "2"}) == {"chat_id": "2", "bot_token": _BOT_TOKEN}
    assert merge_config_update("telegram", current, {"chat_id": "2", "bot_token": ""})["bot_token"] == _BOT_TOKEN
    assert merge_config_update("telegram", current, {"chat_id": "2", "bot_token": "new"})["bot_token"] == "new"


# ---------------------------------------------------------------------------
# Regular endpoints: no secret values for any role
# ---------------------------------------------------------------------------


def test_list_channels_never_returns_secrets(any_role_client: TestClient) -> None:
    with _patched_channel_repos(_teams(), _telegram(), _email()):
        response = any_role_client.get("/api/monitor/alert-channels")

    assert response.status_code == 200
    _assert_no_secret_values(response.text)
    configs = {c["type"]: c["config"] for c in response.json()}
    assert configs["teams"] == {"hasWebhookUrl": True}
    assert configs["telegram"] == {"chat_id": _CHAT_ID, "hasBotToken": True}


def test_get_channel_never_returns_secrets(any_role_client: TestClient) -> None:
    channel = _telegram()
    with _patched_channel_repos(channel):
        response = any_role_client.get(f"/api/monitor/alert-channels/{channel.id}")

    assert response.status_code == 200
    _assert_no_secret_values(response.text)


@pytest.mark.parametrize("role", _ROLES, ids=_ROLE_IDS)
def test_create_channel_response_does_not_echo_secrets(role: type) -> None:
    with _client_as(role) as client, _patched_channel_repos() as created:
        response = client.post(
            "/api/monitor/alert-channels",
            json={"name": "tg", "type": "telegram", "config": {"bot_token": _BOT_TOKEN, "chat_id": _CHAT_ID}},
            headers=_csrf_headers(client),
        )

    _assert_no_secret_values(response.text)
    if role is _FakeUser:
        assert response.status_code == 201
        assert response.json()["config"] == {"chat_id": _CHAT_ID, "hasBotToken": True}
        assert created[0]["config"]["bot_token"] == _BOT_TOKEN  # stored, just not echoed
    else:
        assert response.status_code == status.HTTP_403_FORBIDDEN
        assert created == []


@pytest.mark.parametrize("role", _ROLES, ids=_ROLE_IDS)
def test_update_channel_response_does_not_echo_secrets(role: type) -> None:
    channel = _teams()
    with _client_as(role) as client, _patched_channel_repos(channel):
        response = client.put(
            f"/api/monitor/alert-channels/{channel.id}",
            json={"name": "renamed", "config": {"webhook_url": _WEBHOOK}},
            headers=_csrf_headers(client),
        )

    _assert_no_secret_values(response.text)
    if role is _FakeUser:
        assert response.status_code == 200
        assert response.json()["config"] == {"hasWebhookUrl": True}
    else:
        assert response.status_code == status.HTTP_403_FORBIDDEN
        assert channel.name == "teams-channel"


@pytest.mark.parametrize("role", _ROLES, ids=_ROLE_IDS)
def test_test_channel_response_never_contains_secrets(role: type, monkeypatch: pytest.MonkeyPatch) -> None:
    """Even if a sender embeds the credential in its error, the API response is redacted."""
    monkeypatch.setitem(dispatcher._SENDERS, "teams", _LeakySender())
    channel = _teams()
    with _client_as(role) as client, _patched_channel_repos(channel):
        response = client.post(f"/api/monitor/alert-channels/{channel.id}/test", headers=_csrf_headers(client))

    _assert_no_secret_values(response.text)
    if role is _FakeUser:
        assert response.status_code == 200
        assert response.json() == {"success": False, "message": "failed for ***"}
    else:
        assert response.status_code == status.HTTP_403_FORBIDDEN


@pytest.mark.parametrize("payload_config", [{}, {"webhook_url": ""}], ids=["missing", "empty"])
def test_update_without_secret_keeps_stored_secret(admin_client: TestClient, payload_config: dict[str, str]) -> None:
    """Empty input in the UI (field omitted or "") must not clear the stored credential."""
    channel = _teams()
    with _patched_channel_repos(channel):
        response = admin_client.put(
            f"/api/monitor/alert-channels/{channel.id}",
            json={"config": payload_config},
            headers=_csrf_headers(admin_client),
        )

    assert response.status_code == 200
    assert channel.config == {"webhook_url": _WEBHOOK}


def test_update_telegram_chat_id_keeps_bot_token(admin_client: TestClient) -> None:
    channel = _telegram()
    with _patched_channel_repos(channel):
        response = admin_client.put(
            f"/api/monitor/alert-channels/{channel.id}",
            json={"config": {"chat_id": "42"}},
            headers=_csrf_headers(admin_client),
        )

    assert response.status_code == 200
    assert channel.config == {"chat_id": "42", "bot_token": _BOT_TOKEN}
    assert response.json()["config"] == {"chat_id": "42", "hasBotToken": True}


def test_toggle_enabled_does_not_touch_config(admin_client: TestClient) -> None:
    channel = _telegram()
    with _patched_channel_repos(channel):
        response = admin_client.put(
            f"/api/monitor/alert-channels/{channel.id}",
            json={"enabled": False},
            headers=_csrf_headers(admin_client),
        )

    assert response.status_code == 200
    assert channel.config == {"bot_token": _BOT_TOKEN, "chat_id": _CHAT_ID}


# ---------------------------------------------------------------------------
# GET /alert-channels/{id}/secrets
# ---------------------------------------------------------------------------


def test_channel_secrets_forbidden_for_non_admin(user_client: TestClient) -> None:
    channel = _teams()
    with _patched_channel_repos(channel):
        response = user_client.get(f"/api/monitor/alert-channels/{channel.id}/secrets")

    assert response.status_code == status.HTTP_403_FORBIDDEN
    _assert_no_secret_values(response.text)
    assert _AUDIT_DB_WRITES == []


@pytest.mark.parametrize("role", [_FakeUser, _FakeOwnerUser], ids=["admin", "owner"])
@pytest.mark.parametrize(
    ("factory", "expected", "secrets_set"),
    [
        (_teams, {"webhookUrl": _WEBHOOK, "botToken": None}, "['webhook_url']"),
        (_telegram, {"webhookUrl": None, "botToken": _BOT_TOKEN}, "['bot_token']"),
    ],
    ids=["teams", "telegram"],
)
def test_channel_secrets_returned_to_admin_and_owner_and_audited(
    role: type,
    factory: Any,
    expected: dict[str, str | None],
    secrets_set: str,
    caplog: pytest.LogCaptureFixture,
) -> None:
    channel = factory()
    with (
        _client_as(role) as client,
        caplog.at_level(logging.INFO, logger="app.audit.monitor_secrets"),
        _patched_channel_repos(channel),
    ):
        response = client.get(f"/api/monitor/alert-channels/{channel.id}/secrets")

    assert response.status_code == 200
    assert response.json() == {"channelId": str(channel.id), **expected}
    assert response.headers["cache-control"] == "no-store"

    # Durable audit row (logs table): who, which channel, which secrets are set — no values.
    assert len(_AUDIT_DB_WRITES) == 1
    db_entry = _AUDIT_DB_WRITES[0]
    assert db_entry["user_id"] in ("admin-user-id", "owner-user-id")
    assert str(channel.id) in str(db_entry["message"])
    assert f"secrets_set={secrets_set}" in str(db_entry["message"])
    for secret in _SECRETS:
        assert secret not in str(db_entry)

    audit = [r.getMessage() for r in caplog.records if r.name == "app.audit.monitor_secrets"]
    assert len(audit) == 1
    assert str(channel.id) in audit[0]
    assert "@example.com" in audit[0]
    for secret in _SECRETS:
        assert secret not in audit[0]


def test_channel_secrets_404_for_unknown_channel(admin_client: TestClient) -> None:
    with _patched_channel_repos(_teams()):
        response = admin_client.get(f"/api/monitor/alert-channels/{uuid.uuid4()}/secrets")

    assert response.status_code == 404
    assert _AUDIT_DB_WRITES == []


def test_channel_secrets_audit_escapes_channel_name(admin_client: TestClient, caplog: pytest.LogCaptureFixture) -> None:
    channel = _channel("teams", {"webhook_url": _WEBHOOK}, name="evil\nmonitor.alert_channel_secrets.read user_id='x'")
    with caplog.at_level(logging.INFO, logger="app.audit.monitor_secrets"), _patched_channel_repos(channel):
        response = admin_client.get(f"/api/monitor/alert-channels/{channel.id}/secrets")

    assert response.status_code == 200
    audit = [r.getMessage() for r in caplog.records if r.name == "app.audit.monitor_secrets"]
    assert len(audit) == 1
    assert "\n" not in audit[0]


def test_channel_secrets_fail_closed_when_audit_write_fails(admin_client: TestClient) -> None:
    """If the read cannot be audited, the secrets must not be returned."""
    channel = _teams()

    async def _failing_create_log(_: LogRepository, **__: object) -> None:
        raise RuntimeError("db down")

    with _patched_channel_repos(channel):
        original = LogRepository.create_log
        LogRepository.create_log = _failing_create_log  # type: ignore[method-assign, assignment]
        try:
            with TestClient(app, raise_server_exceptions=False) as client:
                response = client.get(f"/api/monitor/alert-channels/{channel.id}/secrets")
        finally:
            LogRepository.create_log = original  # type: ignore[method-assign]

    assert response.status_code == 500
    _assert_no_secret_values(response.text)


# ---------------------------------------------------------------------------
# Dispatcher: failed sends never log the credential
# ---------------------------------------------------------------------------


def test_dispatcher_send_failure_log_is_redacted(monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    monkeypatch.setitem(dispatcher._SENDERS, "telegram", _LeakySender())
    channel = _telegram()
    with caplog.at_level(logging.DEBUG, logger=dispatcher.__name__):
        asyncio.run(dispatcher._send_to_channel(channel, AlertPayload("s", "health", "failed"), uuid.uuid4(), "health", "failed"))

    text = caplog.text
    assert "Failed to send alert" in text
    assert _BOT_TOKEN not in text
    assert all(r.exc_info is None for r in caplog.records)
