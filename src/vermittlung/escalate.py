"""Escalation sink. Channel is a JSONL file; resolution is an open question."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from vermittlung.clock import Clock, now_ts


class FileEscalator:
    """Append one JSON object per escalation. Idempotent enough for a human eye."""

    def __init__(self, path: Path, *, clock: Clock = now_ts) -> None:
        self.path = path
        self.clock = clock

    def send(self, payload: dict[str, Any]) -> str:
        record = {**payload, "escalated_at": self.clock()}
        line = json.dumps(record, ensure_ascii=False, sort_keys=True)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.path.open("a", encoding="utf-8") as handle:
            handle.write(line + "\n")
        return f"file:{self.path}"
