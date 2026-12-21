"""Sanitize snapshot ``raw_data`` before it leaves Ops Monitor through the external API.

Everything in ``raw_data`` was produced by a monitored service, so it is treated as
untrusted: it may carry client identifiers, personal data, credentials echoed back in
URLs, or text written to steer an AI reader (prompt injection). This module:

* bounds the payload: depth, list length, dict size, string length (``MAX_STRING_LENGTH``)
  and total serialized size (``MAX_SNAPSHOT_BYTES``; on overflow top-level keys are dropped
  and ``_truncated: true`` is added);
* masks in every string: URL query strings (absolute and relative), fragments, userinfo and
  secret-looking path segments; ``token=…`` / ``Bearer …`` / ``opsm_…`` credentials;
  ``id_klienta=…``-style identifiers (also camelCase, URL-encoded, escaped JSON);
  ``client 123`` numbers; e-mail addresses; NIP/PESEL-like digit runs;
* masks NIP/PESEL-like integers;
* redacts everything under secret-like keys (``token``, ``password``, ``webhook_url`` …) and
  client/person identifier keys (``id_klienta``, ``idBiura``, ``clientId``, ``nip`` …). Key
  classification uses the *raw* key, before the key itself is sanitized or truncated;
* moves free-text fields (``errors``, ``reason``, ``last_error``, ``meta``, and string values
  of keys like ``error_message`` / ``description`` / ``output``) out of the data into a
  separate map so the API can label them ``untrusted``.

Pattern-based masking of free text is best effort: a bare number with no recognisable label
(e.g. a 7-digit client number in prose) cannot be told apart from a metric. Clients must
still treat every string in ``data`` as service-provided.

Pure functions only — no I/O, no settings — so it can be unit-tested exhaustively.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlsplit

REDACTED = "***"
MAX_STRING_LENGTH = 500
MAX_KEY_LENGTH = 100
MAX_LIST_ITEMS = 100
MAX_DICT_ITEMS = 200
MAX_DEPTH = 8
MAX_SNAPSHOT_BYTES = 16 * 1024
TRUNCATED_MARKER = "…[truncated]"
TRUNCATED_KEY = "_truncated"
OMITTED_KEYS_KEY = "_omittedKeys"
# Raw keys longer than this are classified on a prefix only (bounds regex work on hostile input).
_KEY_CLASSIFY_LIMIT = 256

# Free-text fields written by the monitored service (health contract: components.*.reason,
# errors, meta; KSeF callbacks: last_error). Always moved, whatever the value type.
UNTRUSTED_KEYS = frozenset({"errors", "error", "reason", "lasterror", "message", "detail", "details", "meta"})
# Normalized key fragments that mark free text; moved only when the value is text.
_UNTRUSTED_KEY_FRAGMENTS = ("error", "reason", "message", "msg", "detail", "description", "desc", "output", "stderr", "stdout", "statustext")

# A key whose normalized name (lowercase, no separators, trailing digits removed) ends with
# one of these holds a secret.
_SECRET_KEY_SUFFIXES = (
    "token",
    "password",
    "passwd",
    "pwd",
    "secret",
    "apikey",
    "authorization",
    "webhookurl",
    "webhook",
    "cookie",
    "privatekey",
    "credentials",
    "credential",
)
_SECRET_KEY_FRAGMENTS = ("password", "secret", "privatekey")

# Normalized key fragments naming a client / office / person.
_PERSON_FRAGMENTS = ("klient", "client", "customer", "biur", "office", "tenant", "user", "person", "account", "kontrahent")
_NATIONAL_ID_KEY_PREFIXES = ("nip", "pesel", "regon")
_RAW_ID_PREFIX_RE = re.compile(r"^(?:id[_-]|(?-i:[iI]d[A-Z]))", re.IGNORECASE)

_URL_RE = re.compile(r"\b[a-z][a-z0-9+.-]*://[^\s\"'<>]+", re.IGNORECASE)
# A query string attached to a relative URL / host-path token: "/api/x?token=abc".
_RELATIVE_QUERY_RE = re.compile(r"(?<=[\w/.\-])\?(?=[^\s\"'<>]*=)[^\s\"'<>]+")
# Optional escaped quote around keys ("key", \"key\") and =, :, %3D, %3A separators.
_Q = r"(?:\\)?[\"']?"
_SEP = r"\s*(?:[=:]|%3[dDaA])\s*"
_PAIR_VALUE = r"(?P<value>[^\s&,;\"'}\])\\]+)"
_PERSONAL_ID_KEY = r"(?:id[_-]\w+|(?-i:[iI]d[A-Z])\w*" r"|\w*(?:klient|client|customer|biur|office|tenant|user|person|account|kontrahent)\w*?[_-]?id" r"|nip\w*|pesel\w*|regon\w*)"
_IDENTIFIER_PAIR_RE = re.compile(rf"(?P<key>\b{_PERSONAL_ID_KEY}\b{_Q}{_SEP}{_Q}){_PAIR_VALUE}", re.IGNORECASE)
_SECRET_PAIR_RE = re.compile(
    rf"(?P<key>\b[\w-]*(?:token|password|passwd|pwd|secret|api[_-]?key|authorization|cookie|credentials?)\b{_Q}{_SEP}{_Q}){_PAIR_VALUE}",
    re.IGNORECASE,
)
# "Bearer <x>", "Basic <x>" and Ops Monitor keys anywhere in text.
_AUTH_SCHEME_RE = re.compile(r"\b(?P<scheme>Bearer|Basic)\s+[A-Za-z0-9._~+/=-]+", re.IGNORECASE)
_OPSM_KEY_RE = re.compile(r"\bopsm_[A-Za-z0-9_-]+")
# "client 1001693", "klienta nr 1234", "customer #555": a client number without key=value form.
_CLIENT_NUMBER_RE = re.compile(
    r"(?P<key>\b(?:client|klient|klienta|kliencie|customer|biuro|biura|office)\b[\s#:=-]*(?:(?:nr|no)\.?\s*)?)(?P<value>\d{3,})",
    re.IGNORECASE,
)
_EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,}")
# NIP (10 digits, optionally 123-456-78-90 / 123-45-67-890) and PESEL (11 digits). Dots are
# excluded from the boundaries so IP addresses and version strings are not touched.
_NATIONAL_ID_RE = re.compile(r"(?<![\d.\-])(?:\d{10,11}|\d{3}-\d{3}-\d{2}-\d{2}|\d{3}-\d{2}-\d{2}-\d{3})(?![\d.\-])")
# Path segments that look like credentials: long opaque tokens (with a digit) or containing "@".
_SECRET_SEGMENT_RE = re.compile(r"^(?=.*\d)[A-Za-z0-9_\-:]{24,}$|@")
# Hosts whose URL path itself is the credential.
_SECRET_PATH_HOSTS = ("webhook.office.com", "hooks.slack.com", "api.telegram.org", "discord.com", "discordapp.com")


@dataclass
class SanitizedData:
    """Sanitized snapshot payload: trusted-shape ``data`` plus labelled free text."""

    data: dict[str, Any] | None
    untrusted: dict[str, Any] = field(default_factory=dict)
    truncated: bool = False


def _normalize_key(key: str) -> str:
    return re.sub(r"[\s_\-.]", "", key[:_KEY_CLASSIFY_LIMIT].lower())


def is_secret_key(key: str) -> bool:
    normalized = _normalize_key(key)
    stem = normalized.rstrip("0123456789")
    return stem.endswith(_SECRET_KEY_SUFFIXES) or any(f in normalized for f in _SECRET_KEY_FRAGMENTS)


def is_identifier_key(key: str) -> bool:
    """Key naming a client/office/person identifier or contact (decided on the raw key)."""
    raw = key[:_KEY_CLASSIFY_LIMIT]
    normalized = _normalize_key(raw)
    if normalized.startswith(_NATIONAL_ID_KEY_PREFIXES) or "email" in normalized or normalized == "mail":
        return True
    if _RAW_ID_PREFIX_RE.match(raw):
        return True
    names_person = any(f in normalized for f in _PERSON_FRAGMENTS)
    return names_person and (normalized.endswith("id") or normalized.startswith("id") or normalized.endswith("ids"))


def strip_url(url: str) -> str:
    """Return *url* without userinfo, query string, fragment and secret-looking path segments."""
    try:
        parts = urlsplit(url)
        host = parts.hostname or ""
        port = parts.port
    except ValueError:
        return REDACTED
    if not parts.scheme or not host:
        return REDACTED
    netloc = f"[{host}]" if ":" in host else host
    if port is not None:
        netloc = f"{netloc}:{port}"
    if host.endswith(_SECRET_PATH_HOSTS):
        path = f"/{REDACTED}" if parts.path not in ("", "/") else parts.path
    else:
        path = "/".join(REDACTED if _SECRET_SEGMENT_RE.search(seg) else seg for seg in parts.path.split("/"))
    suffix = f"?{REDACTED}" if parts.query else ""
    return f"{parts.scheme}://{netloc}{path}{suffix}"


def strip_optional_url(url: str | None) -> str | None:
    return strip_url(url) if url else url


def _truncate(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    return text[: max(limit - len(TRUNCATED_MARKER), 0)] + TRUNCATED_MARKER


def sanitize_text(text: str, limit: int = MAX_STRING_LENGTH) -> str:
    """Mask URLs, credentials, identifiers, e-mails and NIP/PESEL-like numbers, then truncate."""
    # Bound regex work on hostile input; anything past this is cut anyway.
    text = text[: max(limit * 4, 2000)]
    text = _URL_RE.sub(lambda m: strip_url(m.group(0)), text)
    text = _RELATIVE_QUERY_RE.sub(f"?{REDACTED}", text)
    text = _AUTH_SCHEME_RE.sub(lambda m: f"{m.group('scheme')} {REDACTED}", text)
    text = _OPSM_KEY_RE.sub(f"opsm_{REDACTED}", text)
    text = _SECRET_PAIR_RE.sub(lambda m: f"{m.group('key')}{REDACTED}", text)
    text = _IDENTIFIER_PAIR_RE.sub(lambda m: f"{m.group('key')}{REDACTED}", text)
    text = _CLIENT_NUMBER_RE.sub(lambda m: f"{m.group('key')}{REDACTED}", text)
    text = _EMAIL_RE.sub(f"{REDACTED}@{REDACTED}", text)
    text = _NATIONAL_ID_RE.sub(REDACTED, text)
    return _truncate(text, limit)


def _sanitize_value(value: Any, depth: int) -> Any:
    if isinstance(value, str):
        return sanitize_text(value)
    if value is None or isinstance(value, bool | float):
        return value
    if isinstance(value, int):
        return REDACTED if _NATIONAL_ID_RE.fullmatch(str(abs(value))) else value
    if depth >= MAX_DEPTH:
        return TRUNCATED_MARKER
    if isinstance(value, dict):
        out: dict[str, Any] = {}
        items = list(value.items())
        for raw_key, item in items[:MAX_DICT_ITEMS]:
            raw = str(raw_key)
            key = sanitize_text(raw, MAX_KEY_LENGTH)
            if is_secret_key(raw) or is_identifier_key(raw):
                # Whole subtree: a list/dict of client ids is still client ids.
                out[key] = REDACTED if item is not None else None
            else:
                out[key] = _sanitize_value(item, depth + 1)
        if len(items) > MAX_DICT_ITEMS:
            out[OMITTED_KEYS_KEY] = len(items) - MAX_DICT_ITEMS
        return out
    if isinstance(value, list | tuple):
        sanitized = [_sanitize_value(item, depth + 1) for item in value[:MAX_LIST_ITEMS]]
        if len(value) > MAX_LIST_ITEMS:
            sanitized.append(f"{TRUNCATED_MARKER} {len(value) - MAX_LIST_ITEMS} more")
        return sanitized
    # Anything else (not expected from JSONB) is stringified and treated as text.
    return sanitize_text(str(value))


def json_size(value: Any) -> int:
    return len(json.dumps(value, ensure_ascii=False, separators=(",", ":"), default=str).encode("utf-8"))


def _fit_to_size(data: dict[str, Any], limit: int) -> tuple[dict[str, Any], bool]:
    """Keep top-level keys (in order) while the serialized payload stays within *limit* bytes.

    Keys that do not fit are skipped and later, smaller keys are still tried, so a single
    huge value does not hide the small status fields after it. Sizes are summed per item
    (linear), not re-serialized per candidate.
    """
    if json_size(data) <= limit:
        return data, False
    kept: dict[str, Any] = {TRUNCATED_KEY: True}
    total = json_size(kept)
    for key, value in data.items():
        item_size = json_size({key: value}) - 2 + 1  # drop braces, add the comma
        if total + item_size <= limit:
            kept[key] = value
            total += item_size
    return kept, True


def _is_untrusted(key: str, value: Any) -> bool:
    normalized = _normalize_key(key)
    if normalized in UNTRUSTED_KEYS:
        return True
    is_text = isinstance(value, str) or (isinstance(value, list) and any(isinstance(v, str) for v in value))
    return is_text and any(f in normalized for f in _UNTRUSTED_KEY_FRAGMENTS)


def _split_untrusted(value: Any, path: str, sink: dict[str, Any]) -> Any:
    if isinstance(value, dict):
        out: dict[str, Any] = {}
        for key, item in value.items():
            item_path = f"{path}.{key}" if path else key
            if _is_untrusted(key, item):
                sink[item_path] = item
            else:
                out[key] = _split_untrusted(item, item_path, sink)
        return out
    if isinstance(value, list):
        return [_split_untrusted(item, f"{path}[{i}]", sink) for i, item in enumerate(value)]
    return value


def sanitize_snapshot_data(raw: Any, max_bytes: int = MAX_SNAPSHOT_BYTES) -> SanitizedData:
    """Sanitize a snapshot's ``raw_data`` for external clients (see module docstring)."""
    if raw is None:
        return SanitizedData(data=None)
    cleaned = _sanitize_value(raw if isinstance(raw, dict) else {"value": raw}, depth=0)
    fitted, truncated = _fit_to_size(cleaned, max_bytes)
    untrusted: dict[str, Any] = {}
    data = _split_untrusted(fitted, "", untrusted)
    return SanitizedData(data=data, untrusted=untrusted, truncated=truncated)


def find_unredacted_secrets(value: Any, path: str = "") -> list[str]:
    """Return paths of secret-like keys whose value is not redacted (used by response validators)."""
    found: list[str] = []
    if isinstance(value, dict):
        for key, item in value.items():
            item_path = f"{path}.{key}" if path else str(key)
            if is_secret_key(str(key)) and item not in (None, REDACTED):
                found.append(item_path)
            else:
                found.extend(find_unredacted_secrets(item, item_path))
    elif isinstance(value, list):
        for i, item in enumerate(value):
            found.extend(find_unredacted_secrets(item, f"{path}[{i}]"))
    return found
