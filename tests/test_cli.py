"""CLI smoke tests for tick, receive, replay, and label."""

from __future__ import annotations

import os
import signal
import subprocess
import sys
import time
from contextlib import closing
from pathlib import Path

from typer.testing import CliRunner

from tests.conftest import make_obs
from vermittlung.cli import app
from vermittlung.models import ClassificationDraft, EffectDraft, EffectKind, Kind
from vermittlung.store import Store

runner = CliRunner()


def test_tick_and_receive(tmp_path: Path, monkeypatch) -> None:
    db = tmp_path / "bus.db"
    monkeypatch.setenv("VERMITTLUNG_DATABASE", str(db))
    monkeypatch.setenv("VERMITTLUNG_ESCALATION_PATH", str(tmp_path / "esc.jsonl"))
    monkeypatch.setenv("VERMITTLUNG_GITHUB_REPOS", "")
    result = runner.invoke(app, ["tick"])
    assert result.exit_code == 0
    assert "ingested" in result.stdout

    result = runner.invoke(
        app,
        ["receive", "--source", "github"],
        input='{"event":"issue_comment","payload":{}}',
    )
    assert result.exit_code == 0
    assert "queued delivery" in result.stdout


def test_label_and_replay(tmp_path: Path, monkeypatch) -> None:
    db = tmp_path / "bus.db"
    monkeypatch.setenv("VERMITTLUNG_DATABASE", str(db))
    monkeypatch.setenv("VERMITTLUNG_ESCALATION_PATH", str(tmp_path / "esc.jsonl"))
    store = Store(db)
    store.ingest(
        [make_obs(external_id="c", case_key="pr:1", has_prose=True)],
        source="github",
        new_cursor=None,
    )
    item = store.select_dirty(limit=1)[0]
    written = store.write_triage(
        item.case.id,
        ClassificationDraft(
            kind=Kind.UNCLEAR,
            subject=None,
            reasoning="?",
            classifier_version="t",
            served_by="t",
            assembled_input='{"case_key":"pr:1","observations":[],"source":"github","subject":null,"watermark":1}',
            watermark=item.watermark,
        ),
        [],
    )
    missing = runner.invoke(app, ["label", "999", "--kind", "question", "--origin", "human"])
    assert missing.exit_code == 1
    labelled = runner.invoke(
        app, ["label", str(written.id), "--kind", "question", "--origin", "human"]
    )
    assert labelled.exit_code == 0
    assert runner.invoke(app, ["replay"]).exit_code == 0
    audited = runner.invoke(app, ["audit-gate"])
    assert audited.exit_code == 0
    assert "compared:" in audited.stdout


def test_resolve_records_only_escalation_outcomes(tmp_path: Path, monkeypatch) -> None:
    db = tmp_path / "bus.db"
    monkeypatch.setenv("VERMITTLUNG_DATABASE", str(db))
    monkeypatch.setenv("VERMITTLUNG_ESCALATION_PATH", str(tmp_path / "esc.jsonl"))
    store = Store(db)
    store.ingest(
        [make_obs(external_id="c", case_key="pr:1", has_prose=True)],
        source="github",
        new_cursor=None,
    )
    item = store.select_dirty(limit=1)[0]
    draft = ClassificationDraft(
        kind=Kind.UNCLEAR,
        subject=None,
        reasoning="?",
        classifier_version="t",
        served_by="t",
        assembled_input="{}",
        watermark=item.watermark,
    )
    not_escalated = store.write_triage(item.case.id, draft, [])
    escalated = store.write_triage(
        item.case.id,
        draft,
        [EffectDraft(kind=EffectKind.ESCALATE, payload={}, target="case:1")],
    )

    rejected = runner.invoke(app, ["resolve", str(not_escalated.id), "--kind", "question"])
    assert rejected.exit_code == 1
    assert "has no escalation" in rejected.stderr

    resolved = runner.invoke(app, ["resolve", str(escalated.id), "--kind", "question"])
    assert resolved.exit_code == 0
    assert f"resolved escalation {escalated.id} as question" in resolved.stdout

    with closing(store.connect()) as conn:
        labels = conn.execute(
            "select classification_id, kind, origin, vocabulary from labels order by rowid"
        ).fetchall()
    assert [tuple(row) for row in labels] == [
        (escalated.id, "question", "escalation_outcome", "v1")
    ]


def test_help() -> None:
    result = runner.invoke(app, [])
    assert result.exit_code == 0
    assert "tick" in result.stdout


def test_serve_terminates_cleanly_on_sigterm(tmp_path: Path) -> None:
    database = tmp_path / "serve.db"
    environment = os.environ | {
        "PYTHONPATH": "src",
        "VERMITTLUNG_DATABASE": str(database),
        "VERMITTLUNG_ESCALATION_PATH": str(tmp_path / "escalations.jsonl"),
        "VERMITTLUNG_GITHUB_REPOS": "",
        "VERMITTLUNG_TICK_INTERVAL_SECONDS": "60",
    }
    process = subprocess.Popen(
        [sys.executable, "-c", "from vermittlung.cli import app; app()", "serve"],
        cwd=Path(__file__).parents[1],
        env=environment,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        deadline = time.monotonic() + 5
        while not database.exists() and process.poll() is None and time.monotonic() < deadline:
            time.sleep(0.01)
        assert database.exists(), process.communicate(timeout=1)

        process.send_signal(signal.SIGTERM)
        stdout, stderr = process.communicate(timeout=2)
    finally:
        if process.poll() is None:
            process.kill()
            process.wait()

    assert process.returncode == 0, (stdout, stderr)
