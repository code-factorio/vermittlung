"""Schema, dirty derivation, ingest-then-cursor, and the crash boundary."""

from __future__ import annotations

from tests.conftest import make_obs
from vermittlung.models import ClassificationDraft, EffectDraft, EffectKind, Kind
from vermittlung.store import Store


def test_insert_or_ignore_dedupes_overlapping_delivery(store: Store) -> None:
    first = make_obs(external_id="c:1", case_key="pr:1", subject="FAC-aaaaaa")
    store.ingest([first], source="github", new_cursor=None)
    store.ingest([first], source="github", new_cursor=None)
    dirty = store.select_dirty(limit=10)
    assert len(dirty) == 1
    rows = store.observations_upto(dirty[0].case.id, dirty[0].watermark)
    assert len(rows) == 1
    assert dirty[0].case.subject == "FAC-aaaaaa"


def test_cursor_advances_only_after_observations_commit(store: Store) -> None:
    obs = make_obs(external_id="c:2", case_key="pr:2")
    store.ingest([obs], source="github", new_cursor='{"since":"t2"}')
    assert store.cursor("github") == '{"since":"t2"}'


def test_dirty_is_derived_from_watermark(store: Store) -> None:
    store.ingest(
        [make_obs(external_id="a", case_key="pr:3")],
        source="github",
        new_cursor=None,
    )
    dirty = store.select_dirty(limit=10)
    assert len(dirty) == 1
    item = dirty[0]
    draft = ClassificationDraft(
        kind=Kind.NOISE,
        subject=None,
        reasoning="n",
        classifier_version="t",
        served_by="t",
        assembled_input="{}",
        watermark=item.watermark,
    )
    store.write_triage(item.case.id, draft, [])
    assert store.select_dirty(limit=10) == []

    store.ingest(
        [make_obs(external_id="b", case_key="pr:3")],
        source="github",
        new_cursor=None,
    )
    dirty = store.select_dirty(limit=10)
    assert len(dirty) == 1
    assert dirty[0].watermark > item.watermark


def test_write_triage_is_one_transaction(store: Store) -> None:
    store.ingest(
        [make_obs(external_id="c", case_key="pr:4", subject="FAC-bbbbbb")],
        source="github",
        new_cursor=None,
    )
    item = store.select_dirty(limit=1)[0]
    draft = ClassificationDraft(
        kind=Kind.UNCLEAR,
        subject="FAC-bbbbbb",
        reasoning="?",
        classifier_version="t",
        served_by="t",
        assembled_input="{}",
        watermark=item.watermark,
    )
    written = store.write_triage(
        item.case.id,
        draft,
        [
            EffectDraft(
                kind=EffectKind.ESCALATE, payload={"classification_id": 0}, target="FAC-bbbbbb"
            )
        ],
    )
    pending = store.pending_effects()
    assert len(pending) == 1
    assert pending[0].classification_id == written.id
    assert '"classification_id":' in pending[0].payload
    assert pending[0].idempotency_key


def test_batch_cap_leaves_remainder_dirty(store: Store) -> None:
    store.ingest(
        [
            make_obs(external_id="x", case_key="pr:10"),
            make_obs(external_id="y", case_key="pr:11"),
        ],
        source="github",
        new_cursor=None,
    )
    first = store.select_dirty(limit=1)
    assert len(first) == 1
    rest = store.select_dirty(limit=10)
    assert len(rest) == 2


def test_escalation_count_grows_when_case_never_goes_clean(store: Store) -> None:
    store.ingest(
        [
            make_obs(external_id="e1", case_key="pr:9"),
            make_obs(external_id="e2", case_key="pr:9"),
        ],
        source="github",
        new_cursor=None,
    )
    dirty = store.select_dirty(limit=1)[0]
    # Watermark 1 does not cover observation 2 ingested earlier — never clean.
    for _ in range(3):
        store.write_triage(
            dirty.case.id,
            ClassificationDraft(
                kind=Kind.FACT,
                subject=None,
                reasoning="x",
                classifier_version="t",
                served_by="t",
                assembled_input="{}",
                watermark=1,
            ),
            [],
        )
    assert store.escalation_count(dirty.case.id) == 3
