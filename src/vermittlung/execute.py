"""Phase 4 — fire every pending effect. One dead effect must not block the queue."""

from __future__ import annotations

import json
import logging
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from vermittlung.adapters.protocol import Adapter
from vermittlung.dispatch import Dispatcher
from vermittlung.escalate import FileEscalator
from vermittlung.exceptions import PermanentEffectError, TransientEffectError
from vermittlung.models import Effect, EffectKind
from vermittlung.rohrpost import RohrpostClient
from vermittlung.store import Store

log = logging.getLogger(__name__)


@dataclass(slots=True, kw_only=True)
class Executors:
    rohrpost: RohrpostClient
    dispatcher: Dispatcher
    escalator: FileEscalator
    adapters: Mapping[str, Adapter]


def execute_pending(store: Store, executors: Executors, *, max_attempts: int = 5) -> None:
    """Select all pending effects, including a crashed predecessor's stragglers."""
    for effect in store.pending_effects():
        try:
            ref = fire(effect, executors)
        except PermanentEffectError as exc:
            log.warning("effect %s failed permanently: %s", effect.id, exc)
            store.mark_effect_failed(effect.id)
            _escalate_failure(store, executors, effect, str(exc))
            continue
        except TransientEffectError as exc:
            attempts = store.bump_attempts(effect.id)
            log.warning("effect %s transient (%s): %s", effect.id, attempts, exc)
            if attempts >= max_attempts:
                store.mark_effect_failed(effect.id)
                _escalate_failure(store, executors, effect, f"attempts exhausted: {exc}")
            continue
        store.mark_effect_done(effect.id, ref)


def fire(effect: Effect, executors: Executors) -> str:
    payload = json.loads(effect.payload)
    kind = effect.kind
    if kind is EffectKind.ESCALATE:
        return executors.escalator.send(payload, dedupe_key=effect.idempotency_key)
    if kind is EffectKind.RP_WRITE:
        return _rp_write(executors.rohrpost, payload)
    if kind is EffectKind.RP_COMMENT:
        return executors.rohrpost.comment(str(payload["ticket"]), str(payload["text"]))
    if kind is EffectKind.CLEAR_WAITING:
        return _clear_waiting(executors.rohrpost, str(payload["ticket"]))
    if kind is EffectKind.DISPATCH_RUNNER:
        return executors.dispatcher.runner(str(payload["ticket"]))
    if kind is EffectKind.DISPATCH_PLANNER:
        return executors.dispatcher.planner(payload)
    if kind is EffectKind.POST_BACK:
        return _post_back(effect, payload, executors.adapters)
    raise PermanentEffectError(f"unknown effect kind {kind}")


def _rp_write(client: RohrpostClient, payload: dict[str, Any]) -> str:
    ticket = str(payload["ticket"])
    fields = payload.get("fields") or {}
    if "link" in fields and len(fields) == 1:
        remote, _, ref = str(fields["link"]).partition(":")
        if not ref:
            raise PermanentEffectError("link field must be remote:ref")
        return client.link(ticket, remote, ref)
    return client.set_fields(ticket, {str(k): str(v) for k, v in fields.items()})


def _clear_waiting(client: RohrpostClient, ticket: str) -> str:
    view = client.show(ticket)
    if view.status == "waiting":
        return client.set_fields(ticket, {"status": "open"})
    return f"noop:{ticket}"


def _post_back(
    effect: Effect,
    payload: dict[str, Any],
    adapters: Mapping[str, Adapter],
) -> str:
    source = str(payload.get("source") or "")
    adapter = adapters.get(source)
    if adapter is None:
        raise PermanentEffectError(f"no adapter for source {source!r}")
    return adapter.post(effect)


def _escalate_failure(
    store: Store,
    executors: Executors,
    effect: Effect,
    detail: str,
) -> None:
    """A permanent failure marks failed and raises an escalation; the tick continues."""
    classification = store.get_classification(effect.classification_id)
    payload = {
        "reason": "effect_failed",
        "effect_id": effect.id,
        "effect_kind": effect.kind.value,
        "detail": detail,
        "classification_id": effect.classification_id,
        "case_id": classification.case_id if classification else None,
        "subject": classification.subject if classification else None,
    }
    try:
        executors.escalator.send(
            payload,
            dedupe_key=f"effect-failure:{effect.idempotency_key}",
        )
    except Exception as exc:
        log.warning(
            "failure escalation for effect %s failed: %s",
            effect.id,
            exc,
        )
