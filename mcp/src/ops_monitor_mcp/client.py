"""HTTP client for the Ops Monitor external API: GET only, allowlisted paths, Bearer key.

Guarantees (each covered by tests):

* the only method is GET and the only paths are ``/api/monitor/external/…`` and
  ``/api/monitor/package-updates`` — checked before sending and again in an httpx request
  hook (defense in depth);
* TLS is verified with the system store plus ``OPS_MONITOR_CA_FILE``; there is no code path
  that sets ``verify=False``;
* redirects are not followed (the Bearer header must not travel anywhere else);
* retries only for network errors and 5xx, at most :data:`MAX_RETRIES`, short backoff;
  never for TLS errors, read timeouts or 4xx;
* error messages are fixed strings plus an HTTP status code: never the exception text,
  the request URL, headers or the response body (so never the key).
"""

from __future__ import annotations

import logging
import re
import ssl
import uuid
from collections.abc import Awaitable, Callable, Mapping
from typing import Any

import anyio
import httpx

from . import __version__
from .config import Settings
from .tls import build_ssl_context

logger = logging.getLogger(__name__)

MAX_RETRIES = 2
BACKOFF_SECONDS = (0.5, 1.5)
MAX_RESPONSE_BYTES = 5 * 1024 * 1024

EXTERNAL_PREFIX = "/api/monitor/external"
PACKAGE_UPDATES_PATH = "/api/monitor/package-updates"
SNAPSHOT_TYPES = ("health", "system", "ssl")

_UUID = r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"
ALLOWED_PATHS = (
    re.compile(rf"^{EXTERNAL_PREFIX}/sites$"),
    re.compile(rf"^{EXTERNAL_PREFIX}/sites/{_UUID}$"),
    re.compile(rf"^{EXTERNAL_PREFIX}/sites/{_UUID}/snapshots/(?:health|system|ssl)$"),
    re.compile(rf"^{re.escape(PACKAGE_UPDATES_PATH)}$"),
)

MSG_UNAUTHORIZED = "Ops Monitor odrzucił klucz API (HTTP {status}): klucz nieprawidłowy, wygasły lub bez wymaganego zakresu."
MSG_NOT_FOUND = "Ops Monitor: nie znaleziono zasobu (HTTP 404)."
MSG_NETWORK = "Brak połączenia z Ops Monitor (błąd sieci lub DNS, serwer nieosiągalny). Sprawdź sieć/VPN i OPS_MONITOR_URL."
MSG_TIMEOUT = "Przekroczono czas oczekiwania na odpowiedź Ops Monitor ({timeout:g} s, OPS_MONITOR_TIMEOUT)."
MSG_TLS = "Nie można zweryfikować certyfikatu TLS serwera Ops Monitor. Ustaw OPS_MONITOR_CA_FILE na plik CA firmowego " "(PEM lub DER) i sprawdź, czy nazwa hosta w OPS_MONITOR_URL zgadza się z certyfikatem. Weryfikacja TLS nie jest wyłączana."
MSG_SERVER = "Błąd serwera Ops Monitor (HTTP {status}) po {attempts} próbach."
MSG_REDIRECT = "Ops Monitor odpowiedział przekierowaniem (HTTP {status}); przekierowania nie są śledzone. Sprawdź OPS_MONITOR_URL."
MSG_UNEXPECTED = "Nieoczekiwana odpowiedź Ops Monitor (HTTP {status})."
MSG_BAD_BODY = "Ops Monitor zwrócił odpowiedź, której nie da się odczytać jako JSON."
MSG_TOO_LARGE = "Odpowiedź Ops Monitor jest za duża."
MSG_FORBIDDEN_REQUEST = "Zablokowano żądanie spoza listy dozwolonych (tylko GET na /api/monitor/external/* i /api/monitor/package-updates)."


class OpsMonitorError(Exception):
    """A failure safe to show to the model. ``kind``: unauthorized, not_found, network, timeout, tls, server, invalid, blocked."""

    def __init__(self, message: str, kind: str, status_code: int | None = None) -> None:
        super().__init__(message)
        self.message = message
        self.kind = kind
        self.status_code = status_code


def sites_path() -> str:
    return f"{EXTERNAL_PREFIX}/sites"


def site_path(site_id: str) -> str:
    return f"{EXTERNAL_PREFIX}/sites/{uuid.UUID(site_id)}"


def history_path(site_id: str, snapshot_type: str) -> str:
    if snapshot_type not in SNAPSHOT_TYPES:
        raise OpsMonitorError("Nieznany typ snapshotu (dozwolone: health, system, ssl).", "invalid")
    return f"{EXTERNAL_PREFIX}/sites/{uuid.UUID(site_id)}/snapshots/{snapshot_type}"


def is_allowed(method: str, path: str) -> bool:
    return method.upper() == "GET" and any(p.match(path) for p in ALLOWED_PATHS)


def _is_tls_error(exc: BaseException) -> bool:
    seen: set[int] = set()
    current: BaseException | None = exc
    while current is not None and id(current) not in seen:
        if isinstance(current, ssl.SSLError):
            return True
        seen.add(id(current))
        current = current.__cause__ or current.__context__
    return False


class OpsMonitorClient:
    def __init__(
        self,
        settings: Settings,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
        sleep: Callable[[float], Awaitable[None]] = anyio.sleep,
    ) -> None:
        self._settings = settings
        self._sleep = sleep
        self._prefix = httpx.URL(settings.base_url).path.rstrip("/")
        # Built even when a test transport is injected, so a bad CA file always fails here.
        self.ssl_context: ssl.SSLContext = build_ssl_context(settings.ca_file)
        self._http = httpx.AsyncClient(
            base_url=settings.base_url,
            verify=self.ssl_context,
            timeout=httpx.Timeout(settings.timeout),
            headers={
                "Authorization": f"Bearer {settings.api_key.get()}",
                "Accept": "application/json",
                "User-Agent": f"ops-monitor-mcp/{__version__}",
            },
            follow_redirects=False,
            # No proxies / SSL_CERT_FILE from the environment: the target is an internal host
            # and the trust store must be exactly the one built above.
            trust_env=False,
            transport=transport,
            event_hooks={"request": [self._guard_request]},
        )

    async def __aenter__(self) -> OpsMonitorClient:
        return self

    async def __aexit__(self, *exc: object) -> None:
        await self.aclose()

    async def aclose(self) -> None:
        await self._http.aclose()

    def _relative(self, url_path: str) -> str:
        if self._prefix and url_path.startswith(self._prefix):
            return url_path[len(self._prefix) :]
        return url_path

    async def _guard_request(self, request: httpx.Request) -> None:
        if not is_allowed(request.method, self._relative(request.url.path)):
            raise OpsMonitorError(MSG_FORBIDDEN_REQUEST, "blocked")

    async def get_json(self, path: str, params: Mapping[str, str | int | bool] | None = None) -> Any:
        if not is_allowed("GET", path):
            raise OpsMonitorError(MSG_FORBIDDEN_REQUEST, "blocked")
        query = {k: (str(v).lower() if isinstance(v, bool) else str(v)) for k, v in (params or {}).items()}
        attempts = 0
        while True:
            attempts += 1
            try:
                response = await self._http.get(path, params=query)
            except OpsMonitorError:
                raise
            except httpx.TransportError as exc:
                if _is_tls_error(exc):
                    raise OpsMonitorError(MSG_TLS, "tls") from None
                if isinstance(exc, httpx.ReadTimeout | httpx.WriteTimeout | httpx.PoolTimeout):
                    raise OpsMonitorError(MSG_TIMEOUT.format(timeout=self._settings.timeout), "timeout") from None
                if attempts <= MAX_RETRIES:
                    logger.warning("ops monitor request failed (%s), retrying", type(exc).__name__)
                    await self._sleep(BACKOFF_SECONDS[attempts - 1])
                    continue
                if isinstance(exc, httpx.TimeoutException):
                    raise OpsMonitorError(MSG_TIMEOUT.format(timeout=self._settings.timeout), "timeout") from None
                raise OpsMonitorError(MSG_NETWORK, "network") from None
            if response.status_code >= 500 and attempts <= MAX_RETRIES:
                logger.warning("ops monitor returned HTTP %d, retrying", response.status_code)
                await self._sleep(BACKOFF_SECONDS[attempts - 1])
                continue
            return self._parse(response, attempts)

    def _parse(self, response: httpx.Response, attempts: int) -> Any:
        status = response.status_code
        if status in (401, 403):
            raise OpsMonitorError(MSG_UNAUTHORIZED.format(status=status), "unauthorized", status)
        if status == 404:
            raise OpsMonitorError(MSG_NOT_FOUND, "not_found", status)
        if 300 <= status < 400:
            raise OpsMonitorError(MSG_REDIRECT.format(status=status), "invalid", status)
        if status >= 500:
            raise OpsMonitorError(MSG_SERVER.format(status=status, attempts=attempts), "server", status)
        if status != 200:
            raise OpsMonitorError(MSG_UNEXPECTED.format(status=status), "invalid", status)
        if len(response.content) > MAX_RESPONSE_BYTES:
            raise OpsMonitorError(MSG_TOO_LARGE, "invalid", status)
        try:
            return response.json()
        except ValueError:
            raise OpsMonitorError(MSG_BAD_BODY, "invalid", status) from None
