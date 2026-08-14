"""Jira adapter. Case identity is the issue key; comment chains supply it directly."""

from __future__ import annotations

import base64
import json
import logging
from collections.abc import Sequence
from contextlib import nullcontext
from typing import Any
from urllib.parse import quote

import httpx

from vermittlung.adapters.normalize import (
    adf_to_text,
    cursor_advance,
    cursor_since,
    extract_subject,
    incoming,
    map_remote_status,
)
from vermittlung.clock import Clock, now_ts
from vermittlung.echo import comment_marker, mark_incoming, marked_body
from vermittlung.exceptions import AdapterError, PermanentEffectError
from vermittlung.models import Effect, IncomingObservation

log = logging.getLogger(__name__)

SOURCE = "jira"

# Typed from/to changelog fields. Closing an issue is not in this set (spec §7).
FACT_FIELDS = frozenset(
    {
        "status",
        "resolution",
        "assignee",
        "priority",
        "issuetype",
        "Issue Type",
        "Sprint",
        "story_points",
        "Story Points",
    }
)


class JiraAdapter:
    name = SOURCE

    def __init__(
        self,
        *,
        base_url: str = "",
        email: str | None = None,
        token: str | None = None,
        jql: str = "",
        lookback_seconds: int = 3600,
        echo_actors: Sequence[str] = (),
        client: httpx.Client | None = None,
        clock: Clock = now_ts,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.email = email
        self.token = token
        self.jql = jql
        self.lookback_seconds = lookback_seconds
        self.echo_actors = frozenset(a.casefold() for a in echo_actors if a)
        self.clock = clock
        self._client = client

    def poll(self, cursor: str | None) -> tuple[list[IncomingObservation], str]:
        since = cursor_since(cursor, self.lookback_seconds, self.clock())
        if not self.base_url or not self.token:
            return [], cursor or since
        try:
            with (
                nullcontext(self._client)
                if self._client is not None
                else httpx.Client(timeout=30.0)
            ) as client:
                observations = self._poll_search(client, since)
        except httpx.HTTPError as exc:
            raise AdapterError(f"jira poll failed: {exc}") from exc
        marked = [mark_incoming(item, self.echo_actors) for item in observations]
        return marked, cursor_advance(since, marked)

    def receive(self, delivery: bytes) -> list[IncomingObservation]:
        event, payload = parse_jira_delivery(delivery)
        items = normalize_jira(event, payload)
        return [mark_incoming(item, self.echo_actors) for item in items]

    def post(self, effect: Effect) -> str:
        """Post a comment, checking for the idempotency marker first (spec §10)."""
        if not self.base_url or not self.token:
            raise PermanentEffectError("jira adapter is not configured to post")
        body = json.loads(effect.payload)
        issue = str(body["issue"])
        text = str(body["body"])
        marker = comment_marker(effect.idempotency_key)
        marked = marked_body(text, effect.idempotency_key)
        try:
            with (
                nullcontext(self._client)
                if self._client is not None
                else httpx.Client(timeout=30.0)
            ) as client:
                existing = self._find_marked_comment(client, issue, marker)
                if existing is not None:
                    return f"comment:{existing}"
                response = client.post(
                    f"{self.base_url}/rest/api/3/issue/{quote(issue, safe='')}/comment",
                    headers=self._headers(),
                    json=_adf_comment(marked),
                )
                if response.status_code >= 400:
                    raise PermanentEffectError(f"jira post failed: {response.status_code}")
                ident = (response.json() or {}).get("id")
                return f"comment:{ident}" if ident is not None else ""
        except httpx.HTTPError as exc:
            raise PermanentEffectError(f"jira post failed: {exc}") from exc

    def _headers(self) -> dict[str, str]:
        headers = {"Accept": "application/json", "Content-Type": "application/json"}
        if self.email and self.token:
            token = base64.b64encode(f"{self.email}:{self.token}".encode()).decode()
            headers["Authorization"] = f"Basic {token}"
        elif self.token:
            headers["Authorization"] = f"Bearer {self.token}"
        return headers

    def _poll_search(self, client: httpx.Client, since: str) -> list[IncomingObservation]:
        jql = self.jql.strip() or f'updated >= "{_jql_stamp(since)}" ORDER BY updated ASC'
        response = client.get(
            f"{self.base_url}/rest/api/3/search",
            headers=self._headers(),
            params={
                "jql": jql,
                "maxResults": "50",
                "fields": "summary,description,comment,status,updated,issuetype",
                "expand": "changelog",
            },
        )
        response.raise_for_status()
        body = response.json()
        issues = body.get("issues") if isinstance(body, dict) else None
        if not isinstance(issues, list):
            return []
        items: list[IncomingObservation] = []
        for issue in issues:
            if not isinstance(issue, dict):
                continue
            changelog = issue.get("changelog") or {}
            items.extend(
                normalize_jira("jira:issue_updated", {"issue": issue, "changelog": changelog})
            )
            fields: dict[str, Any] = {}
            issue_fields = issue.get("fields")
            if isinstance(issue_fields, dict):
                fields = issue_fields
            comment_block = (
                fields.get("comment") if isinstance(fields.get("comment"), dict) else None
            )
            comments = comment_block.get("comments") if isinstance(comment_block, dict) else None
            if isinstance(comments, list):
                for comment in comments:
                    if not isinstance(comment, dict):
                        continue
                    updated = str(comment.get("updated") or comment.get("created") or "")
                    if updated and updated < since:
                        continue
                    items.extend(
                        normalize_jira(
                            "comment_created",
                            {"issue": issue, "comment": comment},
                        )
                    )
        return items

    def _find_marked_comment(self, client: httpx.Client, issue: str, marker: str) -> str | None:
        response = client.get(
            f"{self.base_url}/rest/api/3/issue/{quote(issue, safe='')}/comment",
            headers=self._headers(),
            params={"maxResults": "100"},
        )
        if response.status_code >= 400:
            return None
        body = response.json()
        comments = body.get("comments") if isinstance(body, dict) else None
        if not isinstance(comments, list):
            return None
        for comment in comments:
            if not isinstance(comment, dict):
                continue
            text = adf_to_text(comment.get("body"))
            if marker in text:
                ident = comment.get("id")
                return str(ident) if ident is not None else None
        return None


def parse_jira_delivery(delivery: bytes) -> tuple[str, dict[str, Any]]:
    body = json.loads(delivery.decode("utf-8"))
    if not isinstance(body, dict):
        raise ValueError("delivery must be a JSON object")
    event = body.get("event")
    if isinstance(event, str) and "payload" in body and isinstance(body["payload"], dict):
        return event, body["payload"]
    webhook = body.get("webhookEvent")
    if isinstance(webhook, str):
        return webhook, body
    if "comment" in body:
        return "comment_created", body
    if "changelog" in body or "issue" in body:
        return "jira:issue_updated", body
    raise ValueError("cannot infer jira event type from delivery")


def normalize_jira(event: str, payload: dict[str, Any]) -> list[IncomingObservation]:
    """Turn a Jira webhook or sweep payload into observations. Shared by poll and receive."""
    if event in {"comment_created", "comment_updated", "jira:issue_commented"}:
        item = _comment(payload)
        return [item] if item is not None else []
    if event in {"jira:issue_created", "jira:issue_updated", "jira:issue_deleted"}:
        return _issue_event(event, payload)
    log.debug("ignoring jira event %s", event)
    return []


def _issue(payload: dict[str, Any]) -> dict[str, Any]:
    issue = payload.get("issue")
    return issue if isinstance(issue, dict) else {}


def _issue_key(payload: dict[str, Any]) -> str:
    issue = _issue(payload)
    return str(issue.get("key") or payload.get("issue_key") or "")


def _fields(issue: dict[str, Any]) -> dict[str, Any]:
    fields = issue.get("fields")
    return fields if isinstance(fields, dict) else {}


def _author(node: dict[str, Any]) -> str | None:
    user = node.get("author") or node.get("updateAuthor") or node.get("user") or {}
    if isinstance(user, str):
        return user
    if not isinstance(user, dict):
        user = {}
    for key in ("accountId", "name", "displayName", "emailAddress", "key"):
        value = user.get(key)
        if isinstance(value, str) and value:
            return value
    top = node.get("user")
    if isinstance(top, dict):
        return _author(top)
    return None


def _comment(payload: dict[str, Any]) -> IncomingObservation | None:
    comment = payload.get("comment")
    if not isinstance(comment, dict):
        return None
    ident = comment.get("id")
    key = _issue_key(payload)
    if ident is None or not key:
        return None
    issue = _issue(payload)
    fields = _fields(issue)
    body = adf_to_text(comment.get("body"))
    summary = str(fields.get("summary") or issue.get("summary") or "")
    distilled = {
        "event": "comment",
        "issue": key,
        "comment_id": ident,
        "author": _author(comment) or _author(payload),
        "body": body[:4000],
        "created": comment.get("created"),
        "updated": comment.get("updated"),
    }
    return incoming(
        source=SOURCE,
        external_id=f"comment:{ident}",
        case_key=key,
        payload=distilled,
        has_prose=True,
        observed_at=str(comment.get("updated") or comment.get("created") or now_ts()),
        subject=extract_subject(body, summary, str(fields.get("description") or "")),
    )


def _issue_event(event: str, payload: dict[str, Any]) -> list[IncomingObservation]:
    issue = _issue(payload)
    key = _issue_key(payload)
    if not key:
        return []
    fields = _fields(issue)
    summary = str(fields.get("summary") or "")
    description = adf_to_text(fields.get("description"))
    items: list[IncomingObservation] = []
    changelog = payload.get("changelog") or issue.get("changelog") or {}
    histories = []
    if isinstance(changelog, dict):
        if isinstance(changelog.get("items"), list):
            histories = [changelog]
        elif isinstance(changelog.get("histories"), list):
            histories = [h for h in changelog["histories"] if isinstance(h, dict)]
    actor = _author(payload) or _author(changelog if isinstance(changelog, dict) else {})
    for history in histories:
        history_id = history.get("id") or changelog.get("id")
        history_actor = _author(history) or actor
        created = str(history.get("created") or payload.get("timestamp") or now_ts())
        raw_items = history.get("items") or []
        if not isinstance(raw_items, list):
            continue
        for index, change in enumerate(raw_items):
            if not isinstance(change, dict):
                continue
            item = _field_change(key, history_id, index, change, history_actor, created, summary)
            if item is not None:
                items.append(item)
    if event == "jira:issue_created" or not items:
        ident = issue.get("id") or key
        action = "created" if event == "jira:issue_created" else str(event).rsplit(":", 1)[-1]
        observed = str(fields.get("updated") or fields.get("created") or now_ts())
        distilled = {
            "event": "issue",
            "action": action,
            "issue": key,
            "summary": summary,
            "description": description[:2000],
            "status": _status_name(fields),
            "author": actor,
        }
        items.append(
            incoming(
                source=SOURCE,
                external_id=f"issue:{ident}:{action}:{observed}",
                case_key=key,
                payload=distilled,
                has_prose=True,
                observed_at=observed,
                subject=extract_subject(summary, description),
            )
        )
    comment = payload.get("comment")
    if isinstance(comment, dict):
        wrapped = _comment({**payload, "comment": comment})
        if wrapped is not None:
            items.append(wrapped)
    return items


def _field_change(
    key: str,
    history_id: Any,
    index: int,
    change: dict[str, Any],
    actor: str | None,
    created: str,
    summary: str,
) -> IncomingObservation | None:
    field = str(change.get("field") or change.get("fieldId") or "")
    if not field:
        return None
    frm = change.get("fromString")
    if frm is None:
        frm = change.get("from")
    to = change.get("toString")
    if to is None:
        to = change.get("to")
    mapped_field = _map_field(field)
    mapped_to = (
        map_remote_status(None if to is None else str(to)) if mapped_field == "status" else None
    )
    if mapped_field == "status" and mapped_to is None:
        mapped_field = "remote_status"
    distilled = {
        "event": "field_change",
        "issue": key,
        "field": mapped_field,
        "from": None if frm is None else str(frm),
        "to": mapped_to if mapped_to is not None else (None if to is None else str(to)),
        "author": actor,
        "remote_field": field,
    }
    has_prose = field not in FACT_FIELDS and str(change.get("fieldtype") or "") != "jira"
    if field in FACT_FIELDS:
        has_prose = False
    # Closing / resolution-without-reason is prose (spec §7).
    if field.casefold() in {"status"} and str(to).casefold() in {"done", "closed", "resolved"}:
        has_prose = True
        distilled["event"] = "issue"
        distilled["action"] = "closed"
    ident = history_id if history_id is not None else created
    return incoming(
        source=SOURCE,
        external_id=f"changelog:{ident}:{field}:{index}",
        case_key=key,
        payload=distilled,
        has_prose=has_prose,
        observed_at=created if isinstance(created, str) else now_ts(),
        subject=extract_subject(summary, str(to or ""), str(frm or "")),
    )


def _map_field(field: str) -> str:
    lowered = field.casefold()
    if lowered in {"status", "statuscategory"}:
        return "status"
    if lowered in {"assignee"}:
        return "assignee"
    if lowered in {"priority"}:
        return "priority"
    return field


def _status_name(fields: dict[str, Any]) -> str | None:
    status = fields.get("status")
    if isinstance(status, dict):
        return str(status.get("name") or status.get("id") or "") or None
    if isinstance(status, str):
        return status
    return None


def _jql_stamp(since: str) -> str:
    return since.replace("T", " ").replace("Z", "").split(".")[0]


def _adf_comment(text: str) -> dict[str, Any]:
    return {
        "body": {
            "type": "doc",
            "version": 1,
            "content": [
                {
                    "type": "paragraph",
                    "content": [{"type": "text", "text": text}],
                }
            ],
        }
    }
