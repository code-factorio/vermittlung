"""Classifier seam: structured output and the no-key fallback."""

from __future__ import annotations

import json

import httpx

from vermittlung.classify import (
    UnclearClassifier,
    build_classifier,
)
from vermittlung.models import ClassifierInput, Kind


def _input() -> ClassifierInput:
    return ClassifierInput(
        source="github",
        case_key="pr:1",
        subject="FAC-jjjjjj",
        watermark=1,
        observations=(),
        assembled='{"hello":"world"}',
    )


def test_no_key_returns_unclear() -> None:
    classifier = build_classifier(api_key=None, model="x", base_url="http://x")
    assert isinstance(classifier, UnclearClassifier)
    draft = classifier.classify(_input())
    assert draft.kind is Kind.UNCLEAR
    assert draft.served_by == "unclear"


def test_structured_output_parses_and_records_served_by() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        body = {
            "model": "gpt-4o-mini-2024-07-18",
            "choices": [
                {
                    "message": {
                        "content": json.dumps(
                            {
                                "kind": "question",
                                "subject": "FAC-jjjjjj",
                                "reasoning": "they asked",
                            }
                        )
                    }
                }
            ],
        }
        return httpx.Response(200, json=body)

    classifier = build_classifier(
        api_key="k",
        model="gpt-4o-mini",
        base_url="https://api.openai.com/v1",
        client=httpx.Client(transport=httpx.MockTransport(handler)),
    )
    draft = classifier.classify(_input())
    assert draft.kind is Kind.QUESTION
    assert draft.served_by == "gpt-4o-mini-2024-07-18"
    assert "prompt:v1" in draft.classifier_version
    assert draft.assembled_input == _input().assembled
