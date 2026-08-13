"""RFC 3339 UTC timestamps, millisecond precision.

Matches Rohrpost's clock so ticket events and bus rows can be compared without
a conversion step.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from datetime import UTC, datetime

Clock = Callable[[], str]

_last_ms: int = 0


def now_ts() -> str:
    """RFC 3339 UTC timestamp, millisecond precision, strictly increasing."""
    global _last_ms
    ms = time.time_ns() // 1_000_000
    if ms <= _last_ms:
        ms = _last_ms + 1
    _last_ms = ms
    return (
        datetime.fromtimestamp(ms / 1000, tz=UTC)
        .isoformat(timespec="milliseconds")
        .replace("+00:00", "Z")
    )
