"""Shared fixtures: isolated store, fake adapters, fixed classifier."""

from __future__ import annotations

from pathlib import Path

import pytest

from vermittlung.classify import Classifier
from vermittlung.config import Settings
from vermittlung.dispatch import Dispatcher
from vermittlung.escalate import FileEscalator
from vermittlung.execute import Executors
from vermittlung.models import (
    ClassificationDraft,
    ClassifierInput,
    Effect,
    IncomingObservation,
    Kind,
    TicketView,
)
from vermittlung.rohrpost import RohrpostClient
from vermittlung.store import Store
from vermittlung.tick import TickDeps, TicketLookup


class FixedClock:
    def __init__(self, start: str = "2026-08-14T00:00:00.000Z") -> None:
        self.current = start
        self._n = 0

    def __call__(self) -> str:
        self._n += 1
        return f"2026-08-14T00:00:{self._n:02d}.000Z"


class FixedClassifier:
    def __init__(
        self,
        kind: Kind = Kind.UNCLEAR,
        subject: str | None = None,
        reasoning: str = "fixed",
        version: str = "test:v1",
    ) -> None:
        self.kind = kind
        self.subject = subject
        self.reasoning = reasoning
        self.version = version
        self.calls: list[str] = []

    def classify(self, assembled: ClassifierInput) -> ClassificationDraft:
        self.calls.append(assembled.assembled)
        return ClassificationDraft(
            kind=self.kind,
            subject=self.subject or assembled.subject,
            reasoning=self.reasoning,
            classifier_version=self.version,
            served_by="fixed",
            assembled_input=assembled.assembled,
            watermark=assembled.watermark,
        )


class FakeAdapter:
    def __init__(
        self,
        name: str,
        *,
        polled: list[IncomingObservation] | None = None,
        received: list[IncomingObservation] | None = None,
        cursor: str = '{"since":"2026-08-14T00:00:00Z"}',
    ) -> None:
        self.name = name
        self.polled = polled or []
        self.received_map = received
        self.cursor = cursor
        self.posted: list[Effect] = []
        self.poll_calls: list[str | None] = []
        self.receive_calls: list[bytes] = []

    def poll(self, cursor: str | None) -> tuple[list[IncomingObservation], str]:
        self.poll_calls.append(cursor)
        return list(self.polled), self.cursor

    def receive(self, delivery: bytes) -> list[IncomingObservation]:
        self.receive_calls.append(delivery)
        if self.received_map is not None:
            return list(self.received_map)
        return []

    def post(self, effect: Effect) -> str:
        self.posted.append(effect)
        return f"ext:{effect.idempotency_key[:8]}"


class RecordingDispatcher:
    def __init__(self) -> None:
        self.runners: list[str] = []
        self.planners: list[dict[str, object]] = []

    def runner(self, ticket_id: str) -> str:
        self.runners.append(ticket_id)
        return f"pid:runner:{ticket_id}"

    def planner(self, payload: dict[str, object]) -> str:
        self.planners.append(payload)
        return "pid:planner"


class FakeRohrpost(RohrpostClient):
    def __init__(self, tickets: dict[str, TicketView] | None = None) -> None:
        super().__init__(binary="rp-fake")
        self.tickets = tickets or {}
        self.sets: list[tuple[str, dict[str, str]]] = []
        self.comments: list[tuple[str, str]] = []
        self.links: list[tuple[str, str, str]] = []

    def show(self, ticket_id: str) -> TicketView:
        if ticket_id in self.tickets:
            return self.tickets[ticket_id]
        return TicketView(id=ticket_id, status="open")

    def set_fields(self, ticket_id: str, fields: dict[str, str]) -> str:
        self.sets.append((ticket_id, fields))
        return ticket_id

    def comment(self, ticket_id: str, text: str) -> str:
        self.comments.append((ticket_id, text))
        return ticket_id

    def link(self, ticket_id: str, remote: str, ref: str) -> str:
        self.links.append((ticket_id, remote, ref))
        return ticket_id


@pytest.fixture
def clock() -> FixedClock:
    return FixedClock()


@pytest.fixture
def store(tmp_path: Path, clock: FixedClock) -> Store:
    return Store(tmp_path / "bus.db", clock=clock)


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    return Settings(
        database=tmp_path / "bus.db",
        escalation_path=tmp_path / "escalations.jsonl",
        batch_cap=50,
        iteration_cap=8,
        gate_sample_rate=0.0,
        classifier_concurrency=1,
        runner_cmd="",
        planner_cmd="",
    )


def make_obs(
    *,
    source: str = "github",
    external_id: str,
    case_key: str,
    payload: str = '{"event":"issue_comment","body":"hello"}',
    has_prose: bool = True,
    observed_at: str = "2026-08-14T00:00:00.000Z",
    subject: str | None = None,
    echo: bool = False,
) -> IncomingObservation:
    return IncomingObservation(
        source=source,
        external_id=external_id,
        case_key=case_key,
        payload=payload,
        has_prose=has_prose,
        observed_at=observed_at,
        subject=subject,
        echo=echo,
    )


def make_deps(
    store: Store,
    settings: Settings,
    *,
    adapter: FakeAdapter | None = None,
    classifier: Classifier | None = None,
    rohrpost: FakeRohrpost | None = None,
    dispatcher: Dispatcher | None = None,
) -> TickDeps:
    adapter = adapter or FakeAdapter("github")
    rohrpost = rohrpost or FakeRohrpost()
    dispatcher = dispatcher or RecordingDispatcher()
    return TickDeps(
        store=store,
        adapters={adapter.name: adapter},
        classifier=classifier or FixedClassifier(),
        executors=Executors(
            rohrpost=rohrpost,
            dispatcher=dispatcher,
            escalator=FileEscalator(settings.escalation_path),
            adapters={adapter.name: adapter},
        ),
        settings=settings,
        fact_rules=(),
        ticket_lookup=TicketLookup(rohrpost),
    )
