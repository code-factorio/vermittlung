"""Deterministic router. Keyed on kind, with subject as the second axis."""

from __future__ import annotations

from collections.abc import Sequence

from vermittlung.effects import (
    clear_waiting,
    comment,
    dispatch_planner,
    dispatch_runner,
    escalate,
)
from vermittlung.factmap import DEFAULT_RULES, FactRule, field_write
from vermittlung.models import (
    Classification,
    ClassifierInput,
    EffectDraft,
    Kind,
    TicketLookupResult,
    TicketLookupStatus,
    TicketView,
)


def route(
    classification: Classification,
    assembled: ClassifierInput,
    *,
    escalation_count: int = 0,
    iteration_cap: int = 8,
    ticket: TicketLookupResult | TicketView | None = None,
    fact_rules: Sequence[FactRule] | None = None,
) -> list[EffectDraft]:
    """Map a classification onto effects. The iteration cap overrides the table."""
    if escalation_count >= iteration_cap:
        return [escalate(classification, reason="iteration_cap")]
    if classification.kind == Kind.NOISE:
        return []
    if classification.kind in (Kind.QUESTION, Kind.UNCLEAR):
        return [escalate(classification)]
    if classification.kind in (Kind.NEW_WORK, Kind.CHANGE_REQUEST):
        return [dispatch_planner(classification)]
    if classification.subject is None:
        return [escalate(classification)]
    if classification.kind == Kind.ANSWER:
        return _route_answer(classification, ticket)
    if classification.kind == Kind.FACT:
        rules = DEFAULT_RULES if fact_rules is None else fact_rules
        return field_write(classification, assembled, rules)
    return []


def _route_answer(
    classification: Classification,
    ticket: TicketLookupResult | TicketView | None,
) -> list[EffectDraft]:
    effects = [clear_waiting(classification), comment(classification)]
    effects.extend(maybe_redispatch(classification, ticket))
    return effects


def maybe_redispatch(
    classification: Classification,
    ticket: TicketLookupResult | TicketView | None,
) -> list[EffectDraft]:
    """Re-dispatch if the ticket was waiting on this answer."""
    if isinstance(ticket, TicketLookupResult):
        if ticket.status is TicketLookupStatus.FAILED:
            return []
        ticket = ticket.ticket
    if ticket is None:
        return [dispatch_runner(classification)]
    if ticket.status == "waiting":
        return [dispatch_runner(classification)]
    return []
