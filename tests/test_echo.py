"""Echo suppression: marker, external_ref, actors. Echoes do not dirty (ADR-0005)."""

from __future__ import annotations

import json
import sqlite3

from tests.conftest import FakeAdapter, FixedClassifier, make_deps, make_obs
from vermittlung.adapters.github import GitHubAdapter
from vermittlung.assemble import assemble
from vermittlung.db import init_schema
from vermittlung.echo import comment_marker, marked_body
from vermittlung.models import (
    ClassificationDraft,
    EffectDraft,
    EffectKind,
    Kind,
)
from vermittlung.store import Store
from vermittlung.tick import run_tick


def test_marker_marks_incoming_echo() -> None:
    body = marked_body("thanks", "abc")
    payload = {
        "action": "created",
        "comment": {
            "id": 11,
            "body": body,
            "user": {"login": "bot"},
            "created_at": "2026-08-14T00:00:00Z",
            "updated_at": "2026-08-14T00:00:00Z",
            "issue_url": "https://api.github.com/repos/o/r/issues/4",
        },
        "issue": {
            "number": 4,
            "title": "x",
            "body": "",
            "pull_request": {"url": "https://api.github.com/repos/o/r/pulls/4"},
        },
        "repository": {"full_name": "o/r"},
    }
    adapter = GitHubAdapter(token=None, repos=[])
    items = adapter.receive(json.dumps({"event": "issue_comment", "payload": payload}).encode())
    assert items[0].echo is True
    assert comment_marker("abc") in json.loads(items[0].payload)["body"]


def test_echo_actor_marks_sync_writes() -> None:
    payload = {
        "action": "created",
        "comment": {
            "id": 12,
            "body": "status synced",
            "user": {"login": "rohrpost-sync"},
            "created_at": "2026-08-14T00:00:00Z",
            "updated_at": "2026-08-14T00:00:00Z",
            "issue_url": "https://api.github.com/repos/o/r/issues/4",
        },
        "issue": {"number": 4, "title": "x", "body": ""},
        "repository": {"full_name": "o/r"},
    }
    sync = GitHubAdapter(token=None, repos=[], echo_actors=["Rohrpost-Sync"])
    items = sync.receive(json.dumps({"event": "issue_comment", "payload": payload}).encode())
    assert items[0].echo is True
    other = GitHubAdapter(token=None, repos=[], echo_actors=["Rohrpost-Sync"])
    payload["comment"]["user"] = {"login": "ada"}
    payload["comment"]["id"] = 13
    human = other.receive(json.dumps({"event": "issue_comment", "payload": payload}).encode())
    assert human[0].echo is False


def test_echo_does_not_dirty(store: Store) -> None:
    store.ingest(
        [make_obs(external_id="c:1", case_key="pr:1", echo=True, has_prose=True)],
        source="github",
        new_cursor=None,
    )
    assert store.select_dirty(limit=10) == []
    rows = store.observations_upto(1, 99)
    assert len(rows) == 1
    assert rows[0].echo is True


def test_external_ref_match_marks_echo(store: Store) -> None:
    store.ingest(
        [make_obs(external_id="seed", case_key="pr:1", has_prose=True)],
        source="github",
        new_cursor=None,
    )
    item = store.select_dirty(limit=1)[0]
    written = store.write_triage(
        item.case.id,
        ClassificationDraft(
            kind=Kind.NOISE,
            subject=None,
            reasoning="n",
            classifier_version="t",
            served_by="t",
            assembled_input="{}",
            watermark=item.watermark,
        ),
        [
            EffectDraft(
                kind=EffectKind.POST_BACK,
                payload={"source": "github"},
                target="t",
            )
        ],
    )
    pending = store.pending_effects()
    assert pending[0].classification_id == written.id
    store.mark_effect_done(pending[0].id, "issue_comment:99")
    store.ingest(
        [make_obs(external_id="issue_comment:99", case_key="pr:1", has_prose=True)],
        source="github",
        new_cursor=None,
    )
    assert store.select_dirty(limit=10) == []
    rows = store.observations_upto(item.case.id, 99)
    echoes = [row for row in rows if row.external_id == "issue_comment:99"]
    assert echoes[0].echo is True


def test_later_real_observation_dirties_and_assembly_keeps_echo(store: Store) -> None:
    store.ingest(
        [make_obs(external_id="human-1", case_key="pr:1", has_prose=True)],
        source="github",
        new_cursor=None,
    )
    first = store.select_dirty(limit=1)[0]
    store.write_triage(
        first.case.id,
        ClassificationDraft(
            kind=Kind.NOISE,
            subject=None,
            reasoning="n",
            classifier_version="t",
            served_by="t",
            assembled_input="{}",
            watermark=first.watermark,
        ),
        [],
    )
    store.ingest(
        [make_obs(external_id="echo", case_key="pr:1", has_prose=True, echo=True)],
        source="github",
        new_cursor=None,
    )
    assert store.select_dirty(limit=10) == []
    store.ingest(
        [make_obs(external_id="human-2", case_key="pr:1", has_prose=True)],
        source="github",
        new_cursor=None,
    )
    dirty = store.select_dirty(limit=10)
    assert len(dirty) == 1
    observations = store.observations_upto(dirty[0].case.id, dirty[0].watermark)
    assembled = assemble(dirty[0].case, dirty[0].watermark, observations)
    echoes = [rec for rec in assembled.observations if rec["echo"]]
    assert len(echoes) == 1
    assert echoes[0]["external_id"] == "echo"


def test_echo_alone_does_not_classify(store: Store, settings) -> None:
    adapter = FakeAdapter(
        "github",
        polled=[make_obs(external_id="own", case_key="pr:9", has_prose=True, echo=True)],
    )
    classifier = FixedClassifier(kind=Kind.QUESTION)
    deps = make_deps(store, settings, adapter=adapter, classifier=classifier)
    result = run_tick(deps)
    assert result.classified == 0
    assert classifier.calls == []
    assert list(store.iter_classifications()) == []


def test_init_schema_adds_echo_column(tmp_path) -> None:
    path = tmp_path / "old.db"
    conn = sqlite3.connect(path)
    conn.executescript(
        """
        create table observations (
          id integer primary key,
          case_id integer not null,
          source text not null,
          external_id text not null,
          payload text not null,
          has_prose integer not null,
          observed_at text not null,
          ingested_at text not null,
          unique (source, external_id)
        );
        """
    )
    init_schema(conn)
    columns = {row[1] for row in conn.execute("PRAGMA table_info(observations)")}
    conn.close()
    assert "echo" in columns
