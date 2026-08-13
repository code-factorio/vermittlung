"""Replay and gate-sampling audit. Replay is not scoring."""

from __future__ import annotations

from dataclasses import dataclass

from vermittlung.assemble import parse_assembled
from vermittlung.classify import Classifier
from vermittlung.models import Kind
from vermittlung.store import Store


@dataclass(frozen=True, slots=True)
class Disagreement:
    classification_id: int
    case_id: int
    stored_kind: Kind
    stored_subject: str | None
    replayed_kind: Kind
    replayed_subject: str | None
    stored_version: str
    replayed_version: str


@dataclass(frozen=True, slots=True)
class ReplayReport:
    compared: int
    disagreements: tuple[Disagreement, ...]

    @property
    def rate(self) -> float:
        if self.compared == 0:
            return 0.0
        return len(self.disagreements) / self.compared


def replay(store: Store, classifier: Classifier) -> ReplayReport:
    """Feed each stored assembled_input to a classifier; record kind/subject diffs."""
    found: list[Disagreement] = []
    compared = 0
    for row in store.iter_classifications():
        assembled = parse_assembled(row.assembled_input)
        draft = classifier.classify(assembled)
        compared += 1
        if draft.kind != row.kind or draft.subject != row.subject:
            found.append(
                Disagreement(
                    classification_id=row.id,
                    case_id=row.case_id,
                    stored_kind=row.kind,
                    stored_subject=row.subject,
                    replayed_kind=draft.kind,
                    replayed_subject=draft.subject,
                    stored_version=row.classifier_version,
                    replayed_version=draft.classifier_version,
                )
            )
    return ReplayReport(compared=compared, disagreements=tuple(found))


def audit_gate(store: Store, classifier: Classifier) -> ReplayReport:
    """Replay gated (fact-by-rule) rows through the model. Disagreement is the signal."""
    found: list[Disagreement] = []
    compared = 0
    for row in store.gated_classifications():
        assembled = parse_assembled(row.assembled_input)
        draft = classifier.classify(assembled)
        compared += 1
        if draft.kind != row.kind or draft.subject != row.subject:
            found.append(
                Disagreement(
                    classification_id=row.id,
                    case_id=row.case_id,
                    stored_kind=row.kind,
                    stored_subject=row.subject,
                    replayed_kind=draft.kind,
                    replayed_subject=draft.subject,
                    stored_version=row.classifier_version,
                    replayed_version=draft.classifier_version,
                )
            )
    return ReplayReport(compared=compared, disagreements=tuple(found))


def report_lines(report: ReplayReport) -> list[str]:
    lines = [
        f"compared: {report.compared}",
        f"disagreements: {len(report.disagreements)}",
        f"rate: {report.rate:.4f}",
    ]
    for item in report.disagreements:
        lines.append(
            f"  #{item.classification_id} case {item.case_id}: "
            f"{item.stored_kind.value}/{item.stored_subject} -> "
            f"{item.replayed_kind.value}/{item.replayed_subject}"
        )
    return lines
