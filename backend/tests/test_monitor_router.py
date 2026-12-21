"""Tests for monitor router endpoints."""

from __future__ import annotations

import logging
import uuid
from collections.abc import Generator, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime

import pytest
from fastapi import status
from fastapi.testclient import TestClient

from app.core.csrf import CSRF_COOKIE_NAME, CSRF_HEADER_NAME
from app.modules.auth.dependencies import get_current_user, require_admin
from app.modules.logs.repositories import LogRepository
from app.modules.monitor.db_models import SiteDB
from app.modules.monitor.repositories import SiteRepository, SnapshotRepository
from main import app


def _csrf_headers(client: TestClient) -> dict[str, str]:
    response = client.get("/api/auth/csrf-token")
    assert response.status_code == status.HTTP_200_OK
    token = response.cookies.get(CSRF_COOKIE_NAME) or response.json()["csrf_token"]
    return {CSRF_HEADER_NAME: token}


class _FakeUser:
    id = "admin-user-id"
    email = "admin@example.com"
    isAdmin = True
    isOwner = False
    isPremium = False
    isActive = True
    isEmailVerified = True


class _FakeOwnerUser:
    id = "owner-user-id"
    email = "owner@example.com"
    isAdmin = False
    isOwner = True
    isPremium = False
    isActive = True
    isEmailVerified = True


class _FakeNonAdminUser:
    isAdmin = False
    isOwner = False
    isPremium = False
    isActive = True
    isEmailVerified = True


@dataclass
class _FakeSite:
    id: uuid.UUID
    name: str
    health_url: str | None = None
    system_url: str | None = None
    ssl_check_url: str | None = None
    token: str | None = None
    teams_webhook_url: str | None = None

    def to_response(self) -> dict[str, object]:
        now = datetime.now(UTC)
        return {
            "id": str(self.id),
            "name": self.name,
            "description": None,
            "healthUrl": self.health_url,
            "systemUrl": self.system_url,
            "tags": None,
            "enabled": True,
            "pollingHealth": 300,
            "pollingSystem": 300,
            "pollingUpdates": 43200,
            "pollingReboot": 1800,
            "sslCheckUrl": self.ssl_check_url,
            "pollingSsl": 43200,
            "serverLabel": None,
            "environment": None,
            "verifySSL": True,
            "hasToken": bool(self.token),
            "hasTeamsWebhook": bool(self.teams_webhook_url),
            "createdAt": now,
            "updatedAt": now,
        }


@dataclass
class _FakeSnapshot:
    site_id: uuid.UUID
    snapshot_type: str
    status: str

    def to_response(self) -> dict[str, object]:
        return {
            "id": str(uuid.uuid4()),
            "siteId": str(self.site_id),
            "snapshotType": self.snapshot_type,
            "status": self.status,
            "rawData": {"status": self.status},
            "error": None,
            "polledAt": datetime.now(UTC),
        }


@pytest.fixture
def monitor_client() -> Generator[TestClient, None, None]:
    """Test client with monitor auth dependencies overridden."""

    async def _mock_current_user() -> _FakeUser:
        return _FakeUser()

    async def _mock_require_admin() -> _FakeUser:
        return _FakeUser()

    app.dependency_overrides[get_current_user] = _mock_current_user
    app.dependency_overrides[require_admin] = _mock_require_admin
    with TestClient(app) as client:
        try:
            yield client
        finally:
            app.dependency_overrides.pop(get_current_user, None)
            app.dependency_overrides.pop(require_admin, None)


@pytest.fixture
def non_admin_monitor_client() -> Generator[TestClient, None, None]:
    """Test client authenticated as a non-admin user (no require_admin override)."""

    async def _mock_current_user() -> _FakeNonAdminUser:
        return _FakeNonAdminUser()

    app.dependency_overrides[get_current_user] = _mock_current_user
    with TestClient(app) as client:
        try:
            yield client
        finally:
            app.dependency_overrides.pop(get_current_user, None)


def test_list_site_statuses_returns_latest_snapshots(
    monitor_client: TestClient,
) -> None:
    """It returns one entry per site and only latest health/system snapshots."""
    site_a = _FakeSite(
        id=uuid.uuid4(),
        name="site-a",
        health_url="https://a.example/health",
        system_url="https://a.example/system",
    )
    site_b = _FakeSite(
        id=uuid.uuid4(),
        name="site-b",
        health_url="https://b.example/health",
    )

    async def _mock_get_all(_: SiteRepository) -> list[_FakeSite]:
        return [site_a, site_b]

    async def _mock_get_latest_for_sites(_: SnapshotRepository, __: list[uuid.UUID]) -> dict[uuid.UUID, dict[str, _FakeSnapshot]]:
        return {
            site_a.id: {
                "health": _FakeSnapshot(
                    site_id=site_a.id,
                    snapshot_type="health",
                    status="ok",
                ),
                "system": _FakeSnapshot(
                    site_id=site_a.id,
                    snapshot_type="system",
                    status="reboot_required",
                ),
            },
            site_b.id: {
                "health": _FakeSnapshot(
                    site_id=site_b.id,
                    snapshot_type="health",
                    status="degraded",
                )
            },
        }

    original_get_all = SiteRepository.get_all
    original_get_latest_for_sites = SnapshotRepository.get_latest_for_sites
    SiteRepository.get_all = _mock_get_all  # type: ignore[method-assign, assignment]
    SnapshotRepository.get_latest_for_sites = _mock_get_latest_for_sites  # type: ignore[method-assign, assignment]

    try:
        response = monitor_client.get("/api/monitor/site-statuses")
    finally:
        SiteRepository.get_all = original_get_all  # type: ignore[method-assign]
        SnapshotRepository.get_latest_for_sites = original_get_latest_for_sites  # type: ignore[method-assign]

    assert response.status_code == 200
    payload = response.json()
    assert len(payload) == 2

    by_name = {item["site"]["name"]: item for item in payload}
    assert by_name["site-a"]["healthSnapshot"]["status"] == "ok"
    assert by_name["site-a"]["systemSnapshot"]["status"] == "reboot_required"
    assert by_name["site-b"]["healthSnapshot"]["status"] == "degraded"
    assert by_name["site-b"]["systemSnapshot"] is None


def test_list_site_statuses_omits_orphan_health_snapshot(
    monitor_client: TestClient,
) -> None:
    """Health snapshot is hidden when the site has no health URL configured."""
    site = _FakeSite(
        id=uuid.uuid4(),
        name="server-only",
        system_url="https://example.com/system",
    )

    async def _mock_get_all(_: SiteRepository) -> list[_FakeSite]:
        return [site]

    async def _mock_get_latest_for_sites(_: SnapshotRepository, __: list[uuid.UUID]) -> dict[uuid.UUID, dict[str, _FakeSnapshot]]:
        return {
            site.id: {
                "health": _FakeSnapshot(
                    site_id=site.id,
                    snapshot_type="health",
                    status="failed",
                ),
                "system": _FakeSnapshot(
                    site_id=site.id,
                    snapshot_type="system",
                    status="up_to_date",
                ),
            },
        }

    original_get_all = SiteRepository.get_all
    original_get_latest_for_sites = SnapshotRepository.get_latest_for_sites
    SiteRepository.get_all = _mock_get_all  # type: ignore[method-assign, assignment]
    SnapshotRepository.get_latest_for_sites = _mock_get_latest_for_sites  # type: ignore[method-assign, assignment]

    try:
        response = monitor_client.get("/api/monitor/site-statuses")
    finally:
        SiteRepository.get_all = original_get_all  # type: ignore[method-assign]
        SnapshotRepository.get_latest_for_sites = original_get_latest_for_sites  # type: ignore[method-assign]

    assert response.status_code == 200
    payload = response.json()
    assert len(payload) == 1
    assert payload[0]["healthSnapshot"] is None
    assert payload[0]["systemSnapshot"]["status"] == "up_to_date"


def test_list_site_statuses_includes_ssl_snapshot(
    monitor_client: TestClient,
) -> None:
    """Site with sslCheckUrl returns sslSnapshot in /site-statuses."""
    site = _FakeSite(
        id=uuid.uuid4(),
        name="site-with-cert",
        ssl_check_url="https://example.com",
    )

    async def _mock_get_all(_: SiteRepository) -> list[_FakeSite]:
        return [site]

    async def _mock_get_latest_for_sites(_: SnapshotRepository, __: list[uuid.UUID]) -> dict[uuid.UUID, dict[str, _FakeSnapshot]]:
        return {
            site.id: {
                "ssl": _FakeSnapshot(
                    site_id=site.id,
                    snapshot_type="ssl",
                    status="expiring_soon",
                ),
            },
        }

    original_get_all = SiteRepository.get_all
    original_get_latest_for_sites = SnapshotRepository.get_latest_for_sites
    SiteRepository.get_all = _mock_get_all  # type: ignore[method-assign, assignment]
    SnapshotRepository.get_latest_for_sites = _mock_get_latest_for_sites  # type: ignore[method-assign, assignment]

    try:
        response = monitor_client.get("/api/monitor/site-statuses")
    finally:
        SiteRepository.get_all = original_get_all  # type: ignore[method-assign]
        SnapshotRepository.get_latest_for_sites = original_get_latest_for_sites  # type: ignore[method-assign]

    assert response.status_code == 200
    payload = response.json()
    assert len(payload) == 1
    assert payload[0]["sslSnapshot"]["status"] == "expiring_soon"


def test_update_site_clearing_health_url_deletes_health_snapshots(
    monitor_client: TestClient,
) -> None:
    """Clearing healthUrl removes stored health snapshots for the site."""
    site_id = uuid.uuid4()
    site = _FakeSite(
        id=site_id,
        name="server",
        health_url="https://example.com/health",
        system_url="https://example.com/system",
    )
    deleted_types: list[str] = []

    async def _mock_get_by_id(_: SiteRepository, sid: uuid.UUID) -> _FakeSite | None:
        return site if sid == site_id else None

    async def _mock_update(_: SiteRepository, current_site: _FakeSite, data: dict[str, object]) -> _FakeSite:
        for key, value in data.items():
            setattr(current_site, key, value)
        return current_site

    async def _mock_delete_all_for_type(_: SnapshotRepository, sid: uuid.UUID, snapshot_type: str) -> None:
        deleted_types.append(snapshot_type)

    original_get_by_id = SiteRepository.get_by_id
    original_update = SiteRepository.update
    original_delete_all = SnapshotRepository.delete_all_for_type
    SiteRepository.get_by_id = _mock_get_by_id  # type: ignore[method-assign, assignment]
    SiteRepository.update = _mock_update  # type: ignore[method-assign, assignment]
    SnapshotRepository.delete_all_for_type = _mock_delete_all_for_type  # type: ignore[method-assign, assignment]

    try:
        response = monitor_client.put(
            f"/api/monitor/sites/{site_id}",
            json={"healthUrl": None},
            headers=_csrf_headers(monitor_client),
        )
    finally:
        SiteRepository.get_by_id = original_get_by_id  # type: ignore[method-assign]
        SiteRepository.update = original_update  # type: ignore[method-assign]
        SnapshotRepository.delete_all_for_type = original_delete_all  # type: ignore[method-assign]

    assert response.status_code == 200
    assert deleted_types == ["health"]


# ---------------------------------------------------------------------------
# Secrets never leave through regular responses (issue 008 / SEC-1)
# ---------------------------------------------------------------------------

_SECRET_TOKEN = "super-secret-polling-token"
_SECRET_WEBHOOK = "https://outlook.office.com/webhook/secret-path"


def _secret_site() -> SiteDB:
    """A real SiteDB (not a fake) so the actual serialization path is exercised."""
    now = datetime.now(UTC)
    return SiteDB(
        id=uuid.uuid4(),
        name="secret-site",
        health_url="https://example.com/health",
        system_url="https://example.com/system",
        token=_SECRET_TOKEN,
        teams_webhook_url=_SECRET_WEBHOOK,
        enabled=True,
        polling_health=300,
        polling_system=300,
        polling_updates=43200,
        polling_reboot=1800,
        polling_ssl=43200,
        verify_ssl=True,
        internet_facing=False,
        created_at=now,
        updated_at=now,
    )


_AUDIT_DB_WRITES: list[dict[str, object]] = []


@contextmanager
def _patched_site_repos(site: SiteDB) -> Iterator[None]:
    """Serve `site` from every repository read used by the site endpoints.

    DB audit writes (`LogRepository.create_log`) are captured in `_AUDIT_DB_WRITES`.
    """
    _AUDIT_DB_WRITES.clear()

    async def _get_all(_: SiteRepository) -> list[SiteDB]:
        return [site]

    async def _get_by_id(_: SiteRepository, sid: uuid.UUID) -> SiteDB | None:
        return site if sid == site.id else None

    async def _create(_: SiteRepository, data: dict[str, object]) -> SiteDB:
        return site

    async def _update(_: SiteRepository, current: SiteDB, data: dict[str, object]) -> SiteDB:
        for key, value in data.items():
            setattr(current, key, value)
        return current

    async def _latest_for_sites(_: SnapshotRepository, __: list[uuid.UUID]) -> dict[uuid.UUID, dict[str, object]]:
        return {}

    async def _latest(_: SnapshotRepository, __: uuid.UUID, ___: str) -> None:
        return None

    async def _create_log(_: LogRepository, **kwargs: object) -> None:
        _AUDIT_DB_WRITES.append(kwargs)

    patches: list[tuple[type, str, object]] = [
        (LogRepository, "create_log", _create_log),
        (SiteRepository, "get_all", _get_all),
        (SiteRepository, "get_by_id", _get_by_id),
        (SiteRepository, "create", _create),
        (SiteRepository, "update", _update),
        (SnapshotRepository, "get_latest_for_sites", _latest_for_sites),
        (SnapshotRepository, "get_latest", _latest),
    ]
    originals = [(cls, name, getattr(cls, name)) for cls, name, _ in patches]
    for cls, name, fn in patches:
        setattr(cls, name, fn)
    try:
        yield
    finally:
        for cls, name, fn in originals:
            setattr(cls, name, fn)


@contextmanager
def _client_as(user_cls: type) -> Iterator[TestClient]:
    """Client authenticated as `user_cls`; the override is always removed, even if startup fails."""

    async def _mock_current_user() -> object:
        return user_cls()

    try:
        app.dependency_overrides[get_current_user] = _mock_current_user
        with TestClient(app) as client:
            yield client
    finally:
        app.dependency_overrides.pop(get_current_user, None)


@pytest.fixture(params=[_FakeUser, _FakeOwnerUser, _FakeNonAdminUser], ids=["admin", "owner", "user"])
def any_role_client(request: pytest.FixtureRequest) -> Generator[TestClient, None, None]:
    with _client_as(request.param) as client:
        yield client


@pytest.fixture
def owner_monitor_client() -> Generator[TestClient, None, None]:
    with _client_as(_FakeOwnerUser) as client:
        yield client


def _assert_no_secrets(site_payload: dict[str, object], raw_body: str) -> None:
    assert "token" not in site_payload
    assert "teamsWebhookUrl" not in site_payload
    assert site_payload["hasToken"] is True
    assert site_payload["hasTeamsWebhook"] is True
    assert _SECRET_TOKEN not in raw_body
    assert _SECRET_WEBHOOK not in raw_body


def test_list_sites_never_returns_secrets(any_role_client: TestClient) -> None:
    site = _secret_site()
    with _patched_site_repos(site):
        response = any_role_client.get("/api/monitor/sites")

    assert response.status_code == 200
    _assert_no_secrets(response.json()[0], response.text)


def test_list_site_statuses_never_returns_secrets(any_role_client: TestClient) -> None:
    site = _secret_site()
    with _patched_site_repos(site):
        response = any_role_client.get("/api/monitor/site-statuses")

    assert response.status_code == 200
    _assert_no_secrets(response.json()[0]["site"], response.text)


def test_get_site_never_returns_secrets(any_role_client: TestClient) -> None:
    site = _secret_site()
    with _patched_site_repos(site):
        response = any_role_client.get(f"/api/monitor/sites/{site.id}")

    assert response.status_code == 200
    _assert_no_secrets(response.json()["site"], response.text)


def test_create_and_update_site_responses_do_not_echo_secrets(monitor_client: TestClient) -> None:
    site = _secret_site()
    with _patched_site_repos(site):
        created = monitor_client.post(
            "/api/monitor/sites",
            json={"name": "secret-site", "token": _SECRET_TOKEN, "teamsWebhookUrl": _SECRET_WEBHOOK},
            headers=_csrf_headers(monitor_client),
        )
        updated = monitor_client.put(
            f"/api/monitor/sites/{site.id}",
            json={"token": _SECRET_TOKEN},
            headers=_csrf_headers(monitor_client),
        )

    assert created.status_code == 201
    _assert_no_secrets(created.json(), created.text)
    assert updated.status_code == 200
    _assert_no_secrets(updated.json(), updated.text)


def test_has_flags_are_false_when_secrets_unset(monitor_client: TestClient) -> None:
    site = _secret_site()
    site.token = None
    site.teams_webhook_url = ""
    with _patched_site_repos(site):
        response = monitor_client.get("/api/monitor/sites")

    payload = response.json()[0]
    assert payload["hasToken"] is False
    assert payload["hasTeamsWebhook"] is False


def test_update_without_token_keeps_existing_token(monitor_client: TestClient) -> None:
    """Omitting `token` from the PUT body (empty input in the UI) must not clear it."""
    site = _secret_site()
    with _patched_site_repos(site):
        response = monitor_client.put(
            f"/api/monitor/sites/{site.id}",
            json={"name": "renamed"},
            headers=_csrf_headers(monitor_client),
        )

    assert response.status_code == 200
    assert site.token == _SECRET_TOKEN
    assert site.teams_webhook_url == _SECRET_WEBHOOK


def test_site_secrets_forbidden_for_non_admin(non_admin_monitor_client: TestClient) -> None:
    site = _secret_site()
    with _patched_site_repos(site):
        response = non_admin_monitor_client.get(f"/api/monitor/sites/{site.id}/secrets")

    assert response.status_code == status.HTTP_403_FORBIDDEN
    assert _SECRET_TOKEN not in response.text
    assert _AUDIT_DB_WRITES == []


@pytest.mark.parametrize("client_fixture", ["monitor_client", "owner_monitor_client"])
def test_site_secrets_returned_to_admin_and_owner_and_audited(
    client_fixture: str,
    request: pytest.FixtureRequest,
    caplog: pytest.LogCaptureFixture,
) -> None:
    client: TestClient = request.getfixturevalue(client_fixture)
    site = _secret_site()
    with caplog.at_level(logging.INFO, logger="app.audit.monitor_secrets"), _patched_site_repos(site):
        response = client.get(f"/api/monitor/sites/{site.id}/secrets")

    assert response.status_code == 200
    assert response.json() == {"siteId": str(site.id), "token": _SECRET_TOKEN, "teamsWebhookUrl": _SECRET_WEBHOOK}
    assert response.headers["cache-control"] == "no-store"

    # Durable audit row (logs table): who + which site, no values.
    assert len(_AUDIT_DB_WRITES) == 1
    db_entry = _AUDIT_DB_WRITES[0]
    assert db_entry["user_id"] in ("admin-user-id", "owner-user-id")
    assert str(site.id) in str(db_entry["message"])
    assert _SECRET_TOKEN not in str(db_entry)
    assert _SECRET_WEBHOOK not in str(db_entry)

    audit = [r for r in caplog.records if r.name == "app.audit.monitor_secrets"]
    assert len(audit) == 1
    message = audit[0].getMessage()
    assert str(site.id) in message
    assert "@example.com" in message  # who
    assert _SECRET_TOKEN not in message
    assert _SECRET_WEBHOOK not in message


def test_site_secrets_404_for_unknown_site(monitor_client: TestClient) -> None:
    with _patched_site_repos(_secret_site()):
        response = monitor_client.get(f"/api/monitor/sites/{uuid.uuid4()}/secrets")

    assert response.status_code == 404


def test_site_secrets_audit_escapes_site_name(monitor_client: TestClient, caplog: pytest.LogCaptureFixture) -> None:
    """A site name with a newline must not forge an extra audit log line."""
    site = _secret_site()
    site.name = "evil\nmonitor.site_secrets.read user_id='someone-else'"
    with caplog.at_level(logging.INFO, logger="app.audit.monitor_secrets"), _patched_site_repos(site):
        response = monitor_client.get(f"/api/monitor/sites/{site.id}/secrets")

    assert response.status_code == 200
    audit = [r.getMessage() for r in caplog.records if r.name == "app.audit.monitor_secrets"]
    assert len(audit) == 1
    assert "\n" not in audit[0]


def test_site_secrets_fail_closed_when_audit_write_fails(monitor_client: TestClient) -> None:
    """If the read cannot be audited, the secrets must not be returned."""
    site = _secret_site()

    async def _failing_create_log(_: LogRepository, **__: object) -> None:
        raise RuntimeError("db down")

    with _patched_site_repos(site):
        original = LogRepository.create_log
        LogRepository.create_log = _failing_create_log  # type: ignore[method-assign, assignment]
        try:
            with TestClient(app, raise_server_exceptions=False) as client:
                response = client.get(f"/api/monitor/sites/{site.id}/secrets")
        finally:
            LogRepository.create_log = original  # type: ignore[method-assign]

    assert response.status_code == 500
    assert _SECRET_TOKEN not in response.text
