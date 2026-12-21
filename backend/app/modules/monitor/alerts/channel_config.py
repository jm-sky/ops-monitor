"""Which alert-channel `config` fields are secrets, and how to expose/merge them safely.

Secrets (Teams incoming-webhook URL, Telegram bot token) are credentials: anyone
holding them can post into the organisation's channels. They are never returned by
the regular alert-channel API, for any role — clients only see `has*` flags. The
values are served solely by the audited admin endpoint
`GET /monitor/alert-channels/{id}/secrets`. See docs/issues/2026-12-21--015.

Serialization is allowlist-based: a config key that is neither a known public field
nor a known secret is dropped from responses (an unknown key might be a credential).
"""

from typing import Any

# type → {config key: response flag}
SECRET_FIELDS: dict[str, dict[str, str]] = {
    "teams": {"webhook_url": "hasWebhookUrl"},
    "telegram": {"bot_token": "hasBotToken"},
    "email": {},
}

# type → config keys that are safe to return as-is
PUBLIC_FIELDS: dict[str, frozenset[str]] = {
    "teams": frozenset(),
    "telegram": frozenset({"chat_id"}),
    "email": frozenset({"to", "subject_prefix"}),
}

# secret config key → key in the /secrets response
SECRET_RESPONSE_KEYS: dict[str, str] = {
    "webhook_url": "webhookUrl",
    "bot_token": "botToken",
}

ALL_SECRET_KEYS: frozenset[str] = frozenset(key for fields in SECRET_FIELDS.values() for key in fields)


def public_config(channel_type: str, config: dict[str, Any] | None) -> dict[str, Any]:
    """Config safe for any API response: public fields + `has*` flags, never secret values."""
    config = config or {}
    allowed = PUBLIC_FIELDS.get(channel_type, frozenset())
    result: dict[str, Any] = {key: value for key, value in config.items() if key in allowed}
    for key, flag in SECRET_FIELDS.get(channel_type, {}).items():
        result[flag] = bool(config.get(key))
    return result


def secret_values(channel_type: str, config: dict[str, Any] | None) -> dict[str, str | None]:
    """Secret values of a channel, keyed for the /secrets response (all known keys, None if unset)."""
    config = config or {}
    type_secrets = SECRET_FIELDS.get(channel_type, {})
    return {SECRET_RESPONSE_KEYS[key]: (config.get(key) or None) if key in type_secrets else None for key in SECRET_RESPONSE_KEYS}


def merge_config_update(channel_type: str, current: dict[str, Any] | None, incoming: dict[str, Any]) -> dict[str, Any]:
    """New config for a PUT: `incoming` replaces the config, except that a secret that is
    missing/empty in `incoming` keeps its stored value (empty input in the UI = unchanged).
    """
    current = current or {}
    merged = dict(incoming)
    for key in SECRET_FIELDS.get(channel_type, {}):
        if not merged.get(key) and current.get(key):
            merged[key] = current[key]
    return merged


def redact(text: str, config: dict[str, Any] | None) -> str:
    """Replace any secret value of `config` that occurs in `text` (defence in depth for error messages)."""
    for key in ALL_SECRET_KEYS:
        value = (config or {}).get(key)
        if isinstance(value, str) and value:
            text = text.replace(value, "***")
    return text
