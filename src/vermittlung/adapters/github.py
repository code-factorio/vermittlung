"""GitHub adapter. Webhook and sweep share one normalizer so the rows match."""

from __future__ import annotations

import json
import logging
from collections.abc import Sequence
from contextlib import nullcontext
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx

from vermittlung.adapters.normalize import (
    FACT_CONCLUSIONS,
    extract_subject,
    incoming,
    parse_delivery,
)
from vermittlung.clock import Clock, now_ts
from vermittlung.echo import comment_marker, mark_incoming, marked_body
from vermittlung.exceptions import AdapterError, PermanentEffectError
from vermittlung.models import Effect, IncomingObservation

log = logging.getLogger(__name__)

SOURCE = "github"


class GitHubAdapter:
    name = SOURCE

    def __init__(
        self,
        *,
        token: str | None,
        repos: Sequence[str],
        api_url: str = "https://api.github.com",
        lookback_seconds: int = 3600,
        echo_actors: Sequence[str] = (),
        client: httpx.Client | None = None,
        clock: Clock = now_ts,
    ) -> None:
        self.token = token
        self.repos = tuple(repos)
        self.api_url = api_url.rstrip("/")
        self.lookback_seconds = lookback_seconds
        self.echo_actors = frozenset(a.casefold() for a in echo_actors if a)
        self.clock = clock
        self._client = client

    def poll(self, cursor: str | None) -> tuple[list[IncomingObservation], str]:
        since = _since(cursor, self.lookback_seconds, self.clock())
        if not self.token or not self.repos:
            return [], cursor or since
        observations: list[IncomingObservation] = []
        try:
            with (
                nullcontext(self._client)
                if self._client is not None
                else httpx.Client(timeout=30.0)
            ) as client:
                for repo in self.repos:
                    observations.extend(self._poll_repo(client, repo, since))
        except httpx.HTTPError as exc:
            raise AdapterError(f"github poll failed: {exc}") from exc
        new_cursor = _advance(since, observations)
        return [mark_incoming(item, self.echo_actors) for item in observations], new_cursor

    def receive(self, delivery: bytes) -> list[IncomingObservation]:
        event, payload = parse_delivery(delivery)
        item = normalize(event, payload)
        if item is None:
            return []
        return [mark_incoming(item, self.echo_actors)]

    def post(self, effect: Effect) -> str:
        """Post a comment, checking for the idempotency marker first (spec §10)."""
        body = json.loads(effect.payload)
        repo = str(body["repo"])
        issue = int(body["issue"])
        text = str(body["body"])
        marker = comment_marker(effect.idempotency_key)
        marked = marked_body(text, effect.idempotency_key)
        try:
            with (
                nullcontext(self._client)
                if self._client is not None
                else httpx.Client(timeout=30.0)
            ) as client:
                existing = self._find_marked_comment(client, repo, issue, marker)
                if existing is not None:
                    return f"issue_comment:{existing}"
                response = client.post(
                    f"{self.api_url}/repos/{repo}/issues/{issue}/comments",
                    headers=self._headers(),
                    json={"body": marked},
                )
                if response.status_code >= 400:
                    raise PermanentEffectError(f"github post failed: {response.status_code}")
                ident = response.json().get("id")
                return f"issue_comment:{ident}" if ident is not None else ""
        except httpx.HTTPError as exc:
            raise PermanentEffectError(f"github post failed: {exc}") from exc

    def _headers(self) -> dict[str, str]:
        headers = {
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
        }
        if self.token:
            headers["Authorization"] = f"Bearer {self.token}"
        return headers

    def _poll_repo(self, client: httpx.Client, repo: str, since: str) -> list[IncomingObservation]:
        items: list[IncomingObservation] = []
        items.extend(self._poll_issue_comments(client, repo, since))
        items.extend(self._poll_review_comments(client, repo, since))
        items.extend(self._poll_pulls(client, repo, since))
        items.extend(self._poll_workflow_runs(client, repo, since))
        return items

    def _poll_issue_comments(
        self, client: httpx.Client, repo: str, since: str
    ) -> list[IncomingObservation]:
        out: list[IncomingObservation] = []
        for comment in self._paginate(
            client,
            f"{self.api_url}/repos/{repo}/issues/comments",
            {"since": since, "per_page": "100", "sort": "updated", "direction": "asc"},
        ):
            issue_url = str(comment.get("issue_url") or "")
            number = _number_from_url(issue_url)
            if number is None:
                continue
            issue = self._get_json(client, issue_url) or {
                "number": number,
                **(
                    {"pull_request": {"url": comment.get("html_url")}}
                    if _looks_like_pr(comment)
                    else {}
                ),
            }
            payload = {
                "action": "created",
                "comment": comment,
                "issue": issue,
                "repository": {"full_name": repo},
            }
            item = normalize("issue_comment", payload)
            if item is not None:
                out.append(item)
        return out

    def _poll_review_comments(
        self, client: httpx.Client, repo: str, since: str
    ) -> list[IncomingObservation]:
        out: list[IncomingObservation] = []
        for comment in self._paginate(
            client,
            f"{self.api_url}/repos/{repo}/pulls/comments",
            {"since": since, "per_page": "100", "sort": "updated", "direction": "asc"},
        ):
            pr_url = str(comment.get("pull_request_url") or "")
            number = _number_from_url(pr_url)
            payload = {
                "action": "created",
                "comment": comment,
                "pull_request": {"number": number},
                "repository": {"full_name": repo},
            }
            item = normalize("pull_request_review_comment", payload)
            if item is not None:
                out.append(item)
        return out

    def _poll_pulls(self, client: httpx.Client, repo: str, since: str) -> list[IncomingObservation]:
        out: list[IncomingObservation] = []
        for pull in self._paginate(
            client,
            f"{self.api_url}/repos/{repo}/pulls",
            {"state": "all", "sort": "updated", "direction": "desc", "per_page": "50"},
        ):
            updated = str(pull.get("updated_at") or "")
            if updated and updated < since:
                break
            action = _pull_action(pull)
            payload = {
                "action": action,
                "pull_request": pull,
                "repository": {"full_name": repo},
            }
            item = normalize("pull_request", payload)
            if item is not None:
                out.append(item)
        return out

    def _poll_workflow_runs(
        self, client: httpx.Client, repo: str, since: str
    ) -> list[IncomingObservation]:
        out: list[IncomingObservation] = []
        for run in self._paginate(
            client,
            f"{self.api_url}/repos/{repo}/actions/runs",
            {"created": f">={since}", "per_page": "50"},
            list_key="workflow_runs",
        ):
            payload = {
                "action": "completed",
                "workflow_run": run,
                "repository": {"full_name": repo},
            }
            item = normalize("workflow_run", payload)
            if item is not None:
                out.append(item)
        return out

    def _paginate(
        self,
        client: httpx.Client,
        url: str,
        params: dict[str, str],
        *,
        list_key: str | None = None,
        pages: int = 3,
    ) -> list[dict[str, Any]]:
        items: list[dict[str, Any]] = []
        next_url: str | None = url
        next_params: dict[str, str] | None = params
        for _ in range(pages):
            if next_url is None:
                break
            response = client.get(next_url, headers=self._headers(), params=next_params)
            response.raise_for_status()
            body = response.json()
            chunk: list[Any]
            if list_key is not None and isinstance(body, dict):
                chunk = body.get(list_key) or []
            elif isinstance(body, list):
                chunk = body
            else:
                chunk = []
            items.extend(item for item in chunk if isinstance(item, dict))
            next_url = _next_link(response.headers.get("link"))
            next_params = None
        return items

    def _find_marked_comment(
        self, client: httpx.Client, repo: str, issue: int, marker: str
    ) -> int | None:
        comments = self._paginate(
            client,
            f"{self.api_url}/repos/{repo}/issues/{issue}/comments",
            {"per_page": "100"},
        )
        for comment in comments:
            if marker in str(comment.get("body") or ""):
                ident = comment.get("id")
                return int(ident) if ident is not None else None
        return None

    def _get_json(self, client: httpx.Client, url: str) -> dict[str, Any] | None:
        if not url:
            return None
        response = client.get(url, headers=self._headers())
        if response.status_code >= 400:
            return None
        body = response.json()
        return body if isinstance(body, dict) else None


def _looks_like_pr(comment: dict[str, Any]) -> bool:
    html = str(comment.get("html_url") or "")
    return "/pull/" in html or "/pulls/" in html


def normalize(event: str, payload: dict[str, Any]) -> IncomingObservation | None:
    """Turn a GitHub event into one observation. Shared by poll and receive."""
    if event == "issue_comment":
        return _issue_comment(payload)
    if event == "pull_request_review_comment":
        return _review_comment(payload)
    if event == "pull_request_review":
        return _review(payload)
    if event == "pull_request":
        return _pull_request(payload)
    if event == "issues":
        return _issues(payload)
    if event in {"push", "create", "delete"}:
        return _ref_event(event, payload)
    if event == "workflow_run":
        return _workflow_run(payload)
    if event in {"check_suite", "check_run"}:
        return _check(event, payload)
    if event == "deployment_status":
        return _deployment(payload)
    log.debug("ignoring github event %s", event)
    return None


def _repo(payload: dict[str, Any]) -> str:
    repo = payload.get("repository") or {}
    return str(repo.get("full_name") or "")


def _when(*candidates: Any) -> str:
    for value in candidates:
        if isinstance(value, str) and value:
            return value
    return now_ts()


def _issue_comment(payload: dict[str, Any]) -> IncomingObservation | None:
    comment = payload.get("comment") or {}
    issue = payload.get("issue") or {}
    number = issue.get("number")
    ident = comment.get("id")
    if number is None or ident is None:
        return None
    is_pr = "pull_request" in issue
    body = str(comment.get("body") or "")
    distilled = {
        "event": "issue_comment",
        "action": payload.get("action") or "created",
        "repo": _repo(payload),
        "issue_number": number,
        "is_pr": is_pr,
        "comment_id": ident,
        "author": (comment.get("user") or {}).get("login"),
        "body": body[:4000],
        "html_url": comment.get("html_url"),
        "created_at": comment.get("created_at"),
    }
    case_key = f"pr:{number}" if is_pr else f"issue:{number}"
    return incoming(
        source=SOURCE,
        external_id=f"issue_comment:{ident}",
        case_key=case_key,
        payload=distilled,
        has_prose=True,
        observed_at=_when(comment.get("updated_at"), comment.get("created_at")),
        subject=extract_subject(body, str(issue.get("title") or ""), str(issue.get("body") or "")),
    )


def _review_comment(payload: dict[str, Any]) -> IncomingObservation | None:
    comment = payload.get("comment") or {}
    pull = payload.get("pull_request") or {}
    number = pull.get("number")
    ident = comment.get("id")
    if number is None or ident is None:
        return None
    root = comment.get("in_reply_to_id") or ident
    body = str(comment.get("body") or "")
    distilled = {
        "event": "pull_request_review_comment",
        "action": payload.get("action") or "created",
        "repo": _repo(payload),
        "pr_number": number,
        "comment_id": ident,
        "thread_root": root,
        "path": comment.get("path"),
        "author": (comment.get("user") or {}).get("login"),
        "body": body[:4000],
        "html_url": comment.get("html_url"),
    }
    return incoming(
        source=SOURCE,
        external_id=f"pr_review_comment:{ident}",
        case_key=f"review:{number}:{root}",
        payload=distilled,
        has_prose=True,
        observed_at=_when(comment.get("updated_at"), comment.get("created_at")),
        subject=extract_subject(body, str(pull.get("title") or ""), str(pull.get("body") or "")),
    )


def _review(payload: dict[str, Any]) -> IncomingObservation | None:
    review = payload.get("review") or {}
    pull = payload.get("pull_request") or {}
    number = pull.get("number")
    ident = review.get("id")
    if number is None or ident is None:
        return None
    body = str(review.get("body") or "")
    distilled = {
        "event": "pull_request_review",
        "action": payload.get("action") or "submitted",
        "repo": _repo(payload),
        "pr_number": number,
        "review_id": ident,
        "state": review.get("state"),
        "body": body[:4000],
        "author": (review.get("user") or {}).get("login"),
    }
    return incoming(
        source=SOURCE,
        external_id=f"pr_review:{ident}",
        case_key=f"pr:{number}",
        payload=distilled,
        has_prose=bool(body.strip()),
        observed_at=_when(review.get("submitted_at")),
        subject=extract_subject(body, str(pull.get("title") or "")),
    )


def _pull_request(payload: dict[str, Any]) -> IncomingObservation | None:
    pull = payload.get("pull_request") or {}
    number = pull.get("number")
    ident = pull.get("id")
    action = str(payload.get("action") or "")
    if number is None or ident is None or not action:
        return None
    merged = bool(pull.get("merged"))
    body = str(pull.get("body") or "")
    title = str(pull.get("title") or "")
    distilled = {
        "event": "pull_request",
        "action": action,
        "repo": _repo(payload),
        "pr_number": number,
        "merged": merged,
        "title": title,
        "body": body[:2000],
        "head_sha": (pull.get("head") or {}).get("sha"),
        "label": ((payload.get("label") or {}).get("name") if action == "labeled" else None),
    }
    extra = ""
    if action == "synchronize":
        extra = f":{distilled['head_sha'] or ''}"
    elif action == "labeled":
        extra = f":{distilled['label'] or ''}"
    has_prose = action not in {"closed", "reopened", "synchronize", "ready_for_review"}
    return incoming(
        source=SOURCE,
        external_id=f"pull_request:{ident}:{action}{extra}",
        case_key=f"pr:{number}",
        payload=distilled,
        has_prose=has_prose,
        observed_at=_when(pull.get("updated_at"), pull.get("closed_at"), pull.get("merged_at")),
        subject=extract_subject(title, body, str((pull.get("head") or {}).get("ref") or "")),
    )


def _issues(payload: dict[str, Any]) -> IncomingObservation | None:
    issue = payload.get("issue") or {}
    number = issue.get("number")
    ident = issue.get("id")
    action = str(payload.get("action") or "")
    if number is None or ident is None or not action:
        return None
    body = str(issue.get("body") or "")
    title = str(issue.get("title") or "")
    distilled = {
        "event": "issues",
        "action": action,
        "repo": _repo(payload),
        "issue_number": number,
        "title": title,
        "body": body[:2000],
        "label": ((payload.get("label") or {}).get("name") if action == "labeled" else None),
    }
    extra = f":{distilled['label']}" if action == "labeled" else ""
    return incoming(
        source=SOURCE,
        external_id=f"issue:{ident}:{action}{extra}",
        case_key=f"issue:{number}",
        payload=distilled,
        has_prose=True,
        observed_at=_when(issue.get("updated_at"), issue.get("closed_at")),
        subject=extract_subject(title, body),
    )


def _ref_event(event: str, payload: dict[str, Any]) -> IncomingObservation | None:
    ref = str(payload.get("ref") or "")
    if not ref:
        return None
    repo = _repo(payload)
    after = str(payload.get("after") or payload.get("sha") or payload.get("ref_type") or "")
    distilled = {
        "event": event,
        "repo": repo,
        "ref": ref,
        "ref_type": payload.get("ref_type"),
        "after": after,
        "forced": payload.get("forced"),
    }
    return incoming(
        source=SOURCE,
        external_id=f"{event}:{repo}:{ref}:{after}",
        case_key=f"{repo}:ref:{ref}",
        payload=distilled,
        has_prose=False,
        observed_at=_when(
            payload.get("head_commit", {}).get("timestamp")
            if isinstance(payload.get("head_commit"), dict)
            else None
        ),
        subject=extract_subject(ref),
    )


def _workflow_run(payload: dict[str, Any]) -> IncomingObservation | None:
    run = payload.get("workflow_run") or {}
    ident = run.get("id")
    if ident is None:
        return None
    repo = _repo(payload) or str((run.get("repository") or {}).get("full_name") or "")
    workflow = str(run.get("name") or (run.get("path") or "workflow"))
    prs = run.get("pull_requests") or []
    pr_number = prs[0].get("number") if prs and isinstance(prs[0], dict) else None
    branch = str(run.get("head_branch") or "")
    identity = f"pr:{pr_number}" if pr_number is not None else branch
    conclusion = run.get("conclusion")
    distilled = {
        "event": "workflow_run",
        "repo": repo,
        "workflow": workflow,
        "branch": branch,
        "pr": pr_number,
        "run_id": ident,
        "conclusion": conclusion,
        "status": run.get("status"),
        "html_url": run.get("html_url"),
        "failed_jobs": _failed_jobs(run),
    }
    has_prose = conclusion not in FACT_CONCLUSIONS
    return incoming(
        source=SOURCE,
        external_id=f"workflow_run:{ident}",
        case_key=f"{repo}:{identity}:{workflow}",
        payload=distilled,
        has_prose=has_prose,
        observed_at=_when(run.get("updated_at"), run.get("run_started_at")),
        subject=extract_subject(branch, str(run.get("display_title") or "")),
    )


def _check(event: str, payload: dict[str, Any]) -> IncomingObservation | None:
    node = payload.get(event) or {}
    ident = node.get("id")
    if ident is None:
        return None
    repo = _repo(payload)
    name = str(node.get("name") or node.get("app") or event)
    branch = str(
        node.get("head_branch") or (node.get("check_suite") or {}).get("head_branch") or ""
    )
    conclusion = node.get("conclusion")
    distilled = {
        "event": event,
        "repo": repo,
        "name": name,
        "branch": branch,
        "conclusion": conclusion,
        "status": node.get("status"),
        "html_url": node.get("html_url"),
    }
    return incoming(
        source=SOURCE,
        external_id=f"{event}:{ident}",
        case_key=f"{repo}:{branch}:{name}",
        payload=distilled,
        has_prose=conclusion not in FACT_CONCLUSIONS,
        observed_at=_when(node.get("completed_at"), node.get("started_at")),
        subject=extract_subject(branch),
    )


def _deployment(payload: dict[str, Any]) -> IncomingObservation | None:
    status = payload.get("deployment_status") or payload
    deployment = payload.get("deployment") or {}
    ident = status.get("id")
    if ident is None:
        return None
    repo = _repo(payload)
    environment = str(status.get("environment") or deployment.get("environment") or "production")
    distilled = {
        "event": "deployment_status",
        "repo": repo,
        "environment": environment,
        "state": status.get("state"),
        "description": str(status.get("description") or "")[:500],
    }
    return incoming(
        source=SOURCE,
        external_id=f"deployment_status:{ident}",
        case_key=f"{repo}:deploy:{environment}",
        payload=distilled,
        has_prose=False,
        observed_at=_when(status.get("created_at"), status.get("updated_at")),
        subject=extract_subject(environment),
    )


def _failed_jobs(run: dict[str, Any]) -> list[str]:
    jobs = run.get("failed_jobs")
    if isinstance(jobs, list):
        names = [str(job) for job in jobs[:12]]
        return names
    return []


def _number_from_url(url: str) -> int | None:
    if not url:
        return None
    parts = [part for part in url.rstrip("/").split("/") if part]
    if not parts:
        return None
    try:
        return int(parts[-1])
    except ValueError:
        return None


def _pull_action(pull: dict[str, Any]) -> str:
    if pull.get("merged"):
        return "closed"
    if pull.get("state") == "closed":
        return "closed"
    if pull.get("state") == "open" and pull.get("closed_at"):
        return "reopened"
    return "opened"


def _since(cursor: str | None, lookback_seconds: int, now: str) -> str:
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


def _advance(since: str, observations: list[IncomingObservation]) -> str:
    latest = since
    for item in observations:
        if item.observed_at > latest:
            latest = item.observed_at
    return json.dumps({"since": latest}, separators=(",", ":"))


def _next_link(header: str | None) -> str | None:
    if not header:
        return None
    for part in header.split(","):
        section = part.strip()
        if 'rel="next"' not in section:
            continue
        start = section.find("<")
        end = section.find(">")
        if start != -1 and end != -1:
            return section[start + 1 : end]
    return None
