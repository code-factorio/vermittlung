"""Linear adapter: issue identifier is the case; comments and status diffs."""

from __future__ import annotations

import json

import httpx

from vermittlung.adapters.linear import LinearAdapter
from vermittlung.echo import marked_body
from vermittlung.models import Effect, EffectKind, EffectStatus


def _comment_delivery(
    *,
    comment_id: str = "c1",
    body: str = "blocks FAC-bbbbbb",
    user: str = "ada",
) -> bytes:
    return json.dumps(
        {
            "type": "Comment",
            "action": "create",
            "data": {
                "id": comment_id,
                "body": body,
                "createdAt": "2026-08-14T00:00:00.000Z",
                "updatedAt": "2026-08-14T00:00:00.000Z",
                "user": {"id": user, "name": user},
                "issue": {
                    "id": "iss1",
                    "identifier": "ENG-9",
                    "title": "Work",
                    "description": "",
                },
            },
        }
    ).encode()


def test_comment_groups_on_identifier() -> None:
    adapter = LinearAdapter()
    items = adapter.receive(_comment_delivery())
    assert items[0].case_key == "ENG-9"
    assert items[0].external_id == "comment:c1"
    assert items[0].has_prose is True
    assert items[0].subject == "FAC-bbbbbb"


def test_status_diff_is_fact_when_mappable() -> None:
    adapter = LinearAdapter()
    items = adapter.receive(
        json.dumps(
            {
                "type": "Issue",
                "action": "update",
                "updatedFrom": {"state": "Todo"},
                "data": {
                    "id": "iss1",
                    "identifier": "ENG-9",
                    "title": "Work",
                    "updatedAt": "2026-08-14T00:00:01.000Z",
                    "state": {"id": "s2", "name": "In Review"},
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


def test_title_change_is_prose() -> None:
    adapter = LinearAdapter()
    items = adapter.receive(
        json.dumps(
            {
                "type": "Issue",
                "action": "update",
                "updatedFrom": {"title": "old"},
                "data": {
                    "id": "iss1",
                    "identifier": "ENG-9",
                    "title": "this supersedes nothing",
                    "updatedAt": "2026-08-14T00:00:01.000Z",
                    "state": {"name": "Todo"},
                },
            }
        ).encode()
    )
    assert items[0].has_prose is True


def test_marker_and_echo_actor() -> None:
    marked = LinearAdapter().receive(_comment_delivery(body=marked_body("hi", "k")))
    assert marked[0].echo is True
    sync = LinearAdapter(echo_actors=["sync-user"])
    items = sync.receive(_comment_delivery(comment_id="c2", body="synced", user="sync-user"))
    assert items[0].echo is True


def test_receive_and_poll_share_comment_identity() -> None:
    delivery = _comment_delivery()

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "data": {
                    "comments": {
                        "nodes": [
                            {
                                "id": "c1",
                                "body": "blocks FAC-bbbbbb",
                                "createdAt": "2026-08-14T00:00:00.000Z",
                                "updatedAt": "2026-08-14T00:00:00.000Z",
                                "user": {"id": "ada", "name": "ada"},
                                "issue": {
                                    "id": "iss1",
                                    "identifier": "ENG-9",
                                    "title": "Work",
                                    "description": "",
                                },
                            }
                        ]
                    },
                    "issues": {"nodes": []},
                }
            },
        )

    adapter = LinearAdapter(
        api_key="lin_k",
        client=httpx.Client(transport=httpx.MockTransport(handler)),
    )
    received = adapter.receive(delivery)
    polled, _cursor = adapter.poll('{"since":"2026-08-13T00:00:00Z"}')
    comments = [item for item in polled if item.external_id.startswith("comment:")]
    assert received[0].external_id == comments[0].external_id
    assert received[0].case_key == comments[0].case_key
    assert received[0].payload == comments[0].payload


def test_post_returns_comment_ref() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        body = request.read()
        payload = json.loads(body)
        if "commentCreate" in payload.get("query", ""):
            return httpx.Response(
                200,
                json={"data": {"commentCreate": {"success": True, "comment": {"id": "c9"}}}},
            )
        return httpx.Response(200, json={"data": {"issue": {"comments": {"nodes": []}}}})

    adapter = LinearAdapter(
        api_key="k",
        client=httpx.Client(transport=httpx.MockTransport(handler)),
    )
    effect = Effect(
        id=1,
        classification_id=1,
        kind=EffectKind.POST_BACK,
        payload=json.dumps({"issue_id": "iss1", "body": "hi"}),
        idempotency_key="abc",
        external_ref=None,
        status=EffectStatus.PENDING,
        attempts=0,
        created_at="t",
    )
    assert adapter.post(effect) == "comment:c9"


def test_poll_is_noop_without_key() -> None:
    observations, cursor = LinearAdapter().poll(None)
    assert observations == []
    assert cursor


def test_linear_signature() -> None:
    adapter = LinearAdapter(webhook_secret="s3cret")
    body = b'{"type":"Comment"}'
    import hashlib
    import hmac

    digest = hmac.new(b"s3cret", body, hashlib.sha256).hexdigest()
    assert adapter.valid_signature(body, digest)
    assert not adapter.valid_signature(body, "nope")
