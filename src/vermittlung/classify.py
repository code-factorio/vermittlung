"""The classify seam. Records interpretation only; never intended action."""

from __future__ import annotations

import logging
from contextlib import nullcontext
from typing import Literal, Protocol

import httpx
from pydantic import BaseModel, ConfigDict

from vermittlung.models import ClassificationDraft, ClassifierInput, Kind

PROMPT_VERSION = "prompt:v1"
SCHEMA_VERSION = "schema:v1"
MAX_CLASSIFICATION_ATTEMPTS = 2

log = logging.getLogger(__name__)

SYSTEM_PROMPT = """You classify a case: a group of observations that must be judged together.

Kinds (pick exactly one):
- noise: no bearing on work in flight
- fact: the world moved; no interpretation required
- answer: a question was resolved
- question: a human is asking something that blocks or needs a reply
- change_request: existing work should change
- new_work: a request for work that does not yet exist as a ticket
- unclear: you cannot judge; this is a valid first-class outcome

Subject: the ticket id this case is about, if determinable. Use the project's
ticket form (PREFIX-xxxxxx). Null if unknown.

Do not decide what to do. Do not draft a reply. Do not name a workflow.
Record what the case is. Prefer unclear over a guess.
"""


class ClassificationOutput(BaseModel):
    """Structured classifier output. Seven-value enum, no routing fields."""

    model_config = ConfigDict(extra="forbid")

    kind: Literal[
        "noise",
        "fact",
        "answer",
        "question",
        "change_request",
        "new_work",
        "unclear",
    ]
    subject: str | None
    reasoning: str


class Classifier(Protocol):
    version: str

    def classify(self, assembled: ClassifierInput) -> ClassificationDraft: ...


class UnclearClassifier:
    """Used when no model is configured. Prose still produces a real escalation."""

    version = f"{PROMPT_VERSION}+{SCHEMA_VERSION}+unclear"

    def classify(self, assembled: ClassifierInput) -> ClassificationDraft:
        return ClassificationDraft(
            kind=Kind.UNCLEAR,
            subject=assembled.subject,
            reasoning="no classifier configured",
            classifier_version=self.version,
            served_by="unclear",
            assembled_input=assembled.assembled,
            watermark=assembled.watermark,
        )


class StructuredOutputClassifier:
    """Pydantic model plus a native structured-output call. No DSL, no codegen."""

    def __init__(
        self,
        *,
        api_key: str,
        model: str,
        base_url: str,
        client: httpx.Client | None = None,
    ) -> None:
        self.model = model
        self.base_url = base_url.rstrip("/")
        self.version = f"{PROMPT_VERSION}+{SCHEMA_VERSION}+{model}"
        self._headers = {"Authorization": f"Bearer {api_key}"}
        self._client = client

    def classify(self, assembled: ClassifierInput) -> ClassificationDraft:
        with (
            nullcontext(self._client) if self._client is not None else httpx.Client(timeout=60.0)
        ) as client:
            for attempt in range(1, MAX_CLASSIFICATION_ATTEMPTS + 1):
                try:
                    response = client.post(
                        f"{self.base_url}/chat/completions",
                        headers=self._headers,
                        json={
                            "model": self.model,
                            "messages": [
                                {"role": "system", "content": SYSTEM_PROMPT},
                                {"role": "user", "content": assembled.assembled},
                            ],
                            "response_format": {
                                "type": "json_schema",
                                "json_schema": {
                                    "name": "classification",
                                    "strict": True,
                                    "schema": ClassificationOutput.model_json_schema(),
                                },
                            },
                        },
                    )
                    response.raise_for_status()
                    body = response.json()
                    choice = body["choices"][0]
                    content = choice["message"]["content"]
                    parsed = ClassificationOutput.model_validate_json(content)
                except Exception as exc:
                    log.warning(
                        "classifier attempt %s/%s failed for case %s: %s: %s",
                        attempt,
                        MAX_CLASSIFICATION_ATTEMPTS,
                        assembled.case_key,
                        type(exc).__name__,
                        exc,
                    )
                    continue
                served_by = str(body.get("model") or self.model)
                return ClassificationDraft(
                    kind=Kind(parsed.kind),
                    subject=parsed.subject or assembled.subject,
                    reasoning=parsed.reasoning,
                    classifier_version=self.version,
                    served_by=served_by,
                    assembled_input=assembled.assembled,
                    watermark=assembled.watermark,
                )
        return ClassificationDraft(
            kind=Kind.UNCLEAR,
            subject=assembled.subject,
            reasoning=f"classifier failed after {MAX_CLASSIFICATION_ATTEMPTS} attempts",
            classifier_version=self.version,
            served_by="unclear",
            assembled_input=assembled.assembled,
            watermark=assembled.watermark,
        )


def build_classifier(
    *,
    api_key: str | None,
    model: str,
    base_url: str,
    client: httpx.Client | None = None,
) -> Classifier:
    if not api_key:
        return UnclearClassifier()
    return StructuredOutputClassifier(
        api_key=api_key,
        model=model,
        base_url=base_url,
        client=client,
    )
