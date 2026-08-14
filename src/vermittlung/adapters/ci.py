"""Generic CI adapter. Case key is ``(repo, branch or PR, workflow name)``."""

from __future__ import annotations

from typing import Any

from vermittlung.adapters.normalize import (
    FACT_CONCLUSIONS,
    extract_subject,
    incoming,
    parse_delivery,
)
from vermittlung.clock import now_ts
from vermittlung.exceptions import PermanentEffectError
from vermittlung.models import Effect, IncomingObservation

SOURCE = "ci"


class CIAdapter:
    """Webhook-first CI source. Poll is a no-op: CI pushes, it is not swept."""

    name = SOURCE

    def poll(self, cursor: str | None) -> tuple[list[IncomingObservation], str]:
        return [], cursor or ""

    def receive(self, delivery: bytes) -> list[IncomingObservation]:
        event, payload = parse_delivery(delivery)
        if event not in {"workflow_run", "ci", "check_suite", "check_run"}:
            event = "workflow_run"
        item = normalize_ci(event, payload)
        return [item] if item is not None else []

    def post(self, effect: Effect) -> str:
        raise PermanentEffectError("ci adapter cannot post back")


def normalize_ci(event: str, payload: dict[str, Any]) -> IncomingObservation | None:
    inner: dict[str, Any] = payload
    workflow_run = payload.get("workflow_run")
    if isinstance(workflow_run, dict):
        inner = workflow_run
    repository = payload.get("repository")
    repository_name = repository.get("full_name") if isinstance(repository, dict) else None
    repo = str(inner.get("repo") or repository_name or "")
    workflow = str(inner.get("workflow") or inner.get("name") or "ci")
    run_id = inner.get("run_id") or inner.get("id")
    if run_id is None:
        return None
    pr = inner.get("pr") or inner.get("pull_request")
    branch = str(inner.get("branch") or inner.get("head_branch") or "")
    identity = f"pr:{pr}" if pr not in (None, "") else branch
    conclusion = inner.get("conclusion")
    failed = inner.get("failed_jobs") or inner.get("failed_steps") or []
    if isinstance(failed, list) and len(failed) > 12:
        failed = failed[:12]
    distilled = {
        "event": "workflow_run",
        "repo": repo,
        "workflow": workflow,
        "branch": branch,
        "pr": pr,
        "run_id": run_id,
        "conclusion": conclusion,
        "html_url": inner.get("html_url") or inner.get("url"),
        "failed_jobs": failed,
    }
    return incoming(
        source=SOURCE,
        external_id=f"ci:{repo}:{run_id}",
        case_key=f"{repo}:{identity}:{workflow}",
        payload=distilled,
        has_prose=conclusion not in FACT_CONCLUSIONS,
        observed_at=str(inner.get("updated_at") or inner.get("observed_at") or now_ts()),
        subject=extract_subject(branch, str(inner.get("subject") or "")),
    )
