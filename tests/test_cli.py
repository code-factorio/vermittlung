"""CLI smoke tests for tick, receive, replay, and label."""

from __future__ import annotations

from pathlib import Path

from vermittlung.cli import main
from vermittlung.models import ClassificationDraft, Kind
from vermittlung.store import Store

from tests.conftest import make_obs


def test_tick_and_receive(tmp_path: Path, monkeypatch, capsys) -> None:
    db = tmp_path / "bus.db"
    monkeypatch.setenv("VERMITTLUNG_DATABASE", str(db))
    monkeypatch.setenv("VERMITTLUNG_ESCALATION_PATH", str(tmp_path / "esc.jsonl"))
    monkeypatch.setenv("VERMITTLUNG_GITHUB_REPOS", "")
    assert main(["tick"]) == 0
    out = capsys.readouterr().out
    assert "ingested" in out

    monkeypatch.setattr(
        "sys.stdin.buffer",
        type("B", (), {"read": staticmethod(lambda: b'{"event":"issue_comment","payload":{}}')})(),
    )
    assert main(["receive", "--source", "github"]) == 0
    assert "queued delivery" in capsys.readouterr().out


def test_label_and_replay(tmp_path: Path, monkeypatch, capsys) -> None:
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
    assert main(["label", str(written.id), "--kind", "question", "--origin", "human"]) == 0
    assert main(["replay"]) == 0
    assert main(["audit-gate"]) == 0
    out = capsys.readouterr().out
    assert "compared:" in out


def test_help(capsys) -> None:
    assert main([]) == 0
    assert "tick" in capsys.readouterr().out
