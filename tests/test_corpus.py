"""Corpus replay and gate-sampling audit."""

from __future__ import annotations

from vermittlung.corpus import audit_gate, replay
from vermittlung.models import ClassificationDraft, Kind
from vermittlung.store import Store

from tests.conftest import FixedClassifier, make_obs


def test_replay_reports_disagreement(store: Store) -> None:
    store.ingest(
        [make_obs(external_id="c", case_key="pr:1", has_prose=True, subject="FAC-iiiiii")],
        source="github",
        new_cursor=None,
    )
    item = store.select_dirty(limit=1)[0]
    store.write_triage(
        item.case.id,
        ClassificationDraft(
            kind=Kind.QUESTION,
            subject="FAC-iiiiii",
            reasoning="?",
            classifier_version="old",
            served_by="old",
            assembled_input='{"case_key":"pr:1","observations":[],"source":"github","subject":"FAC-iiiiii","watermark":1}',
            watermark=item.watermark,
        ),
        [],
    )
    report = replay(store, FixedClassifier(kind=Kind.ANSWER, subject="FAC-iiiiii"))
    assert report.compared == 1
    assert len(report.disagreements) == 1
    assert report.disagreements[0].stored_kind is Kind.QUESTION
    assert report.disagreements[0].replayed_kind is Kind.ANSWER


def test_audit_gate_only_replays_gated_rows(store: Store) -> None:
    store.ingest(
        [make_obs(external_id="c", case_key="pr:1", has_prose=False)],
        source="github",
        new_cursor=None,
    )
    item = store.select_dirty(limit=1)[0]
    store.write_triage(
        item.case.id,
        ClassificationDraft(
            kind=Kind.FACT,
            subject=None,
            reasoning="gate",
            classifier_version="gate:v1",
            served_by="gate",
            assembled_input='{"case_key":"pr:1","observations":[],"source":"github","subject":null,"watermark":1}',
            watermark=item.watermark,
        ),
        [],
    )
    report = audit_gate(store, FixedClassifier(kind=Kind.NOISE))
    assert report.compared == 1
    assert report.disagreements[0].replayed_kind is Kind.NOISE
