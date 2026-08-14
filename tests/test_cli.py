"""CLI smoke tests for tick, receive, replay, and label."""

from __future__ import annotations

import hmac
from pathlib import Path

from typer.testing import CliRunner

from tests.conftest import make_obs
from vermittlung.cli import _source_from_path, _valid_hmac, app
from vermittlung.models import ClassificationDraft, Kind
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


def test_help() -> None:
    result = runner.invoke(app, [])
    assert result.exit_code == 0
    assert "tick" in result.stdout


def test_webhook_paths() -> None:
    assert _source_from_path("/webhook/github") == "github"
    assert _source_from_path("/jira") == "jira"
    assert _source_from_path("/webhook/linear") == "linear"
    assert _source_from_path("/nope") is None


def test_hmac_helper() -> None:
    body = b'{"type":"Comment"}'
    digest = hmac.new(b"s3cret", body, "sha256").hexdigest()
    assert _valid_hmac(None, body, "anything")
    assert _valid_hmac("s3cret", body, digest)
    assert _valid_hmac("s3cret", body, f"sha256={digest}")
    assert _valid_hmac("s3cret", body, f"sha256={digest}", prefixed=True)
    assert not _valid_hmac("s3cret", body, digest, prefixed=True)
    assert _valid_hmac("s3cret", body, "s3cret", allow_plain=True)
    assert not _valid_hmac("s3cret", body, "nope")
