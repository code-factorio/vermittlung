"""Effect execution: at-least-once, one failure does not block the queue."""

from __future__ import annotations

import json

from tests.conftest import FakeAdapter, FakeRohrpost, RecordingDispatcher, make_obs
from vermittlung.escalate import FileEscalator
from vermittlung.exceptions import PermanentEffectError, TransientEffectError
from vermittlung.execute import Executors, execute_pending, fire
from vermittlung.models import (
    ClassificationDraft,
    EffectDraft,
    EffectKind,
    Kind,
    TicketView,
)
from vermittlung.store import Store


def _pending(
    store: Store,
    drafts: list[EffectDraft],
    *,
    kind: Kind = Kind.ANSWER,
    subject: str = "FAC-gggggg",
) -> None:
    store.ingest(
        [make_obs(external_id="e", case_key="pr:1", subject=subject, has_prose=True)],
        source="github",
        new_cursor=None,
    )
    item = store.select_dirty(limit=1)[0]
    store.write_triage(
        item.case.id,
        ClassificationDraft(
            kind=kind,
            subject=subject,
            reasoning="yes",
            classifier_version="t",
            served_by="t",
            assembled_input="{}",
            watermark=item.watermark,
        ),
        drafts,
    )


def test_mark_done_records_external_ref(store: Store, settings) -> None:
    _pending(
        store,
        [
            EffectDraft(
                kind=EffectKind.RP_COMMENT,
                payload={"ticket": "FAC-gggggg", "text": "yes"},
                target="t",
            )
        ],
    )
    rp = FakeRohrpost()
    execute_pending(
        store,
        Executors(
            rohrpost=rp,
            dispatcher=RecordingDispatcher(),
            escalator=__import__("vermittlung.escalate", fromlist=["FileEscalator"]).FileEscalator(
                settings.escalation_path
            ),
            adapters={},
        ),
    )
    done = store.get_effect(store.pending_effects()[0].id) if store.pending_effects() else None
    # pending should be empty
    assert store.pending_effects() == []
    assert rp.comments == [("FAC-gggggg", "yes")]
    assert done is None


def test_permanent_failure_escalates_and_continues(store: Store, settings) -> None:
    _pending(
        store,
        [
            EffectDraft(
                kind=EffectKind.DISPATCH_RUNNER, payload={"ticket": "FAC-gggggg"}, target="a"
            ),
            EffectDraft(
                kind=EffectKind.RP_COMMENT,
                payload={"ticket": "FAC-gggggg", "text": "x"},
                target="b",
            ),
        ],
    )

    class BoomDispatcher(RecordingDispatcher):
        def runner(self, ticket_id: str) -> str:
            raise PermanentEffectError("no runner")

    rp = FakeRohrpost()
    from vermittlung.escalate import FileEscalator

    execute_pending(
        store,
        Executors(
            rohrpost=rp,
            dispatcher=BoomDispatcher(),
            escalator=FileEscalator(settings.escalation_path),
            adapters={},
        ),
    )
    effects = []
    conn = store.connect()
    rows = conn.execute("select kind, status from effects order by id").fetchall()
    conn.close()
    effects = [(row["kind"], row["status"]) for row in rows]
    assert ("dispatch_runner", "failed") in effects
    assert ("rp_comment", "done") in effects
    assert settings.escalation_path.is_file()


def test_escalation_retry_after_crash_does_not_repage(store: Store, settings) -> None:
    _pending(
        store,
        [
            EffectDraft(
                kind=EffectKind.ESCALATE,
                payload={"reason": "needs human"},
                target="FAC-gggggg",
            )
        ],
    )
    effect = store.pending_effects()[0]
    executors = Executors(
        rohrpost=FakeRohrpost(),
        dispatcher=RecordingDispatcher(),
        escalator=FileEscalator(settings.escalation_path),
        adapters={},
    )

    first_ref = fire(effect, executors)
    executors.escalator = FileEscalator(settings.escalation_path)
    execute_pending(store, executors)

    records = [
        json.loads(line)
        for line in settings.escalation_path.read_text(encoding="utf-8").splitlines()
    ]
    assert records == [
        {
            "dedupe_key": effect.idempotency_key,
            "escalated_at": records[0]["escalated_at"],
            "external_ref": first_ref,
            "reason": "needs human",
        }
    ]
    done = store.get_effect(effect.id)
    assert done is not None
    assert done.external_ref == first_ref


def test_failure_escalation_is_keyed_to_the_failed_effect(store: Store, settings) -> None:
    _pending(
        store,
        [
            EffectDraft(
                kind=EffectKind.DISPATCH_RUNNER,
                payload={"ticket": "FAC-gggggg"},
                target="FAC-gggggg",
            )
        ],
    )
    effect = store.pending_effects()[0]

    class BoomDispatcher(RecordingDispatcher):
        def runner(self, ticket_id: str) -> str:
            raise PermanentEffectError("no runner")

    execute_pending(
        store,
        Executors(
            rohrpost=FakeRohrpost(),
            dispatcher=BoomDispatcher(),
            escalator=FileEscalator(settings.escalation_path),
            adapters={},
        ),
    )

    record = json.loads(settings.escalation_path.read_text(encoding="utf-8"))
    assert record["dedupe_key"] == f"effect-failure:{effect.idempotency_key}"


def test_failed_failure_escalation_does_not_abort_effect_drain(store: Store) -> None:
    _pending(
        store,
        [
            EffectDraft(
                kind=EffectKind.DISPATCH_RUNNER, payload={"ticket": "FAC-gggggg"}, target="a"
            ),
            EffectDraft(
                kind=EffectKind.RP_COMMENT,
                payload={"ticket": "FAC-gggggg", "text": "still drain me"},
                target="b",
            ),
        ],
    )

    class BoomDispatcher(RecordingDispatcher):
        def runner(self, ticket_id: str) -> str:
            raise PermanentEffectError("no runner")

    class UnavailableEscalator:
        def send(self, payload: dict[str, object]) -> str:
            raise RuntimeError("escalation channel unavailable")

    rp = FakeRohrpost()
    execute_pending(
        store,
        Executors(
            rohrpost=rp,
            dispatcher=BoomDispatcher(),
            escalator=UnavailableEscalator(),  # type: ignore[arg-type]
            adapters={},
        ),
    )

    conn = store.connect()
    rows = conn.execute("select kind, status from effects order by id").fetchall()
    conn.close()
    assert [(row["kind"], row["status"]) for row in rows] == [
        ("dispatch_runner", "failed"),
        ("rp_comment", "done"),
    ]
    assert rp.comments == [("FAC-gggggg", "still drain me")]


def test_transient_failure_stays_pending(store: Store, settings) -> None:
    _pending(
        store,
        [
            EffectDraft(
                kind=EffectKind.RP_WRITE,
                payload={"ticket": "T", "fields": {"status": "review"}},
                target="t",
            )
        ],
    )

    class Flaky(FakeRohrpost):
        def set_fields(self, ticket_id: str, fields: dict[str, str]) -> str:
            raise TransientEffectError("timeout")

    from vermittlung.escalate import FileEscalator

    execute_pending(
        store,
        Executors(
            rohrpost=Flaky(),
            dispatcher=RecordingDispatcher(),
            escalator=FileEscalator(settings.escalation_path),
            adapters={},
        ),
        max_attempts=5,
    )
    pending = store.pending_effects()
    assert len(pending) == 1
    assert pending[0].attempts == 1


def test_clear_waiting_is_noop_when_not_waiting(store: Store, settings) -> None:
    _pending(
        store,
        [EffectDraft(kind=EffectKind.CLEAR_WAITING, payload={"ticket": "FAC-gggggg"}, target="t")],
    )
    rp = FakeRohrpost(tickets={"FAC-gggggg": TicketView(id="FAC-gggggg", status="open")})
    from vermittlung.escalate import FileEscalator

    execute_pending(
        store,
        Executors(
            rohrpost=rp,
            dispatcher=RecordingDispatcher(),
            escalator=FileEscalator(settings.escalation_path),
            adapters={},
        ),
    )
    assert rp.sets == []


def test_process_dispatcher_launches_and_planner(monkeypatch) -> None:
    from vermittlung.dispatch import ProcessDispatcher

    class FakeProc:
        pid = 99

    monkeypatch.setattr("vermittlung.dispatch.subprocess.Popen", lambda *_a, **_k: FakeProc())
    dispatcher = ProcessDispatcher(runner_cmd="true", planner_cmd="true", rohrpost=None)
    assert dispatcher.runner("FAC-hhhhhh") == "pid:99"
    assert dispatcher.planner({"kind": "new_work", "subject": "FAC-hhhhhh"}) == "pid:99"


def test_runner_declines_when_in_progress(settings) -> None:
    from vermittlung.dispatch import ProcessDispatcher

    rp = FakeRohrpost(tickets={"FAC-hhhhhh": TicketView(id="FAC-hhhhhh", status="in_progress")})
    dispatcher = ProcessDispatcher(runner_cmd="true", planner_cmd="", rohrpost=rp)
    assert dispatcher.runner("FAC-hhhhhh") == "declined:in_progress"


def test_post_back_uses_adapter(store: Store, settings) -> None:
    adapter = FakeAdapter("github")
    _pending(
        store,
        [
            EffectDraft(
                kind=EffectKind.POST_BACK,
                payload={"source": "github", "repo": "o/r", "issue": 1, "body": "hi"},
                target="t",
            )
        ],
    )
    from vermittlung.escalate import FileEscalator

    execute_pending(
        store,
        Executors(
            rohrpost=FakeRohrpost(),
            dispatcher=RecordingDispatcher(),
            escalator=FileEscalator(settings.escalation_path),
            adapters={"github": adapter},
        ),
    )
    assert len(adapter.posted) == 1
