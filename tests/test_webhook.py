"""Webhook listener: path routing, HMAC, and enqueue."""

from __future__ import annotations

import hmac
import http.client
import json
from collections.abc import Iterator
from contextlib import contextmanager
from http.server import ThreadingHTTPServer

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
    assert valid_hmac(None, body, "anything")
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
    with _listening(settings) as server:
        status, payload = _post(
            server,
            "/webhook/github",
            body,
            {"X-GitHub-Event": "issue_comment"},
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
