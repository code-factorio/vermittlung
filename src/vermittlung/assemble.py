"""Context assembly. Deterministic Python; not a prompting problem."""

from __future__ import annotations

import json
from typing import Any

from vermittlung.models import Case, ClassifierInput, Observation


def assemble(
    case: Case,
    watermark: int,
    observations: list[Observation],
    *,
    char_budget: int = 24_000,
) -> ClassifierInput:
    """Build the exact bytes the classifier will see, reading only id <= watermark."""
    bounded = [obs for obs in observations if obs.id <= watermark]
    records = [_record(obs) for obs in bounded]
    records = _enforce_budget(records, char_budget)
    document: dict[str, Any] = {
        "case_key": case.case_key,
        "observations": records,
        "source": case.source,
        "subject": case.subject,
        "watermark": watermark,
    }
    assembled = json.dumps(document, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return ClassifierInput(
        source=case.source,
        case_key=case.case_key,
        subject=case.subject,
        watermark=watermark,
        observations=tuple(records),
        assembled=assembled,
    )


def parse_assembled(assembled: str) -> ClassifierInput:
    """Rehydrate a stored assembled_input for replay."""
    document = json.loads(assembled)
    records = tuple(document.get("observations") or ())
    return ClassifierInput(
        source=document.get("source", ""),
        case_key=document.get("case_key", ""),
        subject=document.get("subject"),
        watermark=int(document.get("watermark") or 0),
        observations=records,
        assembled=assembled,
    )


def _record(obs: Observation) -> dict[str, Any]:
    try:
        payload: Any = json.loads(obs.payload)
    except json.JSONDecodeError:
        payload = obs.payload
    return {
        "echo": obs.echo,
        "external_id": obs.external_id,
        "has_prose": obs.has_prose,
        "id": obs.id,
        "observed_at": obs.observed_at,
        "payload": payload,
    }


def _enforce_budget(records: list[dict[str, Any]], char_budget: int) -> list[dict[str, Any]]:
    """Keep the newest observations; drop or shrink older payloads if over budget."""
    encoded = [
        json.dumps(r, ensure_ascii=False, sort_keys=True, separators=(",", ":")) for r in records
    ]
    total = sum(len(item) for item in encoded)
    if total <= char_budget:
        return records
    kept = list(records)
    # Drop oldest first, always keep the newest one.
    while (
        len(kept) > 1 and sum(len(json.dumps(r, separators=(",", ":"))) for r in kept) > char_budget
    ):
        kept.pop(0)
    if kept:
        newest = kept[-1]
        blob = json.dumps(newest, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        if len(blob) > char_budget:
            payload = newest.get("payload")
            if isinstance(payload, dict):
                newest = {**newest, "payload": _trim_payload(payload, char_budget)}
                kept[-1] = newest
    return kept


def _trim_payload(payload: dict[str, Any], budget: int) -> dict[str, Any]:
    trimmed = dict(payload)
    for key in ("body", "text", "log", "failed_jobs"):
        value = trimmed.get(key)
        if isinstance(value, str) and len(value) > 500:
            trimmed[key] = value[:500] + "…"
        if isinstance(value, list) and len(value) > 12:
            trimmed[key] = value[:12]
    blob = json.dumps(trimmed, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    if len(blob) > budget:
        trimmed = {k: trimmed[k] for k in ("event", "action", "conclusion", "repo") if k in trimmed}
    return trimmed
