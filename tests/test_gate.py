"""The gate assigns fact and nothing else. It is a predicate over the case."""

from __future__ import annotations

from vermittlung.assemble import assemble
from vermittlung.gate import GATE_VERSION, assign_fact, holds_prose
from vermittlung.models import Case, Kind, Observation


def _obs(ident: int, *, has_prose: bool) -> Observation:
    return Observation(
        id=ident,
        case_id=1,
        source="github",
        external_id=f"e{ident}",
        payload="{}",
        has_prose=has_prose,
        observed_at="2026-08-14T00:00:00.000Z",
        ingested_at="2026-08-14T00:00:00.000Z",
    )


def test_mixed_case_holds_prose() -> None:
    assert holds_prose([_obs(1, has_prose=False), _obs(2, has_prose=True)])
    assert not holds_prose([_obs(1, has_prose=False)])


def test_gate_assigns_only_fact() -> None:
    case = Case(id=1, source="github", case_key="pr:1", subject="FAC-cccccc")
    assembled = assemble(case, 1, [_obs(1, has_prose=False)])
    draft = assign_fact(case, assembled)
    assert draft.kind is Kind.FACT
    assert draft.classifier_version == GATE_VERSION
    assert draft.served_by == "gate"
    assert draft.assembled_input == assembled.assembled
    assert draft.subject == "FAC-cccccc"
