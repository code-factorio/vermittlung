"""The gate. A case holding no prose is assigned ``fact``; nothing else."""

from __future__ import annotations

from vermittlung.models import Case, ClassificationDraft, ClassifierInput, Kind, Observation

GATE_VERSION = "gate:v1"


def holds_prose(observations: list[Observation]) -> bool:
    """Predicate over the case, not an observation."""
    return any(obs.has_prose for obs in observations)


def assign_fact(case: Case, assembled: ClassifierInput) -> ClassificationDraft:
    """The gate's only permitted kind. A rule that cannot say fact must defer."""
    return ClassificationDraft(
        kind=Kind.FACT,
        subject=case.subject,
        reasoning="gate: case holds no prose",
        classifier_version=GATE_VERSION,
        served_by="gate",
        assembled_input=assembled.assembled,
        watermark=assembled.watermark,
    )
