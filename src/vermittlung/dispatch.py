"""Runner and planner dispatch. Launch the process; do not wait."""

from __future__ import annotations

import shlex
import subprocess
from typing import Protocol

from vermittlung.exceptions import PermanentEffectError
from vermittlung.models import TicketView
from vermittlung.rohrpost import RohrpostClient


class Dispatcher(Protocol):
    def runner(self, ticket_id: str) -> str: ...
    def planner(self, payload: dict[str, object]) -> str: ...


class ProcessDispatcher:
    """Start runner/planner as processes. Outcomes arrive later as observations."""

    def __init__(
        self,
        *,
        runner_cmd: str,
        planner_cmd: str,
        rohrpost: RohrpostClient | None = None,
    ) -> None:
        self.runner_cmd = runner_cmd
        self.planner_cmd = planner_cmd
        self.rohrpost = rohrpost

    def runner(self, ticket_id: str) -> str:
        if self.rohrpost is not None:
            ticket = _show(self.rohrpost, ticket_id)
            if ticket is not None and ticket.status == "in_progress":
                return "declined:in_progress"
        return _spawn(self.runner_cmd, ticket_id, label="runner")

    def planner(self, payload: dict[str, object]) -> str:
        subject = str(payload.get("subject") or "")
        kind = str(payload.get("kind") or "")
        extra = [kind] if kind else []
        if subject:
            extra.append(subject)
        return _spawn(self.planner_cmd, *extra, label="planner")


def _show(client: RohrpostClient, ticket_id: str) -> TicketView | None:
    try:
        return client.show(ticket_id)
    except PermanentEffectError:
        return None


def _spawn(command: str, *args: str, label: str) -> str:
    if not command.strip():
        raise PermanentEffectError(f"{label} command is not configured")
    argv = [*shlex.split(command), *args]
    try:
        proc = subprocess.Popen(  # noqa: S603
            argv,
            start_new_session=True,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
    except OSError as exc:
        raise PermanentEffectError(f"failed to launch {label}: {exc}") from exc
    return f"pid:{proc.pid}"
