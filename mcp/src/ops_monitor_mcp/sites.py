"""Find a site by name (case-insensitive, also a fragment) or UUID. Never guesses."""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from typing import Any


@dataclass
class Resolution:
    site: dict[str, Any] | None = None
    candidates: list[dict[str, Any]] = field(default_factory=list)


def _as_uuid(value: str) -> uuid.UUID | None:
    try:
        return uuid.UUID(value)
    except ValueError:
        return None


def resolve_site(query: str, sites: list[dict[str, Any]]) -> Resolution:
    """One match → ``site``; several → ``candidates``; none → empty :class:`Resolution`.

    Order: UUID, exact name (case-insensitive), name fragment. An exact name wins even when
    it is also a fragment of other names (``bsm-api01`` vs ``bsm-api01-old``).
    """
    text = query.strip()
    if not text:
        return Resolution()
    wanted = _as_uuid(text)
    if wanted is not None:
        for site in sites:
            if _as_uuid(str(site.get("id", ""))) == wanted:
                return Resolution(site=site)
        return Resolution()
    needle = text.casefold()
    exact = [s for s in sites if str(s.get("name", "")).casefold() == needle]
    if len(exact) == 1:
        return Resolution(site=exact[0])
    if len(exact) > 1:
        return Resolution(candidates=exact)
    partial = [s for s in sites if needle in str(s.get("name", "")).casefold()]
    if len(partial) == 1:
        return Resolution(site=partial[0])
    return Resolution(candidates=partial)
