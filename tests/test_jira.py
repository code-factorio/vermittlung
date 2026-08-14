"""Jira adapter: issue key is the case; comments and typed field changes."""

from __future__ import annotations

import json

import httpx

from vermittlung.adapters.jira import JiraAdapter
from vermittlung.echo import marked_body
from vermittlung.models import Effect, EffectKind, EffectStatus


def _comment_delivery(*, comment_id: str = "100", body: str = "please look at FAC-aaaaaa") -> bytes:
    return json.dumps(
        {
            "webhookEvent": "comment_created",
            "comment": {
                "id": comment_id,
                "body": body,
                "author": {"accountId": "ada", "displayName": "Ada"},
                "created": "2026-08-14T00:00:00.000Z",
                "updated": "2026-08-14T00:00:00.000Z",
            },
            "issue": {
                "key": "PROJ-12",
                "fields": {"summary": "A thing", "description": None},
            },
        }
    ).encode()


def test_comment_groups_on_issue_key_and_is_prose() -> None:
    adapter = JiraAdapter()
    items = adapter.receive(_comment_delivery())
    assert len(items) == 1
    assert items[0].case_key == "PROJ-12"
    assert items[0].external_id == "comment:100"
    assert items[0].has_prose is True
    assert items[0].subject == "FAC-aaaaaa"
    assert items[0].echo is False


def test_typed_status_change_is_fact_when_mappable() -> None:
    adapter = JiraAdapter()
    items = adapter.receive(
        json.dumps(
            {
                "webhookEvent": "jira:issue_updated",
                "user": {"accountId": "sync"},
                "issue": {
                    "id": "1",
                    "key": "PROJ-12",
                    "fields": {"summary": "A", "updated": "2026-08-14T00:00:01.000Z"},
                },
                "changelog": {
                    "id": "c1",
                    "items": [
                        {
                            "field": "status",
                            "fromString": "To Do",
                            "toString": "In Review",
                        }
                    ],
                },
            }
        ).encode()
    )
    assert len(items) == 1
    payload = json.loads(items[0].payload)
    assert payload["event"] == "field_change"
    assert payload["field"] == "status"
    assert payload["to"] == "review"
    assert items[0].has_prose is False


def test_issue_closed_is_prose() -> None:
    adapter = JiraAdapter()
    items = adapter.receive(
        json.dumps(
            {
                "webhookEvent": "jira:issue_updated",
                "issue": {"id": "1", "key": "PROJ-12", "fields": {"summary": "A"}},
                "changelog": {
                    "id": "c2",
                    "items": [{"field": "status", "fromString": "Open", "toString": "Done"}],
                },
            }
        ).encode()
    )
    assert items[0].has_prose is True
    assert json.loads(items[0].payload)["action"] == "closed"


def test_marker_and_echo_actor() -> None:
    marked = JiraAdapter().receive(
        _comment_delivery(comment_id="101", body=marked_body("echo", "k"))
    )
    assert marked[0].echo is True
    sync = JiraAdapter(echo_actors=["sync-bot"])
    items = sync.receive(
        json.dumps(
            {
                "webhookEvent": "comment_created",
                "comment": {
                    "id": "102",
                    "body": "synced",
                    "author": {"accountId": "sync-bot"},
                    "created": "2026-08-14T00:00:00.000Z",
                },
                "issue": {"key": "PROJ-1", "fields": {"summary": "x"}},
            }
        ).encode()
    )
    assert items[0].echo is True


def test_receive_and_poll_share_comment_identity() -> None:
    delivery = _comment_delivery()

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "issues": [
                    {
                        "id": "1",
                        "key": "PROJ-12",
                        "fields": {
                            "summary": "A thing",
                            "description": None,
                            "updated": "2026-08-14T00:00:00.000Z",
                            "comment": {
                                "comments": [
                                    {
                                        "id": "100",
                                        "body": "please look at FAC-aaaaaa",
                                        "author": {"accountId": "ada"},
                                        "created": "2026-08-14T00:00:00.000Z",
                                        "updated": "2026-08-14T00:00:00.000Z",
                                    }
                                ]
                            },
                        },
                        "changelog": {},
                    }
                ]
            },
        )

    adapter = JiraAdapter(
        base_url="https://ex.atlassian.net",
        email="a@b.c",
        token="t",
        client=httpx.Client(transport=httpx.MockTransport(handler)),
    )
    received = adapter.receive(delivery)
    polled, _cursor = adapter.poll('{"since":"2026-08-13T00:00:00Z"}')
    comments = [item for item in polled if item.external_id.startswith("comment:")]
    assert received[0].external_id == comments[0].external_id
    assert received[0].case_key == comments[0].case_key
    assert received[0].payload == comments[0].payload


def test_post_skips_when_marker_present() -> None:
    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(f"{request.method} {request.url.path}")
        if request.method == "GET":
            return httpx.Response(
                200,
                json={
                    "comments": [
                        {
                            "id": "9",
                            "body": {
                                "type": "doc",
                                "content": [
                                    {
                                        "type": "paragraph",
                                        "content": [
                                            {
                                                "type": "text",
                                                "text": "<!-- vermittlung:abc -->\nalready",
                                            }
                                        ],
                                    }
                                ],
                            },
                        }
                    ]
                },
            )
        return httpx.Response(201, json={"id": "10"})

    adapter = JiraAdapter(
        base_url="https://ex.atlassian.net",
        token="t",
        client=httpx.Client(transport=httpx.MockTransport(handler)),
    )
    effect = Effect(
        id=1,
        classification_id=1,
        kind=EffectKind.POST_BACK,
        payload=json.dumps({"issue": "PROJ-12", "body": "hi"}),
        idempotency_key="abc",
        external_ref=None,
        status=EffectStatus.PENDING,
        attempts=0,
        created_at="t",
    )
    assert adapter.post(effect) == "comment:9"
    assert not any(call.startswith("POST") for call in calls)


def test_poll_is_noop_without_credentials() -> None:
    observations, cursor = JiraAdapter().poll(None)
    assert observations == []
    assert cursor
