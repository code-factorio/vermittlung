"""CI adapter synthesises ``(repo, branch or PR, workflow)`` as the case key."""

from __future__ import annotations

import json

from vermittlung.adapters.ci import CIAdapter


def test_ci_case_key_collapses_runs_of_one_pipeline() -> None:
    adapter = CIAdapter()
    first = adapter.receive(
        json.dumps(
            {
                "event": "workflow_run",
                "payload": {
                    "repo": "o/r",
                    "branch": "main",
                    "workflow": "ci",
                    "run_id": 1,
                    "conclusion": "failure",
                    "failed_jobs": ["test"] * 20,
                },
            }
        ).encode()
    )
    second = adapter.receive(
        json.dumps(
            {
                "repo": "o/r",
                "branch": "main",
                "workflow": "ci",
                "run_id": 2,
                "conclusion": "success",
            }
        ).encode()
    )
    assert first[0].case_key == second[0].case_key == "o/r:main:ci"
    assert first[0].external_id != second[0].external_id
    payload = json.loads(first[0].payload)
    assert len(payload["failed_jobs"]) == 12
    assert first[0].has_prose is False


def test_ci_pr_identity() -> None:
    adapter = CIAdapter()
    items = adapter.receive(
        json.dumps(
            {
                "repo": "o/r",
                "pr": 9,
                "workflow": "ci",
                "run_id": 3,
                "conclusion": "failure",
            }
        ).encode()
    )
    assert items[0].case_key == "o/r:pr:9:ci"


def test_ci_poll_is_noop() -> None:
    adapter = CIAdapter()
    observations, cursor = adapter.poll(None)
    assert observations == []
    assert cursor == ""
