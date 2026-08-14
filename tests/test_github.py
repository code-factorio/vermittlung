"""GitHub adapter: case identity, prose marks, poll/receive identity."""

from __future__ import annotations

import json

import httpx

from vermittlung.adapters.github import GitHubAdapter, normalize
from vermittlung.adapters.normalize import dump_payload


def _comment_payload(*, comment_id: int = 11, number: int = 4, is_pr: bool = True) -> dict:
    issue = {"number": number, "title": "Fix FAC-eeeeee", "body": ""}
    if is_pr:
        issue["pull_request"] = {"url": "https://api.github.com/repos/o/r/pulls/4"}
    return {
        "action": "created",
        "comment": {
            "id": comment_id,
            "body": "this supersedes nothing",
            "user": {"login": "ada"},
            "html_url": "https://github.com/o/r/pull/4#issuecomment-11",
            "created_at": "2026-08-14T00:00:00Z",
            "updated_at": "2026-08-14T00:00:00Z",
            "issue_url": f"https://api.github.com/repos/o/r/issues/{number}",
        },
        "issue": issue,
        "repository": {"full_name": "o/r"},
    }


def test_issue_comment_is_prose_and_groups_on_pr() -> None:
    item = normalize("issue_comment", _comment_payload())
    assert item is not None
    assert item.has_prose is True
    assert item.case_key == "pr:4"
    assert item.external_id == "issue_comment:11"
    assert item.subject == "FAC-eeeeee"


def test_pr_merged_is_not_prose() -> None:
    item = normalize(
        "pull_request",
        {
            "action": "closed",
            "pull_request": {
                "id": 99,
                "number": 4,
                "merged": True,
                "title": "done",
                "body": "closes FAC-eeeeee",
                "updated_at": "2026-08-14T00:00:00Z",
                "head": {"sha": "abc", "ref": "fix"},
            },
            "repository": {"full_name": "o/r"},
        },
    )
    assert item is not None
    assert item.has_prose is False
    assert item.case_key == "pr:4"
    payload = json.loads(item.payload)
    assert payload["merged"] is True


def test_pr_opened_is_prose() -> None:
    item = normalize(
        "pull_request",
        {
            "action": "opened",
            "pull_request": {
                "id": 99,
                "number": 4,
                "merged": False,
                "title": "this supersedes #412",
                "body": "please",
                "updated_at": "2026-08-14T00:00:00Z",
                "head": {"sha": "abc", "ref": "fix"},
            },
            "repository": {"full_name": "o/r"},
        },
    )
    assert item is not None
    assert item.has_prose is True


def test_issue_closed_is_prose() -> None:
    item = normalize(
        "issues",
        {
            "action": "closed",
            "issue": {
                "id": 7,
                "number": 3,
                "title": "bug",
                "body": "not planned",
                "updated_at": "2026-08-14T00:00:00Z",
            },
            "repository": {"full_name": "o/r"},
        },
    )
    assert item is not None
    assert item.has_prose is True


def test_label_added_is_prose() -> None:
    item = normalize(
        "pull_request",
        {
            "action": "labeled",
            "label": {"name": "blocked"},
            "pull_request": {
                "id": 99,
                "number": 4,
                "merged": False,
                "title": "x",
                "body": "",
                "updated_at": "2026-08-14T00:00:00Z",
                "head": {"sha": "abc", "ref": "fix"},
            },
            "repository": {"full_name": "o/r"},
        },
    )
    assert item is not None
    assert item.has_prose is True


def test_workflow_run_fact_unless_neutral() -> None:
    def run(conclusion: str):
        return normalize(
            "workflow_run",
            {
                "workflow_run": {
                    "id": 55,
                    "name": "ci",
                    "head_branch": "main",
                    "conclusion": conclusion,
                    "status": "completed",
                    "updated_at": "2026-08-14T00:00:00Z",
                    "pull_requests": [],
                    "repository": {"full_name": "o/r"},
                },
                "repository": {"full_name": "o/r"},
            },
        )

    failure = run("failure")
    assert failure is not None
    assert failure.has_prose is False
    assert failure.case_key == "o/r:main:ci"
    neutral = run("neutral")
    assert neutral is not None
    assert neutral.has_prose is True


def test_review_thread_groups_replies() -> None:
    root = normalize(
        "pull_request_review_comment",
        {
            "comment": {
                "id": 1,
                "body": "nit",
                "user": {"login": "a"},
                "created_at": "2026-08-14T00:00:00Z",
            },
            "pull_request": {"number": 8, "title": "x", "body": ""},
            "repository": {"full_name": "o/r"},
        },
    )
    reply = normalize(
        "pull_request_review_comment",
        {
            "comment": {
                "id": 2,
                "in_reply_to_id": 1,
                "body": "fixed",
                "user": {"login": "b"},
                "created_at": "2026-08-14T00:00:01Z",
            },
            "pull_request": {"number": 8, "title": "x", "body": ""},
            "repository": {"full_name": "o/r"},
        },
    )
    assert root is not None
    assert reply is not None
    assert root.case_key == reply.case_key == "review:8:1"


def test_receive_and_poll_produce_identical_rows() -> None:
    payload = _comment_payload()
    delivery = json.dumps({"event": "issue_comment", "payload": payload}).encode()

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path.endswith("/issues/comments"):
            comment = dict(payload["comment"])
            comment["issue_url"] = "https://api.github.com/repos/o/r/issues/4"
            comment["html_url"] = "https://github.com/o/r/pull/4#issuecomment-11"
            return httpx.Response(200, json=[comment])
        if path.endswith("/issues/4"):
            return httpx.Response(200, json=payload["issue"])
        if path.endswith("/actions/runs"):
            return httpx.Response(200, json={"workflow_runs": []})
        return httpx.Response(200, json=[])

    client = httpx.Client(transport=httpx.MockTransport(handler))
    adapter = GitHubAdapter(
        token="t",
        repos=["o/r"],
        api_url="https://api.github.com",
        client=client,
    )
    received = adapter.receive(delivery)
    polled, _cursor = adapter.poll('{"since":"2026-08-13T00:00:00Z"}')
    assert len(received) == 1
    assert len(polled) == 1
    assert received[0].external_id == polled[0].external_id
    assert received[0].case_key == polled[0].case_key
    assert received[0].payload == polled[0].payload
    assert received[0].has_prose == polled[0].has_prose


def test_review_push_check_and_deployment_normalize() -> None:
    review = normalize(
        "pull_request_review",
        {
            "review": {
                "id": 3,
                "body": "looks good FAC-eeeeee",
                "state": "approved",
                "user": {"login": "a"},
                "submitted_at": "2026-08-14T00:00:00Z",
            },
            "pull_request": {"number": 4, "title": "x", "body": ""},
            "repository": {"full_name": "o/r"},
        },
    )
    assert review is not None
    assert review.case_key == "pr:4"
    assert review.has_prose is True
    assert review.subject == "FAC-eeeeee"

    push = normalize(
        "push",
        {
            "ref": "refs/heads/main",
            "after": "abc",
            "repository": {"full_name": "o/r"},
            "head_commit": {"timestamp": "2026-08-14T00:00:00Z"},
        },
    )
    assert push is not None
    assert push.has_prose is False
    assert push.case_key == "o/r:ref:refs/heads/main"

    check = normalize(
        "check_suite",
        {
            "check_suite": {
                "id": 9,
                "head_branch": "main",
                "conclusion": "success",
                "status": "completed",
                "completed_at": "2026-08-14T00:00:00Z",
            },
            "repository": {"full_name": "o/r"},
        },
    )
    assert check is not None
    assert check.has_prose is False

    deploy = normalize(
        "deployment_status",
        {
            "deployment_status": {
                "id": 2,
                "environment": "prod",
                "state": "success",
                "created_at": "2026-08-14T00:00:00Z",
            },
            "deployment": {"environment": "prod"},
            "repository": {"full_name": "o/r"},
        },
    )
    assert deploy is not None
    assert deploy.case_key == "o/r:deploy:prod"
    assert normalize("sponsorship", {}) is None


def test_post_skips_when_marker_present() -> None:
    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(f"{request.method} {request.url.path}")
        if request.method == "GET":
            return httpx.Response(
                200,
                json=[{"id": 77, "body": "<!-- vermittlung:abc -->\nalready"}],
            )
        return httpx.Response(201, json={"id": 78})

    adapter = GitHubAdapter(
        token="t",
        repos=["o/r"],
        client=httpx.Client(transport=httpx.MockTransport(handler)),
    )
    from vermittlung.models import Effect, EffectKind, EffectStatus

    effect = Effect(
        id=1,
        classification_id=1,
        kind=EffectKind.POST_BACK,
        payload=dump_payload({"repo": "o/r", "issue": 4, "body": "hi", "source": "github"}),
        idempotency_key="abc",
        external_ref=None,
        status=EffectStatus.PENDING,
        attempts=0,
        created_at="t",
    )
    ref = adapter.post(effect)
    assert ref == "issue_comment:77"
    assert not any(call.startswith("POST") for call in calls)


def test_post_returns_observation_external_id() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "GET":
            return httpx.Response(200, json=[])
        return httpx.Response(201, json={"id": 42})

    adapter = GitHubAdapter(
        token="t",
        repos=["o/r"],
        client=httpx.Client(transport=httpx.MockTransport(handler)),
    )
    from vermittlung.models import Effect, EffectKind, EffectStatus

    effect = Effect(
        id=1,
        classification_id=1,
        kind=EffectKind.POST_BACK,
        payload=dump_payload({"repo": "o/r", "issue": 4, "body": "hi", "source": "github"}),
        idempotency_key="abc",
        external_ref=None,
        status=EffectStatus.PENDING,
        attempts=0,
        created_at="t",
    )
    assert adapter.post(effect) == "issue_comment:42"
    inbound = normalize("issue_comment", _comment_payload(comment_id=42))
    assert inbound is not None
    assert inbound.external_id == "issue_comment:42"
