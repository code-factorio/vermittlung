"""Watermark bounds assembly. Stored bytes are the exact classifier input."""

from __future__ import annotations

from vermittlung.assemble import assemble, parse_assembled
from vermittlung.models import Case, Observation


def _obs(ident: int, body: str = "x") -> Observation:
    return Observation(
        id=ident,
        case_id=1,
        source="github",
        external_id=f"e{ident}",
        payload=f'{{"body":"{body}"}}',
        has_prose=True,
        observed_at="2026-08-14T00:00:00.000Z",
        ingested_at="2026-08-14T00:00:00.000Z",
    )


def test_assembly_excludes_observations_above_watermark() -> None:
    case = Case(id=1, source="github", case_key="pr:1", subject=None)
    assembled = assemble(case, watermark=1, observations=[_obs(1), _obs(2)])
    assert [rec["id"] for rec in assembled.observations] == [1]
    assert assembled.watermark == 1
    replayed = parse_assembled(assembled.assembled)
    assert replayed.assembled == assembled.assembled
    assert replayed.watermark == 1


def test_invalid_payload_is_kept_as_text() -> None:
    case = Case(id=1, source="github", case_key="pr:1", subject=None)
    obs = Observation(
        id=1,
        case_id=1,
        source="github",
        external_id="e1",
        payload="not-json",
        has_prose=True,
        observed_at="t",
        ingested_at="t",
    )
    assembled = assemble(case, 1, [obs])
    assert assembled.observations[0]["payload"] == "not-json"


def test_char_budget_keeps_newest() -> None:
    case = Case(id=1, source="github", case_key="pr:1", subject=None)
    observations = [_obs(i, body="n" * 200) for i in range(1, 6)]
    assembled = assemble(case, 5, observations, char_budget=400)
    ids = [rec["id"] for rec in assembled.observations]
    assert ids[-1] == 5
    assert len(assembled.assembled) <= 800
