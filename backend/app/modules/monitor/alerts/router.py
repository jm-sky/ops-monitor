"""FastAPI router for alert channels CRUD + test."""

import logging
import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, Response, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.modules.auth.dependencies import AdminOrOwnerUser, AdminUser, CurrentUser
from app.modules.logs.router import get_log_service
from app.modules.logs.service import LogService

from .channel_config import SECRET_FIELDS, merge_config_update
from .dispatcher import test_channel
from .repositories import AlertChannelRepository, AlertEventRepository
from .schemas import (
    AlertChannelCreate,
    AlertChannelResponse,
    AlertChannelSecretsResponse,
    AlertChannelUpdate,
    AlertEventResponse,
    TestAlertResponse,
)

router = APIRouter()
logger = logging.getLogger(__name__)
# Same audit channel as site secrets — never log the secret values themselves.
audit_logger = logging.getLogger("app.audit.monitor_secrets")


@router.get(
    "/alert-channels",
    response_model=list[AlertChannelResponse],
    summary="List alert channels",
)
async def list_channels(
    _: CurrentUser,
    db: Annotated[AsyncSession, Depends(get_db)],
) -> list[AlertChannelResponse]:
    repo = AlertChannelRepository(db)
    channels = await repo.get_all()
    return [AlertChannelResponse(**c.to_response()) for c in channels]


@router.post(
    "/alert-channels",
    response_model=AlertChannelResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Create alert channel",
)
async def create_channel(
    data: AlertChannelCreate,
    _: AdminUser,
    db: Annotated[AsyncSession, Depends(get_db)],
) -> AlertChannelResponse:
    repo = AlertChannelRepository(db)
    channel_data = {
        "name": data.name,
        "type": data.type,
        "enabled": data.enabled,
        "config": data.config,
        "filters": data.filters.model_dump(),
    }
    channel = await repo.create(channel_data)
    return AlertChannelResponse(**channel.to_response())


@router.get(
    "/alert-channels/{channel_id}",
    response_model=AlertChannelResponse,
    summary="Get alert channel",
)
async def get_channel(
    channel_id: uuid.UUID,
    _: CurrentUser,
    db: Annotated[AsyncSession, Depends(get_db)],
) -> AlertChannelResponse:
    repo = AlertChannelRepository(db)
    channel = await repo.get_by_id(channel_id)
    if not channel:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Channel not found")
    return AlertChannelResponse(**channel.to_response())


@router.get(
    "/alert-channels/{channel_id}/secrets",
    response_model=AlertChannelSecretsResponse,
    summary="Reveal a channel's secret config (webhook URL / bot token; admin/owner, audit-logged)",
)
async def get_channel_secrets(
    channel_id: uuid.UUID,
    current_user: AdminOrOwnerUser,
    db: Annotated[AsyncSession, Depends(get_db)],
    log_service: Annotated[LogService, Depends(get_log_service)],
    response: Response,
) -> AlertChannelSecretsResponse:
    channel = await AlertChannelRepository(db).get_by_id(channel_id)
    if not channel:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Channel not found")

    # Who / which channel / which secrets are set — never the values. `%r` on
    # user-controlled strings prevents log-line forging (e.g. a name containing "\n").
    config = channel.config or {}
    secrets_set = sorted(key for key in SECRET_FIELDS.get(channel.type, {}) if config.get(key))
    user_id = getattr(current_user, "id", None)
    user_email = getattr(current_user, "email", None)
    message = f"monitor.alert_channel_secrets.read user_id={user_id!r} user_email={user_email!r} " f"channel_id={str(channel.id)!r} channel_name={channel.name!r} channel_type={channel.type!r} " f"secrets_set={secrets_set!r}"
    # Durable audit trail (logs table). Fail closed: if the read cannot be audited,
    # the secrets are not returned (exception → 500).
    await log_service.log_info(
        message,
        module="monitor",
        function="get_channel_secrets",
        user_id=str(user_id) if user_id is not None else None,
    )
    audit_logger.warning("%s", message)

    response.headers["Cache-Control"] = "no-store"
    return AlertChannelSecretsResponse(**channel.to_secrets())


@router.put(
    "/alert-channels/{channel_id}",
    response_model=AlertChannelResponse,
    summary="Update alert channel",
)
async def update_channel(
    channel_id: uuid.UUID,
    data: AlertChannelUpdate,
    _: AdminUser,
    db: Annotated[AsyncSession, Depends(get_db)],
) -> AlertChannelResponse:
    repo = AlertChannelRepository(db)
    channel = await repo.get_by_id(channel_id)
    if not channel:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Channel not found")

    update_data = {k: v for k, v in data.model_dump().items() if v is not None}
    if "config" in update_data:
        # A missing/empty secret keeps the stored one — the UI never has the value
        # (it only sees `has*` flags), so an empty input must not wipe the credential.
        update_data["config"] = merge_config_update(channel.type, channel.config, update_data["config"])
    channel = await repo.update(channel, update_data)
    return AlertChannelResponse(**channel.to_response())


@router.delete(
    "/alert-channels/{channel_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Delete alert channel",
)
async def delete_channel(
    channel_id: uuid.UUID,
    _: AdminUser,
    db: Annotated[AsyncSession, Depends(get_db)],
) -> None:
    repo = AlertChannelRepository(db)
    channel = await repo.get_by_id(channel_id)
    if not channel:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Channel not found")
    await repo.delete(channel)


@router.post(
    "/alert-channels/{channel_id}/test",
    response_model=TestAlertResponse,
    summary="Send test alert through channel",
)
async def test_channel_endpoint(
    channel_id: uuid.UUID,
    _: AdminUser,
    db: Annotated[AsyncSession, Depends(get_db)],
) -> TestAlertResponse:
    repo = AlertChannelRepository(db)
    channel = await repo.get_by_id(channel_id)
    if not channel:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Channel not found")

    success, message = await test_channel(channel)
    return TestAlertResponse(success=success, message=message)


# ---------------------------------------------------------------------------
# Alert event log
# ---------------------------------------------------------------------------


@router.get(
    "/alert-events",
    response_model=list[AlertEventResponse],
    summary="List recent alert events",
)
async def list_alert_events(
    _: CurrentUser,
    db: Annotated[AsyncSession, Depends(get_db)],
    limit: int = Query(100, ge=1, le=500),
    site_id: uuid.UUID | None = Query(None),
) -> list[AlertEventResponse]:
    repo = AlertEventRepository(db)
    rows = await repo.get_recent(limit=limit, site_id=site_id)
    return [
        AlertEventResponse(
            id=str(event.id),
            siteId=str(event.site_id),
            siteName=site_name,
            channelId=str(event.channel_id),
            channelName=channel_name,
            alertType=event.alert_type,
            status=event.status,
            sentAt=event.sent_at,
        )
        for event, site_name, channel_name in rows
    ]
