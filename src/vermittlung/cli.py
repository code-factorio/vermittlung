"""The ``bus`` command. argparse adapter over the tick, receive, replay, and label seams."""

from __future__ import annotations

import argparse
import hmac
import json
import logging
import sys
import time
from collections.abc import Sequence
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

from vermittlung import __version__
from vermittlung.classify import build_classifier
from vermittlung.config import Settings, load_settings
from vermittlung.corpus import audit_gate, replay, report_lines
from vermittlung.models import Kind, LabelOrigin
from vermittlung.tick import TickDeps, build_deps, run_tick

log = logging.getLogger(__name__)


def main(argv: Sequence[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)
    logging.basicConfig(
        level=logging.DEBUG if getattr(args, "verbose", False) else logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    if args.command is None:
        parser.print_help()
        return 0
    settings = load_settings()
    handlers = {
        "tick": lambda: cmd_tick(settings),
        "serve": lambda: cmd_serve(settings, listen=args.listen),
        "receive": lambda: cmd_receive(settings, source=args.source),
        "replay": lambda: cmd_replay(settings),
        "audit-gate": lambda: cmd_audit_gate(settings),
        "label": lambda: cmd_label(
            settings,
            classification_id=args.classification_id,
            kind=args.kind,
            origin=args.origin,
            vocabulary=args.vocabulary,
        ),
    }
    return handlers[args.command]()


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="bus",
        description="Vermittlung — the bus. Watches sources, judges cases, fires effects.",
    )
    parser.add_argument("--version", action="version", version=f"vermittlung {__version__}")
    parser.add_argument("-v", "--verbose", action="store_true")
    sub = parser.add_subparsers(dest="command", metavar="<command>")

    sub.add_parser("tick", help="one complete pass: ingest, classify dirty, execute")

    serve = sub.add_parser("serve", help="run ticks on an interval; optionally listen for webhooks")
    serve.add_argument(
        "--listen",
        default=None,
        help="bind host:port for webhook deliveries (e.g. 127.0.0.1:8080)",
    )

    receive = sub.add_parser("receive", help="enqueue a webhook delivery from stdin")
    receive.add_argument("--source", required=True, help="adapter name (github, ci, jira, linear)")

    sub.add_parser("replay", help="replay stored assembled inputs through the current classifier")
    sub.add_parser("audit-gate", help="replay gated fact rows through the classifier")

    label = sub.add_parser("label", help="attach a corpus label to a classification")
    label.add_argument("classification_id", type=int)
    label.add_argument("--kind", required=True, choices=[k.value for k in Kind])
    label.add_argument(
        "--origin",
        required=True,
        choices=[o.value for o in LabelOrigin],
    )
    label.add_argument("--vocabulary", default="v1")
    return parser


def cmd_tick(settings: Settings) -> int:
    deps = build_deps(settings)
    result = run_tick(deps)
    print(f"ingested {result.ingested}  classified {result.classified}  executed {result.executed}")
    return 0


def cmd_serve(settings: Settings, *, listen: str | None) -> int:
    server: ThreadingHTTPServer | None = None
    if listen:
        host, _, port = listen.partition(":")
        server = _webhook_server(settings, host or "127.0.0.1", int(port or "8080"))
        log.info("listening for webhooks on %s:%s", host or "127.0.0.1", port or "8080")
    try:
        while True:
            try:
                deps = build_deps(settings)
                result = run_tick(deps)
                log.info(
                    "tick ingested=%s classified=%s executed=%s",
                    result.ingested,
                    result.classified,
                    result.executed,
                )
            except Exception:
                log.exception("tick failed")
            time.sleep(settings.tick_interval_seconds)
    except KeyboardInterrupt:
        return 0
    finally:
        if server is not None:
            server.shutdown()


def cmd_receive(settings: Settings, *, source: str) -> int:
    payload = sys.stdin.buffer.read()
    if not payload:
        print("bus: empty delivery", file=sys.stderr)
        return 1
    deps = build_deps(settings)
    ident = deps.store.enqueue_delivery(source, payload)
    print(f"queued delivery {ident} for {source}")
    return 0


def cmd_replay(settings: Settings) -> int:
    deps = build_deps(settings)
    classifier = build_classifier(
        api_key=settings.openai_api_key,
        model=settings.classifier_model,
        base_url=settings.classifier_base_url,
    )
    report = replay(deps.store, classifier)
    print("\n".join(report_lines(report)))
    return 0


def cmd_audit_gate(settings: Settings) -> int:
    deps = build_deps(settings)
    classifier = build_classifier(
        api_key=settings.openai_api_key,
        model=settings.classifier_model,
        base_url=settings.classifier_base_url,
    )
    report = audit_gate(deps.store, classifier)
    print("\n".join(report_lines(report)))
    return 0


def cmd_label(
    settings: Settings,
    *,
    classification_id: int,
    kind: str,
    origin: str,
    vocabulary: str,
) -> int:
    deps = build_deps(settings)
    row = deps.store.get_classification(classification_id)
    if row is None:
        print(f"bus: no classification {classification_id}", file=sys.stderr)
        return 1
    deps.store.add_label(
        classification_id,
        Kind(kind),
        LabelOrigin(origin),
        vocabulary=vocabulary,
    )
    print(f"labelled {classification_id} {kind} ({origin})")
    return 0


def _webhook_server(settings: Settings, host: str, port: int) -> ThreadingHTTPServer:
    deps_holder: dict[str, TickDeps] = {}

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            length = int(self.headers.get("Content-Length") or 0)
            body = self.rfile.read(length)
            source = _source_from_path(self.path)
            if source is None:
                self.send_error(404, "unknown source")
                return
            if source == "github" and not _valid_github_sig(settings, self.headers, body):
                self.send_error(401, "bad signature")
                return
            if source == "jira" and not _valid_shared_secret(
                settings.jira_webhook_secret, self.headers, body
            ):
                self.send_error(401, "bad signature")
                return
            if source == "linear" and not _valid_linear_sig(settings, self.headers, body):
                self.send_error(401, "bad signature")
                return
            event = self.headers.get("X-GitHub-Event")
            if source == "github" and event:
                wrapped = json.dumps({"event": event, "payload": json.loads(body)}).encode()
            else:
                wrapped = body
            if "deps" not in deps_holder:
                deps_holder["deps"] = build_deps(settings)
            ident = deps_holder["deps"].store.enqueue_delivery(source, wrapped)
            self.send_response(202)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(json.dumps({"id": ident}).encode())

        def log_message(self, fmt: str, *args: Any) -> None:
            log.info(fmt, *args)

    server = ThreadingHTTPServer((host, port), Handler)
    import threading

    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server


def _source_from_path(path: str) -> str | None:
    if path.rstrip("/") in {"/webhook/github", "/github"}:
        return "github"
    if path.rstrip("/") in {"/webhook/ci", "/ci"}:
        return "ci"
    if path.rstrip("/") in {"/webhook/jira", "/jira"}:
        return "jira"
    if path.rstrip("/") in {"/webhook/linear", "/linear"}:
        return "linear"
    return None


def _valid_github_sig(settings: Settings, headers: Any, body: bytes) -> bool:
    secret = settings.github_webhook_secret
    if not secret:
        return True
    supplied = headers.get("X-Hub-Signature-256") or ""
    digest = hmac.new(secret.encode(), body, "sha256").hexdigest()
    expected = f"sha256={digest}"
    return hmac.compare_digest(supplied, expected)


def _valid_shared_secret(secret: str | None, headers: Any, body: bytes) -> bool:
    if not secret:
        return True
    supplied = str(headers.get("X-Hub-Signature-256") or headers.get("X-Webhook-Secret") or "")
    if supplied.startswith("sha256="):
        digest = hmac.new(secret.encode(), body, "sha256").hexdigest()
        return hmac.compare_digest(supplied, f"sha256={digest}")
    return hmac.compare_digest(supplied, secret)


def _valid_linear_sig(settings: Settings, headers: Any, body: bytes) -> bool:
    secret = settings.linear_webhook_secret
    if not secret:
        return True
    supplied = str(headers.get("Linear-Signature") or headers.get("X-Hub-Signature-256") or "")
    digest = hmac.new(secret.encode(), body, "sha256").hexdigest()
    if supplied.startswith("sha256="):
        return hmac.compare_digest(supplied, f"sha256={digest}")
    return hmac.compare_digest(supplied, digest)
