"""Shared helpers for turning source payloads into identical observation rows."""

from __future__ import annotations

import json
import re
from datetime import UTC, datetime, timedelta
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
    echo: bool = False,
) -> IncomingObservation:
    return IncomingObservation(
        source=source,
        external_id=external_id,
        case_key=case_key,
        payload=dump_payload(payload),
        has_prose=has_prose,
        observed_at=observed_at,
        subject=subject,
        echo=echo,
    )


def cursor_since(cursor: str | None, lookback_seconds: int, now: str) -> str:
    """Parse a JSON ``{"since": ...}`` cursor, or fall back to lookback from now."""
    if cursor:
        try:
            data = json.loads(cursor)
            since = data.get("since") if isinstance(data, dict) else None
            if isinstance(since, str):
                return since
        except json.JSONDecodeError:
            return cursor
        return cursor
    stamp = datetime.now(tz=UTC) - timedelta(seconds=lookback_seconds)
    if now:
        try:
            current = datetime.fromisoformat(now.replace("Z", "+00:00"))
            stamp = current - timedelta(seconds=lookback_seconds)
        except ValueError:
            pass
    return stamp.isoformat(timespec="seconds").replace("+00:00", "Z")


def cursor_advance(since: str, observations: list[IncomingObservation]) -> str:
    latest = since
    for item in observations:
        if item.observed_at > latest:
            latest = item.observed_at
    return json.dumps({"since": latest}, separators=(",", ":"))


def map_remote_status(value: str | None) -> str | None:
    """Map a tracker status onto a Rohrpost status the bus may write, or None."""
    if not value:
        return None
    return {
        "review": "review",
        "in review": "review",
        "in_review": "review",
        "waiting": "waiting",
    }.get(value.casefold())


def adf_to_text(body: Any) -> str:
    """Flatten Jira ADF or a plain string into classifier-facing prose."""
    if isinstance(body, str):
        return body
    if isinstance(body, dict):
        text_value = body.get("text")
        if isinstance(text_value, str):
            return text_value
        chunks: list[str] = []
        content = body.get("content")
        if isinstance(content, list):
            for node in content:
                text = adf_to_text(node)
                if text:
                    chunks.append(text)
        return "\n".join(chunks)
    if isinstance(body, list):
        return "\n".join(part for part in (adf_to_text(item) for item in body) if part)
    return ""
