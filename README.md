# vermittlung

The bus. The component of Code Factorio that watches the outside world and
works out what, if anything, it means for the work in flight. The only part of
the system permitted to listen.

It polls and receives from sources, groups what arrives into **cases**, judges
each case as a whole, and turns that judgement into **effects** — a Rohrpost
write, a post back to a source, a runner or planner dispatch, an escalation.
It runs as a single process on a single host, on a timer, and holds its state
in a local SQLite database.

`ticket` is ours. `issue` is theirs.

See [`docs/SPEC/BUS-SPEC.md`](docs/SPEC/BUS-SPEC.md) for the design,
[`CONTEXT.md`](CONTEXT.md) for vocabulary, and `docs/ADR/` for the decisions
this code is bound by.

## Status

Phases 0–4 of the spec. BAML is not in: prompt iteration has not become
painful, and the classifier seam is still the null option (§12, §13).

| Phase | Contents | Here |
|---|---|---|
| **0** | Schema, tick loop, GitHub adapter, gate, null-option classifier, escalation | yes |
| **1** | Full routing table, Rohrpost writes, runner dispatch | yes |
| **2** | Corpus replay, escalation-outcome labels, gate sampling audit | partial: manual resolution capture; channel integration open |
| **3** | Echo suppression, CI adapter, planner dispatch | yes |
| **4** | Further sources (Jira, Linear); BAML if prompt iteration hurts | Jira + Linear; no BAML |

A comment with no model configured still produces a real escalation: the
fallback classifier assigns `unclear`, and `unclear` routes to escalate.

Echoes — observations produced by the bus's own post-back, or by a configured
sync actor — are stored and do not dirty their case. See ADR-0005.

## Requirements

- Python **3.14+** (Rohrpost's floor)
- [uv](https://docs.astral.sh/uv/)

## Quick start

```bash
uv sync
uv run bus tick                 # one pass: ingest, classify dirty, execute
uv run bus receive --source github < delivery.json
uv run bus receive --source jira < delivery.json
uv run bus receive --source linear < delivery.json
uv run bus serve --listen 127.0.0.1:8080
uv run bus replay               # feed stored inputs to the current classifier
uv run bus audit-gate           # gated facts through the model
uv run bus label 12 --kind answer --origin human
uv run bus resolve 12 --kind answer  # outcome of classification 12's escalation
```

State lives in `bus.db` (configurable). Escalations append to
`escalations.jsonl`. Neither is committed.

`bus resolve` is the structured boundary for closing an escalation: it accepts
only a classification that produced an `escalate` effect and records a label
with origin `escalation_outcome`. The file channel cannot observe human action,
so an operator or future channel integration must call it explicitly. The
spec's questions about the escalation channel and what counts as resolved
remain open.

### A comment end to end

```bash
# wrap a GitHub issue_comment webhook
printf '%s' '{"event":"issue_comment","payload":{...}}' \
  | uv run bus receive --source github
uv run bus tick
# escalations.jsonl now holds the case
```

## How a tick works

1. **Ingest.** Each adapter is polled with its cursor; queued webhook
   deliveries drain through the same `receive` → `ingest` path. Rows insert
   with `insert or ignore` on `(source, external_id)`. Cursors advance only
   after those rows commit.
2. **Select dirty.** A case is dirty when `max(observation.id)` is above the
   latest classification watermark. The watermark is captured *now*; assembly
   reads only observations at or below it.
3. **Triage.** Assemble; gate on prose (assign `fact` by rule, or classify);
   route the kind to effects; write the classification and its `pending`
   effects in one transaction. That transaction is the crash boundary.
4. **Execute.** Fire **all** pending effects, including a crashed
   predecessor's. Mark done in the same transaction that records
   `external_ref`. A permanent failure marks `failed` and escalates; the tick
   continues.

Ticks must not overlap. An advisory lock on the database enforces it.

The bus drives Rohrpost through `rp <cmd> --json` and never writes
`.rohrpost/` directly. It dispatches runners and the planner as processes and
does not wait for them.

## Classification and routing

Classification records what a case *is*. Never what to do about it.

`noise | fact | answer | question | change_request | new_work | unclear`

Routing is deterministic code, keyed on kind, with subject as the second axis.
A subject-less case escalates. A case classified N times without going clean
escalates, whatever its kind. `new_work` and `change_request` dispatch the
planner — the bus never runs `rp new`.

The gate's output vocabulary is exactly one kind: `fact`. A rule that cannot
confidently say `fact` defers. Gate classifications enter the corpus stamped
`gate:v1`.

The classifier seam is `classify(input) -> Classification`. Behind it, a
Pydantic model plus a native structured-output call. `served_by` records the
model that actually answered. No API key selects the unclear fallback.

## Configuration

All settings are `VERMITTLUNG_*` environment variables.

| Variable | Default | Meaning |
|---|---|---|
| `DATABASE` | `bus.db` | SQLite path |
| `TICK_INTERVAL_SECONDS` | `30` | `bus serve` interval |
| `BATCH_CAP` | `50` | dirty cases per tick |
| `ITERATION_CAP` | `8` | classifications without going clean |
| `GATE_SAMPLE_RATE` | `0` | fraction of gated cases also sent to the model |
| `WEBHOOK_MAX_BODY_BYTES` | `1048576` | maximum accepted webhook body size (1 MiB) |
| `GITHUB_TOKEN` | — | GitHub API token for the sweep |
| `GITHUB_REPOS` | — | comma-separated `owner/repo` |
| `GITHUB_WEBHOOK_SECRET` | — | required HMAC secret for `/webhook/github` |
| `GITHUB_ECHO_LOGINS` | — | GitHub logins whose writes are echoes (sync) |
| `CI_WEBHOOK_SECRET` | — | required HMAC secret for `/webhook/ci` |
| `JIRA_BASE_URL` | — | Jira Cloud/Server origin for the sweep and post-back |
| `JIRA_EMAIL` | — | Jira user for basic auth |
| `JIRA_TOKEN` | — | Jira API token (basic with email, or bearer alone) |
| `JIRA_JQL` | — | optional sweep JQL; default is `updated >= cursor` |
| `JIRA_WEBHOOK_SECRET` | — | required shared secret for `/webhook/jira` |
| `JIRA_ECHO_ACCOUNTS` | — | Jira accountIds whose writes are echoes |
| `LINEAR_API_KEY` | — | Linear API key for the sweep and post-back |
| `LINEAR_WEBHOOK_SECRET` | — | required HMAC secret for `/webhook/linear` |
| `LINEAR_ECHO_ACTORS` | — | Linear user ids/emails whose writes are echoes |
| `ECHO_ACTORS` | — | actors treated as echoes on every source |
| `OPENAI_API_KEY` | — | structured-output classifier; unset → unclear |
| `CLASSIFIER_MODEL` | `gpt-4o-mini` | requested model (not always `served_by`) |
| `RP_BIN` | `rp` | Rohrpost binary |
| `RP_ACTOR` | `user/vermittlung` | actor stamped on ticket writes |
| `RUNNER_CMD` | — | process launched for runner dispatch |
| `PLANNER_CMD` | — | process launched for planner dispatch |
| `ESCALATION_PATH` | `escalations.jsonl` | escalation sink |

All webhook endpoints fail closed when their source secret is unset. GitHub and CI use
`X-Hub-Signature-256: sha256=<hex HMAC>`; Linear uses `Linear-Signature: <hex HMAC>`
(with `X-Hub-Signature-256` accepted for compatibility); Jira accepts either
`X-Webhook-Secret: <shared secret>` or a prefixed SHA-256 HMAC in
`X-Hub-Signature-256`. The HMAC covers the raw request body. Requests without a
`Content-Length` receive `411`; bodies over `WEBHOOK_MAX_BODY_BYTES` receive `413`.

## Development

```bash
uv sync
uv run pytest
uv run ruff check src tests
uv run ruff format --check src tests
uvx --from mypy==2.3.0 --with-editable . mypy
```
