"""Linear adapter. Case identity is the issue identifier (``ENG-123``)."""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
from collections.abc import Sequence
from typing import Any

import httpx

from vermittlung.adapters.normalize import (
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

SOURCE = "linear"
API_URL = "https://api.linear.app/graphql"

STATUS_FACT = frozenset(
    {
        "status",
        "state",
        "priority",
        "assigneeId",
        "assignee",
        "estimate",
        "labelIds",
        "cycleId",
        "projectId",
    }
)
PROSE_FIELDS = frozenset({"title", "description", "body"})


class LinearAdapter:
    name = SOURCE

    def __init__(
        self,
        *,
        api_key: str | None = None,
        api_url: str = API_URL,
        lookback_seconds: int = 3600,
        echo_actors: Sequence[str] = (),
        webhook_secret: str | None = None,
        client: httpx.Client | None = None,
        clock: Clock = now_ts,
    ) -> None:
        self.api_key = api_key
        self.api_url = api_url.rstrip("/")
        self.lookback_seconds = lookback_seconds
        self.echo_actors = frozenset(a.casefold() for a in echo_actors if a)
        self.webhook_secret = webhook_secret
        self.clock = clock
        self._client = client

    def poll(self, cursor: str | None) -> tuple[list[IncomingObservation], str]:
        since = cursor_since(cursor, self.lookback_seconds, self.clock())
        if not self.api_key:
            return [], cursor or since
        client = self._client or httpx.Client(timeout=30.0)
        owns = self._client is None
        try:
            observations = self._poll_since(client, since)
        except httpx.HTTPError as exc:
            raise AdapterError(f"linear poll failed: {exc}") from exc
        finally:
            if owns:
                client.close()
        marked = [mark_incoming(item, self.echo_actors) for item in observations]
        return marked, cursor_advance(since, marked)

    def receive(self, delivery: bytes) -> list[IncomingObservation]:
        event, payload = parse_linear_delivery(delivery)
        items = normalize_linear(event, payload)
        return [mark_incoming(item, self.echo_actors) for item in items]

    def post(self, effect: Effect) -> str:
        if not self.api_key:
            raise PermanentEffectError("linear adapter is not configured to post")
        body = json.loads(effect.payload)
        issue_id = str(body.get("issue_id") or body.get("issue") or "")
        if not issue_id:
            raise PermanentEffectError("linear post requires issue_id")
        text = str(body["body"])
        marker = comment_marker(effect.idempotency_key)
        marked = marked_body(text, effect.idempotency_key)
        client = self._client or httpx.Client(timeout=30.0)
        owns = self._client is None
        try:
            existing = self._find_marked_comment(client, issue_id, marker)
            if existing is not None:
                return f"comment:{existing}"
            data = self._graphql(
                client,
                """
                mutation($issueId: String!, $body: String!) {
                  commentCreate(input: { issueId: $issueId, body: $body }) {
                    success
                    comment { id }
                  }
                }
                """,
                {"issueId": issue_id, "body": marked},
            )
            ident = ((data.get("commentCreate") or {}).get("comment") or {}).get("id")
            return f"comment:{ident}" if ident else ""
        except (AdapterError, httpx.HTTPError) as exc:
            raise PermanentEffectError(f"linear post failed: {exc}") from exc
        finally:
            if owns:
                client.close()

    def valid_signature(self, body: bytes, signature: str) -> bool:
        if not self.webhook_secret:
            return True
        digest = hmac.new(self.webhook_secret.encode(), body, hashlib.sha256).hexdigest()
        return hmac.compare_digest(signature, digest)

    def _headers(self) -> dict[str, str]:
        headers = {"Content-Type": "application/json"}
        if self.api_key:
            headers["Authorization"] = self.api_key
        return headers

    def _graphql(
        self, client: httpx.Client, query: str, variables: dict[str, Any]
    ) -> dict[str, Any]:
        response = client.post(
            self.api_url,
            headers=self._headers(),
            json={"query": query, "variables": variables},
        )
        if response.status_code >= 400:
            raise AdapterError(f"linear graphql failed: {response.status_code}")
        body = response.json()
        if body.get("errors"):
            raise AdapterError(f"linear graphql errors: {body['errors']}")
        data = body.get("data")
        return data if isinstance(data, dict) else {}

    def _poll_since(self, client: httpx.Client, since: str) -> list[IncomingObservation]:
        data = self._graphql(
            client,
            """
            query($after: DateTimeOrDuration) {
              comments(filter: { updatedAt: { gte: $after } }, first: 50) {
                nodes {
                  id body createdAt updatedAt
                  user { id name email }
                  issue { id identifier title description }
                }
              }
              issues(filter: { updatedAt: { gte: $after } }, first: 50) {
                nodes {
                  id identifier title description updatedAt createdAt
                  state { id name }
                  assignee { id name }
                }
              }
            }
            """,
            {"after": since},
        )
        items: list[IncomingObservation] = []
        for comment in _nodes(data.get("comments")):
            item = _comment({"data": comment, "type": "Comment", "action": "create"})
            if item is not None:
                items.append(item)
        for issue in _nodes(data.get("issues")):
            items.extend(
                _issue("Issue:update", {"data": issue, "type": "Issue", "action": "update"})
            )
        return items

    def _find_marked_comment(self, client: httpx.Client, issue_id: str, marker: str) -> str | None:
        data = self._graphql(
            client,
            """
            query($id: String!) {
              issue(id: $id) {
                comments(first: 100) { nodes { id body } }
              }
            }
            """,
            {"id": issue_id},
        )
        comments = _nodes((data.get("issue") or {}).get("comments"))
        for comment in comments:
            if marker in str(comment.get("body") or ""):
                ident = comment.get("id")
                return str(ident) if ident is not None else None
        return None


def parse_linear_delivery(delivery: bytes) -> tuple[str, dict[str, Any]]:
    body = json.loads(delivery.decode("utf-8"))
    if not isinstance(body, dict):
        raise ValueError("delivery must be a JSON object")
    event = body.get("event")
    if isinstance(event, str) and "payload" in body and isinstance(body["payload"], dict):
        return event, body["payload"]
    kind = str(body.get("type") or body.get("eventType") or "")
    action = str(body.get("action") or "")
    if kind and action:
        return f"{kind}:{action}", body
    if kind:
        return kind, body
    raise ValueError("cannot infer linear event type from delivery")


def normalize_linear(event: str, payload: dict[str, Any]) -> list[IncomingObservation]:
    kind, _, action = event.partition(":")
    kind = kind or str(payload.get("type") or "")
    action = action or str(payload.get("action") or "")
    if kind.casefold() == "comment":
        item = _comment(payload)
        return [item] if item is not None else []
    if kind.casefold() == "issue":
        return _issue(f"{kind}:{action}", payload)
    log.debug("ignoring linear event %s", event)
    return []


def _data(payload: dict[str, Any]) -> dict[str, Any]:
    data = payload.get("data")
    if isinstance(data, dict):
        return data
    return payload


def _issue_identity(node: dict[str, Any]) -> tuple[str, str]:
    issue = node.get("issue") if isinstance(node.get("issue"), dict) else node
    ident = str(issue.get("identifier") or issue.get("id") or "")
    issue_id = str(issue.get("id") or ident)
    return ident, issue_id


def _actor(payload: dict[str, Any], node: dict[str, Any]) -> str | None:
    for candidate in (
        node.get("user"),
        node.get("actor"),
        node.get("assignee"),
        payload.get("actor"),
        (payload.get("data") or {}).get("user") if isinstance(payload.get("data"), dict) else None,
    ):
        if isinstance(candidate, str) and candidate:
            return candidate
        if isinstance(candidate, dict):
            for key in ("email", "name", "id"):
                value = candidate.get(key)
                if isinstance(value, str) and value:
                    return value
    return None


def _comment(payload: dict[str, Any]) -> IncomingObservation | None:
    node = _data(payload)
    ident = node.get("id")
    issue = node.get("issue") if isinstance(node.get("issue"), dict) else {}
    case_key, issue_id = _issue_identity(node)
    if ident is None or not case_key:
        return None
    body = str(node.get("body") or "")
    title = str(issue.get("title") or "")
    distilled = {
        "event": "comment",
        "issue": case_key,
        "issue_id": issue_id,
        "comment_id": ident,
        "author": _actor(payload, node),
        "body": body[:4000],
    }
    return incoming(
        source=SOURCE,
        external_id=f"comment:{ident}",
        case_key=case_key,
        payload=distilled,
        has_prose=True,
        observed_at=str(node.get("updatedAt") or node.get("createdAt") or now_ts()),
        subject=extract_subject(body, title, str(issue.get("description") or "")),
    )


def _issue(event: str, payload: dict[str, Any]) -> list[IncomingObservation]:
    node = _data(payload)
    case_key, issue_id = _issue_identity(node)
    if not case_key:
        return []
    action = event.partition(":")[2] or str(payload.get("action") or "update")
    title = str(node.get("title") or "")
    description = str(node.get("description") or "")
    updated_from = payload.get("updatedFrom") or payload.get("updated_from") or {}
    if not isinstance(updated_from, dict):
        updated_from = {}
    state = node.get("state") if isinstance(node.get("state"), dict) else {}
    status = str(state.get("name") or node.get("status") or "")
    actor = _actor(payload, node)
    changed = set(updated_from)
    if action == "create" or not changed:
        observed = str(node.get("updatedAt") or node.get("createdAt") or now_ts())
        distilled = {
            "event": "issue",
            "action": action or "update",
            "issue": case_key,
            "issue_id": issue_id,
            "title": title,
            "description": description[:2000],
            "status": status,
            "author": actor,
        }
        has_prose = action == "create" or bool(PROSE_FIELDS & changed) or not changed
        if action in {"remove", "delete"}:
            has_prose = True
        return [
            incoming(
                source=SOURCE,
                external_id=f"issue:{issue_id}:{action}:{observed}",
                case_key=case_key,
                payload=distilled,
                has_prose=has_prose,
                observed_at=observed,
                subject=extract_subject(title, description),
            )
        ]
    items: list[IncomingObservation] = []
    for field, previous in updated_from.items():
        current = _current_value(node, field)
        mapped = "status" if field in {"status", "state", "stateId"} else str(field)
        mapped_to = (
            map_remote_status(None if current is None else str(current))
            if mapped == "status"
            else None
        )
        fact = field in STATUS_FACT or mapped == "status"
        if field in PROSE_FIELDS:
            fact = False
        if mapped == "status" and str(current).casefold() in {
            "done",
            "canceled",
            "cancelled",
            "completed",
        }:
            fact = False
        if mapped == "status" and mapped_to is None:
            mapped = "remote_status"
        distilled = {
            "event": "field_change" if fact else "issue",
            "action": action,
            "issue": case_key,
            "issue_id": issue_id,
            "field": mapped,
            "from": None if previous is None else str(previous),
            "to": mapped_to
            if mapped_to is not None
            else (None if current is None else str(current)),
            "author": actor,
            "title": title,
        }
        items.append(
            incoming(
                source=SOURCE,
                external_id=f"issue:{issue_id}:{field}:{previous}",
                case_key=case_key,
                payload=distilled,
                has_prose=not fact,
                observed_at=str(node.get("updatedAt") or now_ts()),
                subject=extract_subject(title, description, str(current or "")),
            )
        )
    return items


def _current_value(node: dict[str, Any], field: str) -> Any:
    if field in {"status", "state", "stateId"}:
        state = node.get("state")
        if isinstance(state, dict):
            return state.get("name") or state.get("id")
        return node.get("status") or node.get("state")
    return node.get(field)


def _nodes(container: Any) -> list[dict[str, Any]]:
    if isinstance(container, dict):
        nodes = container.get("nodes")
        if isinstance(nodes, list):
            return [node for node in nodes if isinstance(node, dict)]
    if isinstance(container, list):
        return [node for node in container if isinstance(node, dict)]
    return []
