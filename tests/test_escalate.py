"""Escalation channel idempotency and recovery."""

from __future__ import annotations

import json

from vermittlung.escalate import FileEscalator


def test_restart_dedupes_retries_but_not_new_escalations(tmp_path, clock) -> None:
    path = tmp_path / "escalations.jsonl"
    first = FileEscalator(path, clock=clock)

    first_ref = first.send({"reason": "unclear"}, dedupe_key="classification:1")
    retry_ref = FileEscalator(path, clock=clock).send(
        {"reason": "unclear"}, dedupe_key="classification:1"
    )
    second_ref = FileEscalator(path, clock=clock).send(
        {"reason": "unclear"}, dedupe_key="classification:2"
    )

    records = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
    assert retry_ref == first_ref
    assert second_ref != first_ref
    assert [record["dedupe_key"] for record in records] == [
        "classification:1",
        "classification:2",
    ]


def test_truncated_tail_does_not_hide_or_corrupt_new_escalation(tmp_path, clock) -> None:
    path = tmp_path / "escalations.jsonl"
    path.write_bytes(
        b'{"dedupe_key":"classification:1","external_ref":"file:first"}\n{"dedupe_key":"truncated'
    )

    old_ref = FileEscalator(path, clock=clock).send(
        {"reason": "retry"}, dedupe_key="classification:1"
    )
    new_ref = FileEscalator(path, clock=clock).send(
        {"reason": "new"}, dedupe_key="classification:2"
    )

    lines = path.read_text(encoding="utf-8").splitlines()
    assert old_ref == "file:first"
    assert json.loads(lines[-1])["external_ref"] == new_ref
    assert len(lines) == 3
