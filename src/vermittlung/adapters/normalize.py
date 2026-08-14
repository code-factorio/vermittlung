"""Shared helpers for turning source payloads into identical observation rows."""

from __future__ import annotations

import json
import re
from typing import Any

from vermittlung.models import IncomingObservation

TICKET_RE = re.compile(r"\b([A-Z]{2,5}-[a-z0-9]{6})\b")

# Conclusions that are typed facts. ``neutral`` / ``other`` defer (spec §7).
FACT_CONCLUSIONS = frozenset(
    {
        "success",
        "failure",
        "cancelled",
        "canceled",
        "skipped",
        "timed_out",
        "action_required",
        "startup_failure",
        "stale",
    }
)


def dump_payload(payload: dict[str, Any]) -> str:
    return json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def extract_subject(*texts: str | None) -> str | None:
    for text in texts:
        if not text:
            continue
        match = TICKET_RE.search(text)
        if match:
            return match.group(1)
    return None


def parse_delivery(delivery: bytes) -> tuple[str, dict[str, Any]]:
    """Accept either a wrapped ``{event, payload}`` or a bare GitHub payload."""
    body = json.loads(delivery.decode("utf-8"))
    if not isinstance(body, dict):
        raise ValueError("delivery must be a JSON object")
    event = body.get("event")
    if isinstance(event, str) and "payload" in body and isinstance(body["payload"], dict):
        return event, body["payload"]
    inferred = _infer_event(body)
    return inferred, body


def _infer_event(body: dict[str, Any]) -> str:
    if "workflow_run" in body:
        return "workflow_run"
    if "check_suite" in body:
        return "check_suite"
    if "check_run" in body:
        return "check_run"
    if "deployment_status" in body or "deployment" in body:
        return "deployment_status"
    if "review" in body and "pull_request" in body:
        return "pull_request_review"
    if "comment" in body and "pull_request" in body:
        return "pull_request_review_comment"
    if "comment" in body and "issue" in body:
        return "issue_comment"
    if "pull_request" in body:
        return "pull_request"
    if "issue" in body:
        return "issues"
    if "ref" in body and "commits" in body:
        return "push"
    if "ref" in body and "ref_type" in body:
        return "create"
    if body.get("event"):
        return str(body["event"])
    if body.get("run_id") is not None or body.get("workflow"):
        return "workflow_run"
    raise ValueError("cannot infer event type from delivery")


def incoming(
    *,
    source: str,
    external_id: str,
    case_key: str,
    payload: dict[str, Any],
    has_prose: bool,
    observed_at: str,
    subject: str | None,
) -> IncomingObservation:
    return IncomingObservation(
        source=source,
        external_id=external_id,
        case_key=case_key,
        payload=dump_payload(payload),
        has_prose=has_prose,
        observed_at=observed_at,
        subject=subject,
    )
