"""Webhook listener: path routing, HMAC, and enqueue."""

from __future__ import annotations

import hmac
import http.client
import json
from collections.abc import Iterator
from contextlib import contextmanager
from http.server import ThreadingHTTPServer

import pytest

from vermittlung.config import Settings
from vermittlung.store import Store
from vermittlung.webhook import source_from_path, start_server, valid_hmac


def test_source_from_path() -> None:
    assert source_from_path("/webhook/github") == "github"
    assert source_from_path("/jira") == "jira"
    assert source_from_path("/webhook/linear") == "linear"
    assert source_from_path("/nope") is None


def test_valid_hmac() -> None:
    body = b'{"type":"Comment"}'
    digest = hmac.new(b"s3cret", body, "sha256").hexdigest()
    assert not valid_hmac(None, body, "anything")
    assert valid_hmac("s3cret", body, digest)
    assert valid_hmac("s3cret", body, f"sha256={digest}")
    assert valid_hmac("s3cret", body, f"sha256={digest}", prefixed=True)
    assert not valid_hmac("s3cret", body, digest, prefixed=True)
    assert valid_hmac("s3cret", body, "s3cret", allow_plain=True)
    assert not valid_hmac("s3cret", body, "nope")


def test_unknown_path_is_404(settings: Settings) -> None:
    with _listening(settings) as server:
        status, _body = _post(server, "/nope", b"{}")
        assert status == 404


def test_github_delivery_queues(settings: Settings) -> None:
    body = b'{"action":"created"}'
    secret = "s3cret"
    locked = settings.model_copy(update={"github_webhook_secret": secret})
    signature = hmac.new(secret.encode(), body, "sha256").hexdigest()
    with _listening(locked) as server:
        status, payload = _post(
            server,
            "/webhook/github",
            body,
            {
                "X-GitHub-Event": "issue_comment",
                "X-Hub-Signature-256": f"sha256={signature}",
            },
        )
        assert status == 202
        ident = json.loads(payload)["id"]
    queued = Store(settings.database).pending_deliveries("github")
    assert len(queued) == 1
    wrapped = json.loads(queued[0].payload)
    assert wrapped["event"] == "issue_comment"
    assert wrapped["payload"] == {"action": "created"}
    assert ident == 1


def test_github_rejects_bad_signature(settings: Settings) -> None:
    locked = settings.model_copy(update={"github_webhook_secret": "s3cret"})
    with _listening(locked) as server:
        status, _body = _post(server, "/github", b"{}", {"X-Hub-Signature-256": "sha256=nope"})
        assert status == 401


@pytest.mark.parametrize("source", ["github", "ci", "jira", "linear"])
def test_webhook_fails_closed_without_source_secret(settings: Settings, source: str) -> None:
    with _listening(settings) as server:
        status, _body = _post(server, f"/webhook/{source}", b"{}")
        assert status == 503


@pytest.mark.parametrize(
    ("source", "setting", "header"),
    [
        ("github", "github_webhook_secret", "X-Hub-Signature-256"),
        ("ci", "ci_webhook_secret", "X-Hub-Signature-256"),
        ("jira", "jira_webhook_secret", "X-Webhook-Secret"),
        ("linear", "linear_webhook_secret", "Linear-Signature"),
    ],
)
def test_webhook_rejects_bad_provider_signature(
    settings: Settings,
    source: str,
    setting: str,
    header: str,
) -> None:
    locked = settings.model_copy(update={setting: "s3cret"})
    with _listening(locked) as server:
        status, _body = _post(server, f"/webhook/{source}", b"{}", {header: "nope"})
        assert status == 401


@pytest.mark.parametrize(
    ("source", "setting", "header", "prefix"),
    [
        ("github", "github_webhook_secret", "X-Hub-Signature-256", "sha256="),
        ("ci", "ci_webhook_secret", "X-Hub-Signature-256", "sha256="),
        ("linear", "linear_webhook_secret", "Linear-Signature", ""),
    ],
)
def test_webhook_accepts_provider_hmac(
    settings: Settings,
    source: str,
    setting: str,
    header: str,
    prefix: str,
) -> None:
    body = b"{}"
    secret = "s3cret"
    digest = hmac.new(secret.encode(), body, "sha256").hexdigest()
    locked = settings.model_copy(update={setting: secret})
    with _listening(locked) as server:
        status, _body = _post(
            server,
            f"/webhook/{source}",
            body,
            {header: f"{prefix}{digest}"},
        )
        assert status == 202


def test_jira_accepts_plain_shared_secret(settings: Settings) -> None:
    locked = settings.model_copy(update={"jira_webhook_secret": "s3cret"})
    with _listening(locked) as server:
        status, _body = _post(
            server,
            "/webhook/jira",
            b"{}",
            {"X-Webhook-Secret": "s3cret"},
        )
        assert status == 202


def test_webhook_rejects_oversized_body_without_enqueueing(settings: Settings) -> None:
    locked = settings.model_copy(
        update={"github_webhook_secret": "s3cret", "webhook_max_body_bytes": 2}
    )
    with _listening(locked) as server:
        status, _body = _post(server, "/webhook/github", b"{}\n")
        assert status == 413
    assert Store(settings.database).pending_deliveries("github") == []


def test_webhook_requires_content_length(settings: Settings) -> None:
    locked = settings.model_copy(update={"github_webhook_secret": "s3cret"})
    with _listening(locked) as server:
        status, _body = _post_without_content_length(server, "/webhook/github", b"{}")
        assert status == 411


@contextmanager
def _listening(settings: Settings) -> Iterator[ThreadingHTTPServer]:
    server = start_server(settings, "127.0.0.1", 0)
    try:
        yield server
    finally:
        server.shutdown()
        server.server_close()


def _post(
    server: ThreadingHTTPServer,
    path: str,
    body: bytes,
    headers: dict[str, str] | None = None,
) -> tuple[int, bytes]:
    host, port = server.server_address[:2]
    conn = http.client.HTTPConnection(str(host), int(port), timeout=2)
    try:
        conn.request("POST", path, body=body, headers=headers or {})
        response = conn.getresponse()
        return response.status, response.read()
    finally:
        conn.close()


def _post_without_content_length(
    server: ThreadingHTTPServer,
    path: str,
    body: bytes,
) -> tuple[int, bytes]:
    host, port = server.server_address[:2]
    conn = http.client.HTTPConnection(str(host), int(port), timeout=2)
    try:
        conn.putrequest("POST", path)
        conn.endheaders(body)
        response = conn.getresponse()
        return response.status, response.read()
    finally:
        conn.close()
