"""Rohrpost client. Drives ``rp`` via subprocess; never writes ``.rohrpost/``."""

from __future__ import annotations

import json
import subprocess
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from vermittlung.exceptions import PermanentEffectError, TransientEffectError
from vermittlung.models import TicketView


class RohrpostClient:
    """Thin wrapper around ``rp <cmd> --json``."""

    def __init__(
        self,
        binary: str = "rp",
        *,
        actor: str = "user/vermittlung",
        cwd: Path | None = None,
    ) -> None:
        self.binary = binary
        self.actor = actor
        self.cwd = cwd

    def show(self, ticket_id: str) -> TicketView:
        body = self._run(["show", "--json", ticket_id], actor=False)
        return TicketView(id=str(body.get("id") or ticket_id), status=str(body.get("status") or ""))

    def set_fields(self, ticket_id: str, fields: dict[str, str]) -> str:
        assignments = [f"{key}={value}" for key, value in fields.items()]
        body = self._run(["set", "--json", ticket_id, *assignments], actor=True)
        return _ref(body, ticket_id)

    def comment(self, ticket_id: str, text: str) -> str:
        body = self._run(["comment", "--json", ticket_id, text], actor=True)
        return _ref(body, ticket_id)

    def link(self, ticket_id: str, remote: str, ref: str) -> str:
        body = self._run(["link", "--json", ticket_id, remote, ref], actor=True)
        return _ref(body, ticket_id)

    def _run(self, args: Sequence[str], *, actor: bool) -> dict[str, Any]:
        cmd = [self.binary, *args]
        if actor:
            cmd.append(f"--actor={self.actor}")
        try:
            result = subprocess.run(
                cmd,
                check=False,
                capture_output=True,
                text=True,
                cwd=self.cwd,
                timeout=30,
            )
        except FileNotFoundError as exc:
            raise PermanentEffectError(f"rp binary not found: {self.binary}") from exc
        except subprocess.TimeoutExpired as exc:
            raise TransientEffectError("rp timed out") from exc
        if result.returncode != 0:
            detail = (result.stderr or result.stdout or "").strip()
            if result.returncode == 1:
                raise PermanentEffectError(f"rp failed: {detail}")
            raise TransientEffectError(f"rp exit {result.returncode}: {detail}")
        if not result.stdout.strip():
            return {}
        parsed = json.loads(result.stdout)
        return parsed if isinstance(parsed, dict) else {}


def _ref(body: dict[str, Any], ticket_id: str) -> str:
    return str(body.get("id") or ticket_id)
