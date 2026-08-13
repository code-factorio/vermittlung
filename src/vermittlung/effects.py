"""Idempotency keys and effect constructors. Keys derive from the classification."""

from __future__ import annotations

import hashlib

from vermittlung.models import Classification, EffectDraft, EffectKind


def idempotency_key(classification_id: int, effect_kind: str, target: str) -> str:
    """hash(classification_id, effect_kind, target) — stable across tick retries."""
    raw = f"{classification_id}\0{effect_kind}\0{target}".encode()
    return hashlib.sha256(raw).hexdigest()


def escalate(classification: Classification, *, reason: str | None = None) -> EffectDraft:
    payload = {
        "case_id": classification.case_id,
        "classification_id": classification.id,
        "kind": classification.kind.value,
        "subject": classification.subject,
        "reasoning": classification.reasoning,
    }
    if reason is not None:
        payload["reason"] = reason
    target = classification.subject or f"case:{classification.case_id}"
    return EffectDraft(kind=EffectKind.ESCALATE, payload=payload, target=target)


def dispatch_planner(classification: Classification) -> EffectDraft:
    payload = {
        "case_id": classification.case_id,
        "classification_id": classification.id,
        "kind": classification.kind.value,
        "subject": classification.subject,
        "reasoning": classification.reasoning,
    }
    target = classification.subject or f"case:{classification.case_id}"
    return EffectDraft(kind=EffectKind.DISPATCH_PLANNER, payload=payload, target=target)


def dispatch_runner(classification: Classification) -> EffectDraft:
    assert classification.subject is not None
    return EffectDraft(
        kind=EffectKind.DISPATCH_RUNNER,
        payload={"ticket": classification.subject},
        target=classification.subject,
    )


def clear_waiting(classification: Classification) -> EffectDraft:
    assert classification.subject is not None
    return EffectDraft(
        kind=EffectKind.CLEAR_WAITING,
        payload={"ticket": classification.subject},
        target=classification.subject,
    )


def comment(classification: Classification) -> EffectDraft:
    assert classification.subject is not None
    text = _answer_comment(classification)
    return EffectDraft(
        kind=EffectKind.RP_COMMENT,
        payload={"ticket": classification.subject, "text": text},
        target=classification.subject,
    )


def rp_write(classification: Classification, fields: dict[str, str]) -> EffectDraft:
    assert classification.subject is not None
    target = f"{classification.subject}:{','.join(sorted(fields))}"
    return EffectDraft(
        kind=EffectKind.RP_WRITE,
        payload={"ticket": classification.subject, "fields": fields},
        target=target,
    )


def _answer_comment(classification: Classification) -> str:
    """Record the answer. The classifier does not draft comment prose."""
    subject = classification.subject or ""
    return f"answer {subject}\n{classification.reasoning}".strip()
