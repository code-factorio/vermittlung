"""Rohrpost client builds ``rp <cmd> --json`` and maps failures."""

from __future__ import annotations

import json

import pytest

from vermittlung.exceptions import PermanentEffectError, TransientEffectError
from vermittlung.rohrpost import RohrpostClient


def test_show_parses_ticket(monkeypatch) -> None:
    def fake_run(cmd, **kwargs):
        assert cmd[:3] == ["rp", "show", "--json"]

        class R:
            returncode = 0
            stdout = json.dumps({"id": "aaaaaa", "status": "waiting"})
            stderr = ""

        return R()

    monkeypatch.setattr("vermittlung.rohrpost.subprocess.run", fake_run)
    view = RohrpostClient().show("FAC-aaaaaa")
    assert view.status == "waiting"
    assert view.id == "aaaaaa"


def test_set_includes_actor(monkeypatch) -> None:
    seen: list[list[str]] = []

    def fake_run(cmd, **kwargs):
        seen.append(cmd)

        class R:
            returncode = 0
            stdout = "{}"
            stderr = ""

        return R()

    monkeypatch.setattr("vermittlung.rohrpost.subprocess.run", fake_run)
    RohrpostClient(actor="user/vermittlung").set_fields("aaaaaa", {"status": "review"})
    assert seen[0][:3] == ["rp", "set", "--json"]
    assert "status=review" in seen[0]
    assert "--actor=user/vermittlung" in seen[0]


def test_missing_binary_is_permanent(monkeypatch) -> None:
    def fake_run(cmd, **kwargs):
        raise FileNotFoundError("rp")

    monkeypatch.setattr("vermittlung.rohrpost.subprocess.run", fake_run)
    with pytest.raises(PermanentEffectError):
        RohrpostClient().show("x")


def test_timeout_is_transient(monkeypatch) -> None:
    import subprocess

    def fake_run(cmd, **kwargs):
        raise subprocess.TimeoutExpired(cmd="rp", timeout=1)

    monkeypatch.setattr("vermittlung.rohrpost.subprocess.run", fake_run)
    with pytest.raises(TransientEffectError):
        RohrpostClient().show("x")
