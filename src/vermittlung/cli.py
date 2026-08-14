"""The ``bus`` command. Typer adapter over the bus's operator seams."""

from __future__ import annotations

import logging
import signal
import sys
import threading
from http.server import ThreadingHTTPServer
from types import FrameType
from typing import Annotated, Any

import typer

from vermittlung import __version__
from vermittlung.config import Settings, load_settings
from vermittlung.corpus import audit_gate as run_audit_gate
from vermittlung.corpus import replay as run_replay
from vermittlung.corpus import report_lines
from vermittlung.models import EffectKind, Kind, LabelOrigin
from vermittlung.tick import build_deps, run_tick
from vermittlung.webhook import start_server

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


@app.command()
def resolve(
    classification_id: int,
    kind: Annotated[Kind, typer.Option()],
    vocabulary: Annotated[str, typer.Option()] = "v1",
) -> None:
    """Record the structured outcome of an escalation."""
    _fail(
        cmd_resolve(
            load_settings(),
            classification_id=classification_id,
            kind=kind,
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
    stopped = threading.Event()

    def stop(_signum: int, _frame: FrameType | None) -> None:
        stopped.set()

    previous_sigterm = signal.signal(signal.SIGTERM, stop)
    server: ThreadingHTTPServer | None = None
    try:
        if listen:
            host, _, port = listen.partition(":")
            server = start_server(settings, host or "127.0.0.1", int(port or "8080"))
            log.info("listening for webhooks on %s:%s", host or "127.0.0.1", port or "8080")
        while not stopped.is_set():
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
            stopped.wait(settings.tick_interval_seconds)
    except KeyboardInterrupt:
        return 0
    finally:
        if server is not None:
            server.shutdown()
            server.server_close()
        signal.signal(signal.SIGTERM, previous_sigterm)
    return 0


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


def cmd_resolve(
    settings: Settings,
    *,
    classification_id: int,
    kind: Kind,
    vocabulary: str,
) -> int:
    """Capture a human resolution only at the existing escalation boundary."""
    deps = build_deps(settings)
    row = deps.store.get_classification(classification_id)
    if row is None:
        print(f"bus: no classification {classification_id}", file=sys.stderr)
        return 1
    if not deps.store.has_effect(classification_id, EffectKind.ESCALATE):
        print(f"bus: classification {classification_id} has no escalation", file=sys.stderr)
        return 1
    deps.store.add_label(
        classification_id,
        kind,
        LabelOrigin.ESCALATION_OUTCOME,
        vocabulary=vocabulary,
    )
    print(f"resolved escalation {classification_id} as {kind}")
    return 0


def _fail(code: int) -> None:
    if code:
        raise typer.Exit(code)


def _print_report(settings: Settings, run: Any) -> None:
    deps = build_deps(settings)
    print("\n".join(report_lines(run(deps.store, deps.classifier))))
