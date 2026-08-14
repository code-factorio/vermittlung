"""Echo recognition. Identity, not author — see ADR-0005."""

from __future__ import annotations

import json
from dataclasses import replace
from typing import Any

from vermittlung.models import IncomingObservation

MARKER_PREFIX = "<!-- vermittlung:"
MARKER_TEMPLATE = "<!-- vermittlung:{key} -->"


def comment_marker(idempotency_key: str) -> str:
    return MARKER_TEMPLATE.format(key=idempotency_key)


def marked_body(text: str, idempotency_key: str) -> str:
    return f"{comment_marker(idempotency_key)}\n{text}"


def carries_marker(text: str | None) -> bool:
    return text is not None and MARKER_PREFIX in text


def parse_echo_actors(*groups: str) -> frozenset[str]:
    actors: set[str] = set()
    for group in groups:
        for item in group.split(","):
            name = item.strip()
            if name:
                actors.add(name.casefold())
    return frozenset(actors)


def actor_matches(actor: str | None, echo_actors: frozenset[str]) -> bool:
    if not actor or not echo_actors:
        return False
    return actor.casefold() in echo_actors


def mark_incoming(
    item: IncomingObservation,
    echo_actors: frozenset[str] = frozenset(),
) -> IncomingObservation:
    """Adapter-side recognition: marker in the body, or a configured sync actor."""
    if item.echo:
        return item
    payload = _payload(item.payload)
    body = _text(payload)
    actor = _actor(payload)
    if carries_marker(body) or actor_matches(actor, echo_actors):
        return replace(item, echo=True)
    return item


def _payload(raw: str) -> dict[str, Any]:
    try:
        data = json.loads(raw)
    except json.JSONDecodeError:
        return {}
    return data if isinstance(data, dict) else {}


def _text(payload: dict[str, Any]) -> str:
    parts = [
        payload.get("body"),
        payload.get("text"),
        payload.get("description"),
        payload.get("title"),
    ]
    return "\n".join(str(part) for part in parts if part)


def _actor(payload: dict[str, Any]) -> str | None:
    for key in ("author", "actor", "account_id", "user"):
        value = payload.get(key)
        if isinstance(value, str) and value:
            return value
        if isinstance(value, dict):
            for inner in ("login", "accountId", "account_id", "name", "id", "email"):
                found = value.get(inner)
                if isinstance(found, str) and found:
                    return found
    return None
