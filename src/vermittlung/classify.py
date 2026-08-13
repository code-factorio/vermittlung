"""The classify seam. Records interpretation only; never intended action."""

from __future__ import annotations

from typing import Literal, Protocol

import httpx
from pydantic import BaseModel, Field

from vermittlung.models import ClassificationDraft, ClassifierInput, Kind

PROMPT_VERSION = "prompt:v1"
SCHEMA_VERSION = "schema:v1"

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

    kind: Literal[
        "noise",
        "fact",
        "answer",
        "question",
        "change_request",
        "new_work",
        "unclear",
    ]
    subject: str | None = None
    reasoning: str = Field(default="")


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
        client = self._client or httpx.Client(timeout=60.0)
        owns = self._client is None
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
                    "response_format": {"type": "json_object"},
                },
            )
            response.raise_for_status()
            body = response.json()
        finally:
            if owns:
                client.close()
        choice = body["choices"][0]
        content = choice["message"]["content"]
        parsed = ClassificationOutput.model_validate_json(content)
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
