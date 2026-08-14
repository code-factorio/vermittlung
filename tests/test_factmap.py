"""Fact mapping table: CI red is nothing; field changes write mapped fields."""

from __future__ import annotations

from vermittlung.assemble import assemble
from vermittlung.factmap import DEFAULT_RULES, field_write, load_rules
from vermittlung.models import Case, Classification, Kind, Observation


def _fact(payload: str, subject: str | None = "FAC-kkkkkk") -> tuple[Classification, object]:
    case = Case(id=1, source="github", case_key="pr:1", subject=subject)
    obs = Observation(
        id=1,
        case_id=1,
        source="github",
        external_id="e",
        payload=payload,
        has_prose=False,
        observed_at="t",
        ingested_at="t",
    )
    assembled = assemble(case, 1, [obs])
    classification = Classification(
        id=1,
        case_id=1,
        kind=Kind.FACT,
        subject=subject,
        reasoning="gate",
        classifier_version="gate:v1",
        served_by="gate",
        assembled_input=assembled.assembled,
        watermark=1,
        created_at="t",
    )
    return classification, assembled


def test_field_change_writes_status() -> None:
    classification, assembled = _fact(
        '{"event":"field_change","field":"status","from":"open","to":"review"}'
    )
    effects = field_write(classification, assembled)  # type: ignore[arg-type]
    assert effects[0].payload["fields"] == {"status": "review"}


def test_field_change_ignores_planner_fields() -> None:
    classification, assembled = _fact(
        '{"event":"field_change","field":"priority","from":"1","to":"0"}'
    )
    assert field_write(classification, assembled) == []  # type: ignore[arg-type]


def test_load_rules_from_json() -> None:
    assert load_rules("") is DEFAULT_RULES
    rules = load_rules('[{"match":{"event":"x"},"fields":{"status":"open"}}]')
    assert rules[0].fields == {"status": "open"}


def test_subjectless_fact_writes_nothing() -> None:
    classification, assembled = _fact(
        '{"event":"pull_request","action":"closed","merged":true}',
        subject=None,
    )
    assert field_write(classification, assembled) == []  # type: ignore[arg-type]
