"""TLS context with the company CA. Verification is never disabled.

The company CA is often distributed as a DER ``.cer`` file. ``cafile=`` accepts PEM only,
so the file is read and passed as ``cadata`` (``str`` for PEM, ``bytes`` for DER).
"""

from __future__ import annotations

import ssl
from pathlib import Path

from .config import ConfigError

_PEM_MARKER = b"-----BEGIN CERTIFICATE-----"
_MAX_CA_BYTES = 1024 * 1024


def build_ssl_context(ca_file: Path | None) -> ssl.SSLContext:
    """System trust store plus *ca_file* (PEM or DER). Always ``CERT_REQUIRED`` + hostname check."""
    context = ssl.create_default_context(purpose=ssl.Purpose.SERVER_AUTH)
    if ca_file is not None:
        try:
            raw = ca_file.read_bytes()[: _MAX_CA_BYTES + 1]
        except OSError:
            raise ConfigError("Nie można odczytać pliku OPS_MONITOR_CA_FILE (sprawdź ścieżkę i uprawnienia)") from None
        if not raw or len(raw) > _MAX_CA_BYTES:
            raise ConfigError("Plik OPS_MONITOR_CA_FILE jest pusty lub za duży")
        try:
            if _PEM_MARKER in raw:
                context.load_verify_locations(cadata=raw.decode("ascii", errors="strict"))
            else:
                context.load_verify_locations(cadata=raw)
        except (ssl.SSLError, ValueError, UnicodeDecodeError):
            raise ConfigError("Plik OPS_MONITOR_CA_FILE nie zawiera poprawnego certyfikatu CA (oczekiwany PEM lub DER)") from None
    # create_default_context already sets these; asserted so a future edit cannot weaken them.
    context.check_hostname = True
    context.verify_mode = ssl.CERT_REQUIRED
    return context
