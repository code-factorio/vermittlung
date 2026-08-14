"""Escalation sink. Channel is a durable, idempotent JSONL file."""

from __future__ import annotations

import hashlib
import json
import os
from collections.abc import Iterator
from pathlib import Path
from typing import Any, BinaryIO

from vermittlung.clock import Clock, now_ts


class FileEscalator:
    """Append one JSON object per escalation, deduplicated by delivery key."""

    def __init__(self, path: Path, *, clock: Clock = now_ts) -> None:
        self.path = path
        self.clock = clock

    def send(self, payload: dict[str, Any], *, dedupe_key: str) -> str:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.path.open("a+b") as handle:
            for record in _records(handle):
                if record.get("dedupe_key") == dedupe_key:
                    existing_ref = record.get("external_ref")
                    if isinstance(existing_ref, str):
                        return existing_ref
                    return _external_ref(self.path, dedupe_key)

            external_ref = _external_ref(self.path, dedupe_key)
            record = {
                **payload,
                "dedupe_key": dedupe_key,
                "escalated_at": self.clock(),
                "external_ref": external_ref,
            }
            encoded = json.dumps(record, ensure_ascii=False, sort_keys=True).encode("utf-8")
            handle.seek(0, os.SEEK_END)
            end = handle.tell()
            prefix = b""
            if end:
                handle.seek(-1, os.SEEK_END)
                if handle.read(1) != b"\n":
                    prefix = b"\n"
            handle.seek(0, os.SEEK_END)
            handle.write(prefix + encoded + b"\n")
            handle.flush()
            os.fsync(handle.fileno())
            return external_ref


def _records(handle: BinaryIO) -> Iterator[dict[str, Any]]:
    handle.seek(0)
    for line in handle:
        try:
            record = json.loads(line)
        except json.JSONDecodeError, UnicodeDecodeError:
            continue
        if isinstance(record, dict):
            yield record


def _external_ref(path: Path, dedupe_key: str) -> str:
    digest = hashlib.sha256(dedupe_key.encode()).hexdigest()
    return f"file:{path}#{digest}"
