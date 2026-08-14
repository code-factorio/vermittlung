"""Tick phases: ingest, dirty select, triage, execute. Safe to re-run."""

from __future__ import annotations

from pathlib import Path

import pytest

from tests.conftest import (
    FakeAdapter,
    FakeRohrpost,
    FixedClassifier,
    RecordingDispatcher,
    make_deps,
    make_obs,
)
from vermittlung.db import TickLock
from vermittlung.exceptions import TickLockedError, TransientEffectError
from vermittlung.ingest import ingest_adapter
from vermittlung.models import ClassificationDraft, ClassifierInput, Kind
from vermittlung.store import Store
from vermittlung.tick import run_tick


def test_comment_produces_escalation(store: Store, settings, tmp_path: Path) -> None:
    adapter = FakeAdapter(
        "github",
        polled=[
            make_obs(
                external_id="c:1",
                case_key="pr:1",
                payload='{"event":"issue_comment","body":"why?"}',
                has_prose=True,
            )
        ],
    )
    deps = make_deps(
        store,
        settings,
        adapter=adapter,
        classifier=FixedClassifier(kind=Kind.UNCLEAR),
    )
    result = run_tick(deps)
    assert result.classified == 1
    assert settings.escalation_path.is_file()
    text = settings.escalation_path.read_text(encoding="utf-8")
    assert "unclear" in text
    assert store.select_dirty(limit=10) == []
    assert store.pending_effects() == []


def test_classifier_failure_isolated_per_case_and_effects_still_execute(
    store: Store, settings
) -> None:
    class SelectivelyFailingClassifier:
        version = "selective:v1"

        def classify(self, assembled: ClassifierInput) -> ClassificationDraft:
            if assembled.case_key == "pr:bad":
                raise ValueError("malformed model response")
            return ClassificationDraft(
                kind=Kind.NOISE,
                subject=assembled.subject,
                reasoning="irrelevant",
                classifier_version=self.version,
                served_by="selective-model",
                assembled_input=assembled.assembled,
                watermark=assembled.watermark,
            )

    settings = settings.model_copy(update={"classifier_concurrency": 2})
    adapter = FakeAdapter(
        "github",
        polled=[
            make_obs(external_id="bad", case_key="pr:bad", has_prose=True),
            make_obs(external_id="good", case_key="pr:good", has_prose=True),
        ],
    )
    deps = make_deps(store, settings, adapter=adapter, classifier=SelectivelyFailingClassifier())

    result = run_tick(deps)

    rows = list(store.iter_classifications())
    assert result.classified == 2
    assert {row.kind for row in rows} == {Kind.NOISE, Kind.UNCLEAR}
    failed = next(row for row in rows if row.kind is Kind.UNCLEAR)
    assert failed.classifier_version == "selective:v1"
    assert failed.served_by == "unclear"
    assert failed.reasoning == "classifier failed: ValueError"
    assert store.pending_effects() == []
    assert "classifier failed: ValueError" in settings.escalation_path.read_text(encoding="utf-8")


def test_fact_skips_classifier(store: Store, settings) -> None:
    adapter = FakeAdapter(
        "github",
        polled=[
            make_obs(
                external_id="w:1",
                case_key="o/r:main:ci",
                payload='{"event":"workflow_run","conclusion":"failure"}',
                has_prose=False,
            )
        ],
    )
    classifier = FixedClassifier(kind=Kind.QUESTION)
    deps = make_deps(store, settings, adapter=adapter, classifier=classifier)
    run_tick(deps)
    assert classifier.calls == []
    rows = list(store.iter_classifications())
    assert rows[0].kind is Kind.FACT
    assert rows[0].classifier_version.startswith("gate:")


def test_rerun_is_idempotent(store: Store, settings) -> None:
    adapter = FakeAdapter(
        "github",
        polled=[make_obs(external_id="c:2", case_key="pr:2", has_prose=True)],
    )
    deps = make_deps(
        store,
        settings,
        adapter=adapter,
        classifier=FixedClassifier(kind=Kind.UNCLEAR, subject="FAC-ffffff"),
    )
    run_tick(deps)
    adapter.polled = []
    second = run_tick(deps)
    assert second.classified == 0
    assert len(list(store.iter_classifications())) == 1


def test_iteration_cap_trips_on_nth_observe_classify_round(store: Store, settings) -> None:
    settings = settings.model_copy(update={"iteration_cap": 3})
    adapter = FakeAdapter("github")
    deps = make_deps(
        store,
        settings,
        adapter=adapter,
        classifier=FixedClassifier(kind=Kind.NOISE, subject="FAC-ffffff"),
    )

    for round_number in range(1, 3):
        adapter.polled = [
            make_obs(
                external_id=f"iteration:{round_number}",
                case_key="pr:iteration",
                subject="FAC-ffffff",
            )
        ]
        run_tick(deps)
        assert not settings.escalation_path.exists()

    adapter.polled = [
        make_obs(
            external_id="iteration:3",
            case_key="pr:iteration",
            subject="FAC-ffffff",
        )
    ]
    run_tick(deps)

    assert "iteration_cap" in settings.escalation_path.read_text(encoding="utf-8")


def test_ticket_lookup_failure_does_not_redispatch_runner(store: Store, settings) -> None:
    class UnavailableRohrpost(FakeRohrpost):
        def show(self, ticket_id: str):
            raise TransientEffectError("rp unavailable")

    adapter = FakeAdapter(
        "github",
        polled=[
            make_obs(
                external_id="answer:lookup-failure",
                case_key="pr:lookup-failure",
                subject="FAC-ffffff",
            )
        ],
    )
    dispatcher = RecordingDispatcher()
    deps = make_deps(
        store,
        settings,
        adapter=adapter,
        classifier=FixedClassifier(kind=Kind.ANSWER),
        rohrpost=UnavailableRohrpost(),
        dispatcher=dispatcher,
    )

    run_tick(deps)

    assert dispatcher.runners == []


def test_pending_stragglers_drain_on_next_tick(store: Store, settings) -> None:
    adapter = FakeAdapter(
        "github",
        polled=[make_obs(external_id="c:3", case_key="pr:3", has_prose=True)],
    )
    deps = make_deps(
        store,
        settings,
        adapter=adapter,
        classifier=FixedClassifier(kind=Kind.UNCLEAR),
    )
    # Classify without executing by writing triage directly after a first ingest.
    run_tick(deps)
    # Simulate a crashed predecessor: re-open a done effect as pending.
    conn = store.connect()
    conn.execute("update effects set status = 'pending', external_ref = null")
    conn.close()
    adapter.polled = []
    result = run_tick(deps)
    assert result.executed >= 1
    assert store.pending_effects() == []


def test_watermark_captured_before_new_observations(store: Store, settings) -> None:
    adapter = FakeAdapter(
        "github",
        polled=[make_obs(external_id="c:4", case_key="pr:4", has_prose=True)],
    )
    classifier = FixedClassifier(kind=Kind.UNCLEAR)
    deps = make_deps(store, settings, adapter=adapter, classifier=classifier)
    run_tick(deps)
    assembled = classifier.calls[0]
    store.ingest(
        [make_obs(external_id="c:5", case_key="pr:4", has_prose=True)],
        source="github",
        new_cursor=None,
    )
    assert "c:5" not in assembled
    dirty = store.select_dirty(limit=10)
    assert len(dirty) == 1


def test_tick_lock_prevents_overlap(settings, tmp_path: Path) -> None:
    with (
        TickLock(settings.lock_path()),
        pytest.raises(TickLockedError),
        TickLock(settings.lock_path()),
    ):
        pass


def test_webhook_and_poll_share_ingest(store: Store, settings) -> None:
    obs = make_obs(external_id="c:6", case_key="pr:6", has_prose=True)
    adapter = FakeAdapter("github", received=[obs], polled=[obs])
    store.enqueue_delivery("github", b'{"event":"issue_comment"}')
    deps = make_deps(
        store,
        settings,
        adapter=adapter,
        classifier=FixedClassifier(kind=Kind.UNCLEAR),
    )
    run_tick(deps)
    case_id = next(iter(store.iter_classifications())).case_id
    rows = store.observations_upto(case_id, 99)
    assert len(rows) == 1
    assert len(adapter.receive_calls) == 1
    assert len(adapter.poll_calls) == 1


def test_webhook_delivery_retries_after_normalization_failure(store: Store) -> None:
    obs = make_obs(external_id="c:retry", case_key="pr:retry", has_prose=True)

    class FailsOnceAdapter(FakeAdapter):
        def receive(self, delivery: bytes):
            self.receive_calls.append(delivery)
            if len(self.receive_calls) == 1:
                raise ValueError("temporary normalization failure")
            return [obs]

    adapter = FailsOnceAdapter("github")
    store.enqueue_delivery("github", b'{"event":"issue_comment"}')

    assert ingest_adapter(store, adapter) == 0
    assert ingest_adapter(store, adapter) == 1
    assert ingest_adapter(store, adapter) == 0
    assert len(adapter.receive_calls) == 2
    assert len(store.select_dirty(limit=10)) == 1
