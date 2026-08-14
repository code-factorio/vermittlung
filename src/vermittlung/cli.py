"""The ``bus`` command. Typer adapter over the tick, receive, replay, and label seams."""

from __future__ import annotations

import hmac
import json
import logging
import sys
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Annotated, Any

import typer

from vermittlung import __version__
from vermittlung.config import Settings, load_settings
from vermittlung.corpus import audit_gate as run_audit_gate
from vermittlung.corpus import replay as run_replay
from vermittlung.corpus import report_lines
from vermittlung.models import Kind, LabelOrigin
from vermittlung.tick import TickDeps, build_deps, run_tick

log = logging.getLogger(__name__)

app = typer.Typer(
    name="bus",
    help="Vermittlung — the bus. Watches sources, judges cases, fires effects.",
    add_completion=False,
    pretty_exceptions_enable=False,
)


def _version_callback(value: bool) -> None:
    if value:
        typer.echo(f"vermittlung {__version__}")
        raise typer.Exit()


@app.callback(invoke_without_command=True)
def _root(
    ctx: typer.Context,
    verbose: Annotated[bool, typer.Option("-v", "--verbose")] = False,
    _version: Annotated[
        bool,
        typer.Option("--version", callback=_version_callback, is_eager=True),
    ] = False,
) -> None:
    logging.basicConfig(
        level=logging.DEBUG if verbose else logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    if ctx.invoked_subcommand is None:
        typer.echo(ctx.get_help())
        raise typer.Exit()


@app.command()
def tick() -> None:
    """One complete pass: ingest, classify dirty, execute."""
    cmd_tick(load_settings())


@app.command()
def serve(
    listen: Annotated[
        str | None,
        typer.Option(help="bind host:port for webhook deliveries (e.g. 127.0.0.1:8080)"),
    ] = None,
) -> None:
    """Run ticks on an interval; optionally listen for webhooks."""
    cmd_serve(load_settings(), listen=listen)


@app.command()
def receive(
    source: Annotated[
        str,
        typer.Option(help="adapter name (github, ci, jira, linear)"),
    ],
) -> None:
    """Enqueue a webhook delivery from stdin."""
    _fail(cmd_receive(load_settings(), source=source))


@app.command()
def replay() -> None:
    """Replay stored assembled inputs through the current classifier."""
    _print_report(load_settings(), run_replay)


@app.command("audit-gate")
def audit_gate() -> None:
    """Replay gated fact rows through the classifier."""
    _print_report(load_settings(), run_audit_gate)


@app.command()
def label(
    classification_id: int,
    kind: Annotated[Kind, typer.Option()],
    origin: Annotated[LabelOrigin, typer.Option()],
    vocabulary: Annotated[str, typer.Option()] = "v1",
) -> None:
    """Attach a corpus label to a classification."""
    _fail(
        cmd_label(
            load_settings(),
            classification_id=classification_id,
            kind=kind,
            origin=origin,
            vocabulary=vocabulary,
        )
    )


def main() -> None:
    app()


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


def cmd_label(
    settings: Settings,
    *,
    classification_id: int,
    kind: Kind,
    origin: LabelOrigin,
    vocabulary: str,
) -> int:
    deps = build_deps(settings)
    row = deps.store.get_classification(classification_id)
    if row is None:
        print(f"bus: no classification {classification_id}", file=sys.stderr)
        return 1
    deps.store.add_label(
        classification_id,
        kind,
        origin,
        vocabulary=vocabulary,
    )
    print(f"labelled {classification_id} {kind} ({origin})")
    return 0


def _fail(code: int) -> None:
    if code:
        raise typer.Exit(code)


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
            if source == "github" and not _valid_hmac(
                settings.github_webhook_secret,
                body,
                self.headers.get("X-Hub-Signature-256") or "",
                prefixed=True,
            ):
                self.send_error(401, "bad signature")
                return
            if source == "jira" and not _valid_hmac(
                settings.jira_webhook_secret,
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
            if source == "linear" and not _valid_hmac(
                settings.linear_webhook_secret,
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


def _print_report(settings: Settings, run: Any) -> None:
    deps = build_deps(settings)
    print("\n".join(report_lines(run(deps.store, deps.classifier))))


def _valid_hmac(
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
