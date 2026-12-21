"""External read-only status API for AI/MCP clients (mounted at ``/monitor/external``).

Security model:

* Every route requires an API key with scope ``read:statuses``. The dependency is set on
  the **router**, so a route added here later cannot forget it. User sessions (JWT) are
  not accepted, and keys with this scope do not work on any other endpoint.
* GET only. No writes, no polling triggers, no secrets.
* Each request is audit-logged on ``app.audit.external_api``: key id/name, route, path and
  query parameters, status code and duration. Never request headers (so never the
  ``Authorization`` value) and never response bodies.
"""

import logging
import time
import uuid
from collections.abc import Callable, Coroutine
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response, status
from fastapi.exceptions import RequestValidationError
from fastapi.routing import APIRoute
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db

from ..api_keys.db_models import SCOPE_READ_STATUSES, ApiKeyDB
from ..api_keys.dependencies import require_api_key_scope
from .sanitize import REDACTED, is_secret_key, sanitize_text
from .schemas import ExternalSiteDetail, ExternalSiteSummary, ExternalSnapshotHistory, SnapshotType
from .service import ExternalStatusService

audit_logger = logging.getLogger("app.audit.external_api")

HISTORY_DEFAULT_LIMIT = 20
HISTORY_MAX_LIMIT = 100
_AUDIT_MAX_PARAMS = 10
_AUDIT_MAX_VALUE = 100
_AUDIT_KEY_STATE = "external_api_key"


def _audit_params(request: Request) -> dict[str, str]:
    """Path + query parameters, bounded and masked (they are caller-controlled).

    Auth reads only the ``Authorization`` header, but a client could still put a key in the
    query string by mistake, so secret-like names and credential-looking values are masked.
    """
    params: dict[str, str] = {str(k): sanitize_text(str(v), _AUDIT_MAX_VALUE) for k, v in request.path_params.items()}
    for key, value in list(request.query_params.multi_items())[:_AUDIT_MAX_PARAMS]:
        name = key[:_AUDIT_MAX_VALUE]
        params[name] = REDACTED if is_secret_key(name) or name.lower() == "key" else sanitize_text(value, _AUDIT_MAX_VALUE)
    return params


class AuditedExternalRoute(APIRoute):
    """Route class that writes one audit line per request, including rejected ones (401/422)."""

    def get_route_handler(self) -> Callable[[Request], Coroutine[Any, Any, Response]]:
        original = super().get_route_handler()
        route_path = self.path

        async def handler(request: Request) -> Response:
            started = time.monotonic()
            status_code = status.HTTP_500_INTERNAL_SERVER_ERROR
            try:
                response = await original(request)
                status_code = response.status_code
                return response
            except HTTPException as exc:
                status_code = exc.status_code
                raise
            except RequestValidationError:
                status_code = 422
                raise
            finally:
                key_id, key_name = getattr(request.state, _AUDIT_KEY_STATE, (None, None))
                audit_logger.info(
                    "external api request key_id=%s key_name=%r method=%s route=%s params=%r status=%s duration_ms=%d",
                    key_id,
                    key_name,
                    request.method,
                    route_path,
                    _audit_params(request),
                    status_code,
                    (time.monotonic() - started) * 1000,
                )

        return handler


_require_read_statuses = require_api_key_scope(SCOPE_READ_STATUSES)


async def external_api_key(request: Request, key: Annotated[ApiKeyDB, Depends(_require_read_statuses)]) -> ApiKeyDB:
    """Authenticate with scope ``read:statuses`` and remember the key for the audit line."""
    setattr(request.state, _AUDIT_KEY_STATE, (str(key.id), key.name))
    return key


router = APIRouter(route_class=AuditedExternalRoute, dependencies=[Depends(external_api_key)])


def _service(db: Annotated[AsyncSession, Depends(get_db)]) -> ExternalStatusService:
    return ExternalStatusService(db)


Service = Annotated[ExternalStatusService, Depends(_service)]


@router.get(
    "/sites",
    response_model=list[ExternalSiteSummary],
    summary="Sites with latest health/system/ssl status (API key, scope read:statuses)",
)
async def list_sites(service: Service) -> list[ExternalSiteSummary]:
    return await service.list_sites()


@router.get(
    "/sites/{site_id}",
    response_model=ExternalSiteDetail,
    summary="Site with sanitized latest snapshots (API key, scope read:statuses)",
)
async def get_site(site_id: uuid.UUID, service: Service) -> ExternalSiteDetail:
    detail = await service.get_site(site_id)
    if detail is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Site not found")
    return detail


@router.get(
    "/sites/{site_id}/snapshots/{snapshot_type}",
    response_model=ExternalSnapshotHistory,
    summary="Sanitized snapshot history of one type, newest first (API key, scope read:statuses)",
)
async def get_snapshot_history(
    site_id: uuid.UUID,
    snapshot_type: SnapshotType,
    service: Service,
    limit: Annotated[int, Query(ge=1, le=HISTORY_MAX_LIMIT)] = HISTORY_DEFAULT_LIMIT,
) -> ExternalSnapshotHistory:
    history = await service.history(site_id, snapshot_type, limit)
    if history is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Site not found")
    return history
