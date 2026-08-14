"""Routing table, subject-less escalation, and the iteration cap."""

from __future__ import annotations

from vermittlung.assemble import assemble
from vermittlung.models import (
    Case,
    Classification,
    Kind,
    Observation,
    TicketView,
)
from vermittlung.route import route


def _cls(kind: Kind, subject: str | None = "FAC-dddddd") -> Classification:
    return Classification(
        id=1,
        case_id=1,
        kind=kind,
        subject=subject,
        reasoning="because",
        classifier_version="t",
        served_by="t",
        assembled_input="{}",
        watermark=1,
        created_at="t",
    )


def _assembled(payload: str = '{"event":"issue_comment"}') -> object:
    case = Case(id=1, source="github", case_key="pr:1", subject="FAC-dddddd")
    obs = Observation(
        id=1,
        case_id=1,
        source="github",
        external_id="e1",
        payload=payload,
        has_prose=False,
        observed_at="t",
        ingested_at="t",
    )
    return assemble(case, 1, [obs])


def test_noise_emits_nothing() -> None:
    assert route(_cls(Kind.NOISE), _assembled()) == []  # type: ignore[arg-type]


def test_subjectless_noise_emits_nothing() -> None:
    assert route(_cls(Kind.NOISE, subject=None), _assembled()) == []  # type: ignore[arg-type]


def test_question_and_unclear_escalate() -> None:
    for kind in (Kind.QUESTION, Kind.UNCLEAR):
        effects = route(_cls(kind), _assembled())  # type: ignore[arg-type]
        assert [e.kind.value for e in effects] == ["escalate"]


def test_new_work_and_change_request_dispatch_planner() -> None:
    for kind in (Kind.NEW_WORK, Kind.CHANGE_REQUEST):
        effects = route(_cls(kind), _assembled())  # type: ignore[arg-type]
        assert [e.kind.value for e in effects] == ["dispatch_planner"]


def test_subjectless_escalates() -> None:
    effects = route(_cls(Kind.ANSWER, subject=None), _assembled())  # type: ignore[arg-type]
    assert [e.kind.value for e in effects] == ["escalate"]


def test_answer_clears_waiting_comments_and_redispatches() -> None:
    ticket = TicketView(id="FAC-dddddd", status="waiting")
    effects = route(_cls(Kind.ANSWER), _assembled(), ticket=ticket)  # type: ignore[arg-type]
    assert [e.kind.value for e in effects] == [
        "clear_waiting",
        "rp_comment",
        "dispatch_runner",
    ]


def test_answer_skips_redispatch_when_not_waiting() -> None:
    ticket = TicketView(id="FAC-dddddd", status="open")
    effects = route(_cls(Kind.ANSWER), _assembled(), ticket=ticket)  # type: ignore[arg-type]
    assert [e.kind.value for e in effects] == ["clear_waiting", "rp_comment"]


def test_fact_pr_merged_writes_review() -> None:
    payload = '{"event":"pull_request","action":"closed","merged":true}'
    effects = route(_cls(Kind.FACT), _assembled(payload))  # type: ignore[arg-type]
    assert len(effects) == 1
    assert effects[0].kind.value == "rp_write"
    assert effects[0].payload["fields"] == {"status": "review"}


def test_fact_ci_red_writes_nothing() -> None:
    payload = '{"event":"workflow_run","conclusion":"failure"}'
    effects = route(_cls(Kind.FACT), _assembled(payload))  # type: ignore[arg-type]
    assert effects == []


def test_iteration_cap_overrides_kind() -> None:
    effects = route(
        _cls(Kind.NOISE),
        _assembled(),  # type: ignore[arg-type]
        escalation_count=8,
        iteration_cap=8,
    )
    assert [e.kind.value for e in effects] == ["escalate"]
    assert effects[0].payload["reason"] == "iteration_cap"
