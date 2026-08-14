"""HTTP webhook listener. Authenticates deliveries and enqueues them for the next tick."""

from __future__ import annotations

import hmac
import json
import logging
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

from vermittlung.config import Settings
from vermittlung.tick import TickDeps, build_deps

log = logging.getLogger(__name__)


def start_server(settings: Settings, host: str, port: int) -> ThreadingHTTPServer:
    server = _Server(host, port, settings)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


def source_from_path(path: str) -> str | None:
    if path.rstrip("/") in {"/webhook/github", "/github"}:
        return "github"
    if path.rstrip("/") in {"/webhook/ci", "/ci"}:
        return "ci"
    if path.rstrip("/") in {"/webhook/jira", "/jira"}:
        return "jira"
    if path.rstrip("/") in {"/webhook/linear", "/linear"}:
        return "linear"
    return None


def valid_hmac(
    secret: str | None,
    body: bytes,
    supplied: str,
    *,
    prefixed: bool = False,
    allow_plain: bool = False,
) -> bool:
    if not secret:
        return False
    digest = hmac.new(secret.encode(), body, "sha256").hexdigest()
    if prefixed or supplied.startswith("sha256="):
        return hmac.compare_digest(supplied, f"sha256={digest}")
    if allow_plain:
        return hmac.compare_digest(supplied, secret)
    return hmac.compare_digest(supplied, digest)


class _Server(ThreadingHTTPServer):
    def __init__(self, host: str, port: int, settings: Settings) -> None:
        self.settings = settings
        self.deps: TickDeps | None = None
        super().__init__((host, port), _Handler)


class _Handler(BaseHTTPRequestHandler):
    def do_POST(self) -> None:
        server = self.server
        assert isinstance(server, _Server)
        source = source_from_path(self.path)
        if source is None:
            self.send_error(404, "unknown source")
            return

        secret = {
            "github": server.settings.github_webhook_secret,
            "ci": server.settings.ci_webhook_secret,
            "jira": server.settings.jira_webhook_secret,
            "linear": server.settings.linear_webhook_secret,
        }[source]
        if not secret:
            self.send_error(503, "webhook secret not configured")
            return

        raw_length = self.headers.get("Content-Length")
        if raw_length is None:
            self.send_error(411, "content length required")
            return
        try:
            length = int(raw_length)
        except ValueError:
            self.send_error(400, "invalid content length")
            return
        if length < 0:
            self.send_error(400, "invalid content length")
            return
        if length > server.settings.webhook_max_body_bytes:
            self.send_error(413, "request body too large")
            return
        body = self.rfile.read(length)
        if len(body) != length:
            self.send_error(400, "incomplete request body")
            return

        if source in {"github", "ci"} and not valid_hmac(
            secret,
            body,
            self.headers.get("X-Hub-Signature-256") or "",
            prefixed=True,
        ):
            self.send_error(401, "bad signature")
            return
        if source == "jira" and not valid_hmac(
            secret,
            body,
            str(
                self.headers.get("X-Hub-Signature-256")
                or self.headers.get("X-Webhook-Secret")
                or ""
            ),
            allow_plain=True,
        ):
            self.send_error(401, "bad signature")
            return
        if source == "linear" and not valid_hmac(
            secret,
            body,
            str(
                self.headers.get("Linear-Signature")
                or self.headers.get("X-Hub-Signature-256")
                or ""
            ),
        ):
            self.send_error(401, "bad signature")
            return
        event = self.headers.get("X-GitHub-Event")
        if source == "github" and event:
            wrapped = json.dumps({"event": event, "payload": json.loads(body)}).encode()
        else:
            wrapped = body
        if server.deps is None:
            server.deps = build_deps(server.settings)
        ident = server.deps.store.enqueue_delivery(source, wrapped)
        self.send_response(202)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(json.dumps({"id": ident}).encode())

    def log_message(self, fmt: str, *args: Any) -> None:
        log.info(fmt, *args)
