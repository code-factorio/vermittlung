"""Adapter protocol. Watching and acting stay in one component."""

from __future__ import annotations

from typing import Protocol

from vermittlung.models import Effect, IncomingObservation


class Adapter(Protocol):
    name: str

    def poll(self, cursor: str | None) -> tuple[list[IncomingObservation], str]: ...
    def receive(self, delivery: bytes) -> list[IncomingObservation]: ...
    def post(self, effect: Effect) -> str: ...
