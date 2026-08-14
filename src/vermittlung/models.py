"""Domain types. Interpretation lives on Classification; action lives on Effect."""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from typing import Any


class Kind(StrEnum):
    """What a case is. Never what to do about it."""

    NOISE = "noise"
    FACT = "fact"
    ANSWER = "answer"
    QUESTION = "question"
    CHANGE_REQUEST = "change_request"
    NEW_WORK = "new_work"
    UNCLEAR = "unclear"


class EffectKind(StrEnum):
    """Something the bus does to the world."""

    ESCALATE = "escalate"
    RP_WRITE = "rp_write"
    RP_COMMENT = "rp_comment"
    CLEAR_WAITING = "clear_waiting"
    DISPATCH_RUNNER = "dispatch_runner"
    DISPATCH_PLANNER = "dispatch_planner"
    POST_BACK = "post_back"


class EffectStatus(StrEnum):
    PENDING = "pending"
    DONE = "done"
    FAILED = "failed"


class LabelOrigin(StrEnum):
    HUMAN = "human"
    ESCALATION_OUTCOME = "escalation_outcome"
    CORRECTION = "correction"
    AUDIT = "audit"


class TicketLookupStatus(StrEnum):
    ABSENT = "absent"
    FOUND = "found"
    FAILED = "failed"


KINDS: tuple[Kind, ...] = tuple(Kind)
LABEL_ORIGINS: tuple[LabelOrigin, ...] = tuple(LabelOrigin)
VOCABULARY_V1 = "v1"


@dataclass(frozen=True, slots=True)
class IncomingObservation:
    """An observation as an adapter emits it, before the store assigns ids."""

    source: str
    external_id: str
    case_key: str
    payload: str
    has_prose: bool
    observed_at: str
    subject: str | None = None
    echo: bool = False


@dataclass(frozen=True, slots=True)
class QueuedDelivery:
    """A persisted webhook body awaiting successful normalization and ingest."""

    id: int
    payload: bytes


@dataclass(frozen=True, slots=True)
class Observation:
    id: int
    case_id: int
    source: str
    external_id: str
    payload: str
    has_prose: bool
    observed_at: str
    ingested_at: str
    echo: bool = False


@dataclass(frozen=True, slots=True)
class Case:
    id: int
    source: str
    case_key: str
    subject: str | None


@dataclass(frozen=True, slots=True)
class DirtyCase:
    """A case whose latest observation sits above the latest watermark."""

    case: Case
    watermark: int


@dataclass(frozen=True, slots=True)
class ClassifierInput:
    """Exact bytes the classifier (or gate) sees. Stored immutably on the row."""

    source: str
    case_key: str
    subject: str | None
    watermark: int
    observations: tuple[dict[str, Any], ...]
    assembled: str


@dataclass(frozen=True, slots=True)
class ClassificationDraft:
    """A classification before it is written. No routing fields."""

    kind: Kind
    subject: str | None
    reasoning: str
    classifier_version: str
    served_by: str
    assembled_input: str
    watermark: int


@dataclass(frozen=True, slots=True)
class Classification:
    id: int
    case_id: int
    kind: Kind
    subject: str | None
    reasoning: str
    classifier_version: str
    served_by: str | None
    assembled_input: str
    watermark: int
    created_at: str


@dataclass(frozen=True, slots=True)
class EffectDraft:
    kind: EffectKind
    payload: dict[str, Any]
    target: str


@dataclass(frozen=True, slots=True)
class Effect:
    id: int
    classification_id: int
    kind: EffectKind
    payload: str
    idempotency_key: str
    external_ref: str | None
    status: EffectStatus
    attempts: int
    created_at: str


@dataclass(frozen=True, slots=True)
class TicketView:
    """What the router needs from Rohrpost. Not a Rohrpost type."""

    id: str
    status: str


@dataclass(frozen=True, slots=True)
class TicketLookupResult:
    """Distinguish missing ticket context from a failed Rohrpost lookup."""

    status: TicketLookupStatus
    ticket: TicketView | None = None
