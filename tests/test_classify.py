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


def test_structured_output_requests_strict_schema_and_retries_invalid_response() -> None:
    requests: list[dict[str, object]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(json.loads(request.content))
        if len(requests) == 1:
            content = '{"kind":"not-a-kind"}'
            model = "broken-deployment"
        else:
            content = json.dumps(
                {"kind": "question", "subject": None, "reasoning": "needs an answer"}
            )
            model = "served-deployment"
        return httpx.Response(
            200,
            json={"model": model, "choices": [{"message": {"content": content}}]},
        )

    classifier = build_classifier(
        api_key="k",
        model="requested-model",
        base_url="https://api.openai.com/v1",
        client=httpx.Client(transport=httpx.MockTransport(handler)),
    )

    draft = classifier.classify(_input())

    assert len(requests) == 2
    response_format = requests[0]["response_format"]
    assert response_format["type"] == "json_schema"  # type: ignore[index]
    json_schema = response_format["json_schema"]  # type: ignore[index]
    assert json_schema["strict"] is True  # type: ignore[index]
    assert json_schema["schema"]["additionalProperties"] is False  # type: ignore[index]
    assert draft.kind is Kind.QUESTION
    assert draft.subject == "FAC-jjjjjj"
    assert draft.served_by == "served-deployment"


def test_structured_output_falls_back_to_unclear_after_bounded_failures() -> None:
    calls = 0

    def handler(_request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(
            200,
            json={
                "model": "malformed-deployment",
                "choices": [{"message": {"content": "not json"}}],
            },
        )

    classifier = build_classifier(
        api_key="k",
        model="requested-model",
        base_url="https://api.openai.com/v1",
        client=httpx.Client(transport=httpx.MockTransport(handler)),
    )

    draft = classifier.classify(_input())

    assert calls == 2
    assert draft.kind is Kind.UNCLEAR
    assert draft.subject == "FAC-jjjjjj"
    assert draft.reasoning == "classifier failed after 2 attempts"
    assert draft.classifier_version == classifier.version
    assert draft.served_by == "unclear"
