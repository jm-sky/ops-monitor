"""Key never leaks; only GET on allowed paths; TLS never disabled; retries bounded."""

from __future__ import annotations

import ast
import datetime as dt
import logging
import ssl
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Any

import httpx
import pytest

from ops_monitor_mcp import tools
from ops_monitor_mcp.client import MSG_NETWORK, MSG_TLS, OpsMonitorClient, OpsMonitorError, is_allowed
from ops_monitor_mcp.config import ConfigError, Secret, Thresholds, load_settings
from ops_monitor_mcp.server import SecretRedactingFilter, build_server, configure_logging
from ops_monitor_mcp.tls import build_ssl_context

from .fixtures import API_KEY, BASE_URL, NOW, FakeApi, summary

SRC = Path(__file__).resolve().parents[1] / "src" / "ops_monitor_mcp"


async def _all_tools(client: OpsMonitorClient) -> list[str]:
    outputs: list[str] = []
    for call in (
        lambda: tools.ops_overview(client, Thresholds(), NOW),
        lambda: tools.ops_site_status(client, "bsm-ksef-prod01", Thresholds(), NOW),
        lambda: tools.ops_site_status(client, "ksef", Thresholds(), NOW),
        lambda: tools.ops_snapshot_history(client, "bsm-ai01", "system", 50),
        lambda: tools.ops_package_updates(client, site="bsm-api01", date_from="2026-12-01", include_automatic=True),
    ):
        try:
            outputs.append(await call())
        except OpsMonitorError as exc:
            outputs.append(exc.message)
    return outputs


# --------------------------------------------------------------------------- key never leaks


def test_settings_repr_hides_key(settings: Any) -> None:
    assert API_KEY not in repr(settings) and API_KEY not in str(settings.api_key)
    assert repr(Secret("abc")) == "Secret('***')"


@pytest.mark.anyio
@pytest.mark.parametrize("status", [None, 401, 403, 500, 404, 302, 418])
async def test_key_not_in_results_or_logs(settings: Any, status: int | None, caplog: pytest.LogCaptureFixture, capsys: pytest.CaptureFixture[str]) -> None:
    api = FakeApi()
    api.status_override = status

    async def no_sleep(_: float) -> None:
        return None

    caplog.set_level(logging.DEBUG)
    async with OpsMonitorClient(settings, transport=httpx.MockTransport(api.handler), sleep=no_sleep) as client:
        outputs = await _all_tools(client)
    captured = capsys.readouterr()
    for blob in [*outputs, caplog.text, captured.out, captured.err, *[r.getMessage() for r in caplog.records]]:
        assert API_KEY not in blob
    assert api.requests, "requests were made"
    assert all(r.headers["Authorization"] == f"Bearer {API_KEY}" for r in api.requests)  # sent, but only as the header


@pytest.mark.anyio
async def test_401_message(settings: Any) -> None:
    api = FakeApi()
    api.status_override = 401
    async with OpsMonitorClient(settings, transport=httpx.MockTransport(api.handler)) as client:
        with pytest.raises(OpsMonitorError) as info:
            await tools.ops_overview(client, Thresholds(), NOW)
    assert info.value.kind == "unauthorized"
    assert "klucz nieprawidłowy, wygasły lub bez wymaganego zakresu" in info.value.message
    assert len(api.requests) == 1  # 4xx is never retried


@pytest.mark.anyio
async def test_key_not_in_network_error_even_if_exception_text_has_it(settings: Any, caplog: pytest.LogCaptureFixture) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError(f"boom {request.headers['Authorization']} {request.url}")

    sleeps: list[float] = []

    async def fake_sleep(seconds: float) -> None:
        sleeps.append(seconds)

    caplog.set_level(logging.DEBUG)
    async with OpsMonitorClient(settings, transport=httpx.MockTransport(handler), sleep=fake_sleep) as client:
        with pytest.raises(OpsMonitorError) as info:
            await client.get_json("/api/monitor/external/sites")
    assert info.value.message == MSG_NETWORK and info.value.kind == "network"
    assert API_KEY not in caplog.text and BASE_URL not in info.value.message
    assert info.value.__suppress_context__  # raised "from None": no chained traceback with the original text
    assert len(sleeps) == 2  # max 2 retries


@pytest.mark.anyio
async def test_mcp_layer_error_has_no_key(settings: Any) -> None:
    api = FakeApi()
    api.status_override = 401
    async with OpsMonitorClient(settings, transport=httpx.MockTransport(api.handler)) as client:
        server = build_server(client, Thresholds())
        from mcp.server.mcpserver.exceptions import ToolError

        with pytest.raises(ToolError) as info:
            await server.call_tool("ops_overview", {})
    assert API_KEY not in str(info.value) and "HTTP 401" in str(info.value)


def test_redacting_filter(capsys: pytest.CaptureFixture[str]) -> None:
    configure_logging(API_KEY)
    try:
        logging.getLogger("third.party").warning("header Authorization: Bearer %s", API_KEY)
        logging.getLogger("third.party").warning(f"inline {API_KEY}")
    finally:
        logging.getLogger().handlers[:] = []
    err = capsys.readouterr().err
    assert API_KEY not in err and err.count("***") == 2
    assert isinstance(SecretRedactingFilter("x"), logging.Filter)


# --------------------------------------------------------------------------- GET on allowed paths only


@pytest.mark.anyio
async def test_tools_send_only_get_to_allowed_paths(client: OpsMonitorClient, api: FakeApi) -> None:
    api.history[(api.sites[0]["id"], "system")] = []
    await _all_tools(client)
    assert len(api.requests) > 10
    for request in api.requests:
        assert request.method == "GET"
        assert is_allowed(request.method, request.url.path), request.url.path
        assert request.content == b""


@pytest.mark.parametrize(
    "method,path,ok",
    [
        ("GET", "/api/monitor/external/sites", True),
        ("GET", "/api/monitor/package-updates", True),
        ("GET", "/api/monitor/external/sites/1d3605af-152f-5479-88ae-f5e6a8820be8/snapshots/ssl", True),
        ("POST", "/api/monitor/external/sites", False),
        ("GET", "/api/monitor/sites", False),
        ("GET", "/api/monitor/sites/1d3605af-152f-5479-88ae-f5e6a8820be8/secrets", False),
        ("GET", "/api/monitor/external/sites/../../api-keys", False),
        ("GET", "/api/monitor/external/sites/1d3605af-152f-5479-88ae-f5e6a8820be8/poll", False),
        ("GET", "/api/monitor/api-keys", False),
        ("DELETE", "/api/monitor/package-updates", False),
    ],
)
def test_allowlist(method: str, path: str, ok: bool) -> None:
    assert is_allowed(method, path) is ok


@pytest.mark.anyio
async def test_client_refuses_other_paths_before_sending(client: OpsMonitorClient, api: FakeApi) -> None:
    for path in ("/api/monitor/sites", "/api/monitor/api-keys", "/api/monitor/external/sites/x/secrets"):
        with pytest.raises(OpsMonitorError) as info:
            await client.get_json(path)
        assert info.value.kind == "blocked"
    assert api.requests == []


@pytest.mark.anyio
async def test_request_hook_blocks_non_get(client: OpsMonitorClient, api: FakeApi) -> None:
    # Bypass get_json: even a direct call through the underlying httpx client is stopped.
    with pytest.raises(OpsMonitorError):
        await client._http.post("/api/monitor/external/sites")
    with pytest.raises(OpsMonitorError):
        await client._http.get("/api/monitor/sites")
    assert api.requests == []


def _code_without_docstrings(path: Path) -> str:
    tree = ast.parse(path.read_text())
    for node in ast.walk(tree):
        body = getattr(node, "body", None)
        if isinstance(body, list) and body and isinstance(body[0], ast.Expr) and isinstance(body[0].value, ast.Constant) and isinstance(body[0].value.value, str):
            body[0] = ast.Pass()
    return ast.unparse(tree)  # comments are dropped too


def test_no_write_helpers_in_source() -> None:
    source = "\n".join(_code_without_docstrings(p) for p in SRC.glob("*.py")).replace(" ", "")
    assert "verify=self.ssl_context" in source
    for forbidden in (".post(", ".put(", ".patch(", ".delete(", "verify=False", "CERT_NONE", "check_hostname=False", "_create_unverified_context"):
        assert forbidden not in source, forbidden


# --------------------------------------------------------------------------- retries


@pytest.mark.anyio
async def test_5xx_retried_twice_then_error(settings: Any) -> None:
    calls: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(1)
        return httpx.Response(503)

    sleeps: list[float] = []

    async def fake_sleep(s: float) -> None:
        sleeps.append(s)

    async with OpsMonitorClient(settings, transport=httpx.MockTransport(handler), sleep=fake_sleep) as client:
        with pytest.raises(OpsMonitorError) as info:
            await client.get_json("/api/monitor/external/sites")
    assert len(calls) == 3 and sleeps == [0.5, 1.5]
    assert info.value.kind == "server" and "HTTP 503" in info.value.message


@pytest.mark.anyio
async def test_5xx_then_success(settings: Any) -> None:
    responses = iter([httpx.Response(502), httpx.Response(200, json=[])])

    async def no_sleep(_: float) -> None:
        return None

    async with OpsMonitorClient(settings, transport=httpx.MockTransport(lambda r: next(responses)), sleep=no_sleep) as client:
        assert await client.get_json("/api/monitor/external/sites") == []


@pytest.mark.anyio
async def test_read_timeout_not_retried(settings: Any) -> None:
    calls: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(1)
        raise httpx.ReadTimeout("slow")

    async with OpsMonitorClient(settings, transport=httpx.MockTransport(handler)) as client:
        with pytest.raises(OpsMonitorError) as info:
            await client.get_json("/api/monitor/external/sites")
    assert info.value.kind == "timeout" and len(calls) == 1


# --------------------------------------------------------------------------- TLS


def _make_cert(tmp_path: Path) -> tuple[Path, Path, Path]:
    crypto = pytest.importorskip("cryptography")
    del crypto
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import NameOID

    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "localhost")])
    now = dt.datetime.now(dt.UTC)
    cert = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - dt.timedelta(days=1))
        .not_valid_after(now + dt.timedelta(days=1))
        .add_extension(x509.SubjectAlternativeName([x509.DNSName("localhost")]), critical=False)
        .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
        .sign(key, hashes.SHA256())
    )
    pem = tmp_path / "ca.pem"
    der = tmp_path / "ca.cer"
    key_file = tmp_path / "key.pem"
    pem.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    der.write_bytes(cert.public_bytes(serialization.Encoding.DER))
    key_file.write_bytes(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
    return pem, der, key_file


def test_ca_missing_file_is_config_error(tmp_path: Path) -> None:
    with pytest.raises(ConfigError, match="Nie można odczytać"):
        build_ssl_context(tmp_path / "nope.cer")


def test_ca_garbage_is_config_error(tmp_path: Path) -> None:
    bad = tmp_path / "bad.cer"
    bad.write_bytes(b"not a certificate")
    with pytest.raises(ConfigError, match="PEM lub DER"):
        build_ssl_context(bad)


def test_ca_pem_and_der_both_load(tmp_path: Path) -> None:
    pem, der, _ = _make_cert(tmp_path)
    for path in (pem, der):
        context = build_ssl_context(path)
        assert context.verify_mode == ssl.CERT_REQUIRED and context.check_hostname
        assert any(c.get("subject") == ((("commonName", "localhost"),),) for c in context.get_ca_certs())


def test_client_context_always_verifies(settings: Any) -> None:
    client = OpsMonitorClient(settings)
    assert client.ssl_context.verify_mode == ssl.CERT_REQUIRED and client.ssl_context.check_hostname


def test_bad_ca_fails_client_construction(tmp_path: Path) -> None:
    s = load_settings({"OPS_MONITOR_URL": BASE_URL, "OPS_MONITOR_API_KEY": API_KEY, "OPS_MONITOR_CA_FILE": str(tmp_path / "missing.cer")})
    with pytest.raises(ConfigError):
        OpsMonitorClient(s, transport=httpx.MockTransport(lambda r: httpx.Response(200)))


@pytest.fixture
def https_server(tmp_path: Path) -> Iterator[tuple[int, Path]]:
    pem, der, key_file = _make_cert(tmp_path)
    sites = [summary(s) for s in FakeApi().sites]

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802
            import json

            body = json.dumps(sites).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args: Any) -> None:
            return

    httpd = HTTPServer(("127.0.0.1", 0), Handler)
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(pem, key_file)
    httpd.socket = context.wrap_socket(httpd.socket, server_side=True)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    try:
        yield httpd.server_address[1], der
    finally:
        httpd.shutdown()
        httpd.server_close()


@pytest.mark.anyio
async def test_untrusted_certificate_gives_tls_error_not_fallback(https_server: tuple[int, Path]) -> None:
    port, _ = https_server
    s = load_settings({"OPS_MONITOR_URL": f"https://localhost:{port}", "OPS_MONITOR_API_KEY": API_KEY})
    async with OpsMonitorClient(s) as client:
        with pytest.raises(OpsMonitorError) as info:
            await client.get_json("/api/monitor/external/sites")
    assert info.value.kind == "tls" and info.value.message == MSG_TLS


@pytest.mark.anyio
async def test_der_ca_file_makes_the_real_handshake_work(https_server: tuple[int, Path]) -> None:
    port, der = https_server
    s = load_settings({"OPS_MONITOR_URL": f"https://localhost:{port}", "OPS_MONITOR_API_KEY": API_KEY, "OPS_MONITOR_CA_FILE": str(der)})
    async with OpsMonitorClient(s) as client:
        sites = await client.get_json("/api/monitor/external/sites")
    assert len(sites) == 20


@pytest.mark.anyio
async def test_hostname_mismatch_is_tls_error(https_server: tuple[int, Path]) -> None:
    port, der = https_server  # certificate is for "localhost", connect via 127.0.0.1 over https? http only allowed for localhost
    s = load_settings({"OPS_MONITOR_URL": f"https://127.0.0.1:{port}", "OPS_MONITOR_API_KEY": API_KEY, "OPS_MONITOR_CA_FILE": str(der)})
    async with OpsMonitorClient(s) as client:
        with pytest.raises(OpsMonitorError) as info:
            await client.get_json("/api/monitor/external/sites")
    assert info.value.kind == "tls"


# --------------------------------------------------------------------------- config


@pytest.mark.parametrize(
    "url,fragment",
    [
        ("https://user:pass@host", "danych uwierzytelniających"),
        ("https://host/?token=x", "query"),
        ("http://bsm-portal02.sklodowscy.local", "https"),
        ("ftp://host", "https://host"),
    ],
)
def test_bad_urls_rejected_without_echo(url: str, fragment: str) -> None:
    with pytest.raises(ConfigError) as info:
        load_settings({"OPS_MONITOR_URL": url, "OPS_MONITOR_API_KEY": API_KEY})
    assert fragment in str(info.value)
    assert "pass" not in str(info.value).replace("hasło", "") and "token=x" not in str(info.value)


def test_missing_key_and_thresholds() -> None:
    with pytest.raises(ConfigError, match="OPS_MONITOR_API_KEY"):
        load_settings({"OPS_MONITOR_URL": BASE_URL})
    s = load_settings({"OPS_MONITOR_URL": BASE_URL + "/", "OPS_MONITOR_API_KEY": API_KEY, "OPS_MONITOR_DISK_PERCENT": "80,5", "OPS_MONITOR_STALE_MINUTES": "30", "OPS_MONITOR_TIMEOUT": "5"})
    assert s.base_url == BASE_URL and s.thresholds.disk_percent == 80.5 and s.thresholds.stale_minutes == 30 and s.timeout == 5
    with pytest.raises(ConfigError, match="OPS_MONITOR_DISK_PERCENT"):
        load_settings({"OPS_MONITOR_URL": BASE_URL, "OPS_MONITOR_API_KEY": API_KEY, "OPS_MONITOR_DISK_PERCENT": "abc"})


@pytest.mark.anyio
async def test_unconfigured_server_explains_in_every_tool() -> None:
    from mcp.server.mcpserver.exceptions import ToolError

    server = build_server(None, Thresholds(), config_error="Brak zmiennej OPS_MONITOR_API_KEY")
    with pytest.raises(ToolError, match="Brak zmiennej OPS_MONITOR_API_KEY"):
        await server.call_tool("ops_overview", {})
