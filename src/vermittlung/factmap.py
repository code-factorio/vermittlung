"""Fact → field writes. A mapping table, not a branch (spec §9)."""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from vermittlung.effects import rp_write
from vermittlung.models import Classification, ClassifierInput, EffectDraft

BUS_WRITABLE = frozenset({"status", "link"})


@dataclass(frozen=True, slots=True)
class FactRule:
    """Match keys on the newest observation payload; emit zero or more writes."""

    match: Mapping[str, Any]
    fields: Mapping[str, str]


DEFAULT_RULES: tuple[FactRule, ...] = (
    FactRule(
        match={"event": "pull_request", "action": "closed", "merged": True},
        fields={"status": "review"},
    ),
    FactRule(match={"event": "workflow_run", "conclusion": "failure"}, fields={}),
    FactRule(match={"event": "workflow_run", "conclusion": "success"}, fields={}),
    FactRule(match={"event": "check_suite"}, fields={}),
    FactRule(match={"event": "deployment_status"}, fields={}),
    FactRule(match={"event": "push"}, fields={}),
    FactRule(match={"event": "create"}, fields={}),
    FactRule(match={"event": "delete"}, fields={}),
)


def load_rules(raw_json: str) -> tuple[FactRule, ...]:
    if not raw_json.strip():
        return DEFAULT_RULES
    data = json.loads(raw_json)
    rules = []
    for item in data:
        rules.append(FactRule(match=item["match"], fields=item.get("fields") or {}))
    return tuple(rules)


def field_write(
    classification: Classification,
    assembled: ClassifierInput,
    rules: Sequence[FactRule] = DEFAULT_RULES,
) -> list[EffectDraft]:
    """Map a fact onto ticket field writes. CI red maps to nothing."""
    if classification.subject is None:
        return []
    payload = _latest_payload(assembled)
    if payload.get("event") == "field_change":
        return _field_change(classification, payload)
    for rule in rules:
        if _matches(payload, rule.match):
            if not rule.fields:
                return []
            return [rp_write(classification, dict(rule.fields))]
    return []


def _latest_payload(assembled: ClassifierInput) -> dict[str, Any]:
    if not assembled.observations:
        return {}
    payload = assembled.observations[-1].get("payload")
    return payload if isinstance(payload, dict) else {}


def _matches(payload: Mapping[str, Any], match: Mapping[str, Any]) -> bool:
    return all(payload.get(key) == value for key, value in match.items())


def _field_change(
    classification: Classification,
    payload: Mapping[str, Any],
) -> list[EffectDraft]:
    field = payload.get("field")
    to = payload.get("to")
    if not isinstance(field, str) or field not in BUS_WRITABLE:
        return []
    if to is None:
        return []
    if field == "link":
        return [rp_write(classification, {"link": str(to)})]
    return [rp_write(classification, {field: str(to)})]
