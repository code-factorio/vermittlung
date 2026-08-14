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
        return True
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
        length = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(length)
        source = source_from_path(self.path)
        if source is None:
            self.send_error(404, "unknown source")
            return
        if source == "github" and not valid_hmac(
            server.settings.github_webhook_secret,
            body,
            self.headers.get("X-Hub-Signature-256") or "",
            prefixed=True,
        ):
            self.send_error(401, "bad signature")
            return
        if source == "jira" and not valid_hmac(
            server.settings.jira_webhook_secret,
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
            server.settings.linear_webhook_secret,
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
