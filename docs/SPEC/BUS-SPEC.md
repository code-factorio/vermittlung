# Bus — Specification

**Status:** Draft v0.1 · **Date:** 2026-08-14 · **Author:** Vinzenz Feenstra

The component of Code Factorio that watches the outside world and works out what, if
anything, it means for the work in flight. The only part of the system permitted to
listen.

---

## 1. What it is

The bus polls and receives from sources, groups what arrives into cases, judges each
case as a whole, and turns that judgement into effects — a Rohrpost write, a post back
to a source, a runner or planner dispatch, an escalation. It runs as a single process on
a single host, on a timer, and holds its state in a local SQLite database.

Vocabulary is defined in `CONTEXT.md` and is not redefined here. Rohrpost's rule carries
over unchanged: **`ticket` is ours, `issue` is theirs.**

**Design assumption:** almost all traffic is structurally unambiguous — CI results,
field changes, merges. The prose that needs judgement is the minority. Every trade-off
below resolves in favour of making the common path cheap and the uncommon path
auditable.

---

## 2. Design principles

1. **The case is the unit.** Never the observation. Supersession, debouncing and
   idempotency are structural consequences, not features (ADR-0002).
2. **Classification records interpretation only, never intended action.** Routing is
   deterministic code. This is what makes the corpus scoreable against a changed router.
3. **Anything derivable is derived.** Dirty, escalation counts, epic-style rollups. A
   stored flag is a thing a crash can leave wrong.
4. **A tick is safe to re-run.** Every phase is idempotent or transactional. Recovery is
   "run it again", not a repair procedure.
5. **The bus listens; nothing listens to the bus.** Rohrpost, runners and the planner do
   not know it exists.

### 2.1 Boundaries

```
 sources ──→ bus ──→ effects ──┬──→ rp (Rohrpost)
    ↑                          ├──→ runner dispatch
    └──────────────────────────┴──→ post back, escalation
```

The bus drives Rohrpost through `rp --json` and never writes `.rohrpost/` directly. It
dispatches runners and the planner as processes and does not wait for them: outcomes
arrive later as observations. The loop closes through the outside world, never through
an internal call — which is what keeps every component's dependency one-way.

The bus may write `status`, `comment` and `link` on a ticket, and nothing else. Structure
(`new`, `parent`, `blocked_by`, `priority`, `drop`) belongs to the planner; `claim`,
`comment` and `status=review` belong to the runner. See §9.3.

---

## 3. State

All bus state is SQLite, local, single-writer, not committed (ADR-0003).

```sql
create table observations (
  id            integer primary key,
  case_id       integer not null references cases,
  source        text not null,
  external_id   text not null,
  payload       text not null,
  has_prose     integer not null,
  observed_at   text not null,
  ingested_at   text not null,
  unique (source, external_id)
);

create table cases (
  id        integer primary key,
  source    text not null,
  case_key  text not null,
  subject   text,
  unique (source, case_key)
);

create table classifications (
  id                 integer primary key,
  case_id            integer not null references cases,
  kind               text not null,
  subject            text,
  reasoning          text,
  classifier_version text not null,
  served_by          text,
  assembled_input    text not null,
  watermark          integer not null,
  created_at         text not null
);

create table effects (
  id                integer primary key,
  classification_id integer not null references classifications,
  kind              text not null,
  payload           text not null,
  idempotency_key   text not null unique,
  external_ref      text,
  status            text not null,
  attempts          integer not null default 0,
  created_at        text not null
);

create table source_cursors (
  source     text primary key,
  cursor     text not null,
  updated_at text not null
);
```

`observations` and `classifications` are append-only. A reclassification is a new row,
never an update — that is what makes the table a corpus rather than a current-state view.

**Derived, never stored:**

| Quantity | Derivation |
|---|---|
| Dirty | `max(observation.id) > latest classification.watermark` |
| Escalation count | classifications since the case last went clean |
| Case current kind | the latest classification row |

A dirty flag would need setting on ingest and clearing on classify, and a tick dying
between them leaves it lying. Derived, a crashed tick is simply re-run. Same argument
Rohrpost makes for `ready`.

**`assembled_input` is load-bearing.** It holds the exact bytes the classifier saw.
Storing references instead would be smaller and would silently rot — threads grow,
ticket bodies get edited, CI logs expire — and a replayed case would be fed different
input than the original. This is also why `assemble` and `classify` are separate seams
(§8.1).

---

## 4. The tick

One complete pass: ingest, classify every dirty case, execute the resulting effects.
Ticks must not overlap; a single advisory lock on the database enforces it, since two
concurrent ticks would see the same dirty set and both classify it.

### 4.1 Phase 1 — ingest

Each adapter is polled with its cursor; queued webhook deliveries drain through the same
code path. Webhook and sweep must produce identical observation rows — two code paths
means two sets of bugs and the sweep will be the one that rots.

Every webhook source has its own required secret and fails closed when that secret is
unset. Authentication covers the raw body and happens before enqueue. The listener
requires a declared body length and rejects bodies over its configured limit before
reading or enqueueing them.

Rows insert with `insert or ignore` on `(source, external_id)`, so overlapping delivery
costs one row. **Cursors advance only after their observations commit.** The reverse
ordering loses events on a crash; a stale cursor causes a redundant re-fetch, which the
unique constraint makes free.

### 4.2 Phase 2 — select dirty

```sql
select c.id, max(o.id) as watermark
from cases c join observations o on o.case_id = c.id
group by c.id
having max(o.id) > coalesce(
  (select watermark from classifications
   where case_id = c.id order by id desc limit 1), 0)
```

**The watermark is captured now, and assembly reads only observations at or below it.**
Taking `max(id)` after the classifier returns instead would mark an observation that
arrived mid-call as covered without anyone having seen it — the case goes clean holding
something unread. Silent, and only reproducible under load.

The batch is capped. One adapter backfilling a year of history would otherwise produce a
tick that runs for hours. The remainder falls to the next tick, which is safe because a
case left unclassified simply stays dirty.

### 4.3 Phase 3 — triage

Per case: assemble the input up to the watermark; gate on prose (§7); classify or assign
`fact` by rule; route the kind to effects (§9). Then **one transaction** writing the
classification row and its effect rows as `pending`.

That transaction is the crash boundary. Before it, nothing happened — the case is still
dirty, the next tick redoes it, and unchanged observations reclassify to the same result.
After it, the effects exist and phase 4 will find them.

Cases are independent, so bounded parallelism on the classifier call is fine. Nothing
else in the tick benefits from it.

### 4.4 Phase 4 — execute

Selects **all** pending effects, not only this tick's. That is how a crashed
predecessor's stragglers drain without a separate recovery path.

Each effect fires under its idempotency key, records the source's returned ref, and marks
itself done. A permanent failure marks `failed` and raises an escalation; the tick
continues. One dead effect must not block the queue.

The tick ends without waiting. A runner dispatch returns as soon as the process is
launched; whether it succeeded arrives later as observations.

---

## 5. Sources and adapters

An adapter is the only source-specific code in the system.

```python
class Adapter(Protocol):
    name: str
    def poll(self, cursor: str | None) -> tuple[list[Observation], str]: ...
    def receive(self, delivery: bytes) -> list[Observation]: ...
    def post(self, effect: Effect) -> str: ...   # returns external ref
```

Nine obligations:

| | Obligation |
|---|---|
| Watching | Receive webhooks; run the cursor sweep; produce identical rows from both |
| | Assign a stable `external_id` per observation |
| | Maintain its own cursor — semantics are source-specific (delivery id, ETag, `updated_at`) |
| Structure | Synthesise stable case identity (ADR-0002) |
| | Mark each observation prose-bearing (ADR-0004) |
| | Resolve `subject` where determinable |
| | Distil — a 5 000-line CI log becomes the twelve lines that matter, before anything downstream pays for them |
| Acting | Post back to the source |
| | Record what the source assigned, so the resulting observation is recognisable as an echo |

Watching and acting stay in one component: recognising your own comment coming back
requires the same knowledge of the source's id scheme as writing it did.

**An adapter may not** emit a classification (that would give every source its own
effective vocabulary — see ADR-0004) or write to Rohrpost (a ticket write is an effect,
and effects come from routing).

The honest test of the boundary is whether a second adapter can be written without
touching the core. The thing that usually breaks it is the classifier prompt quietly
acquiring the first source's assumptions.

### 5.1 Case identity

Review threads and comment chains supply identity directly. CI does not, and its
synthesis is a real decision: `(repo, branch or PR, workflow name)` collapses successive
runs of one pipeline into one case that reclassifies as it goes red and green.
`(repo, run_id)` would give a fresh case per run and nothing would ever supersede.

---

## 6. Ordering constraints

Three orderings in this design are load-bearing. Each has a cheap failure in one
direction and a data-losing failure in the other.

| Ordering | Cheap failure | Losing failure |
|---|---|---|
| Observations commit → cursor advances | redundant re-fetch, deduped | events silently skipped |
| Watermark captured → input assembled | none | observation marked covered unread |
| Effect fires → marked done | duplicate, visible | effect dropped, invisible |

The third is why execution is at-least-once with a dedupe check rather than at-most-once.

---

## 7. The gate

Only cases holding prose reach the classifier (ADR-0004). Everything else is assigned
`fact` by rule.

**The gate's output vocabulary is exactly one kind.** It may assign `fact` and nothing
else. `noise` is a judgement about relevance and `unclear` is a judgement about the
limits of judgement; a rule that cannot confidently say `fact` defers. This asymmetry
bounds the failure mode and means no rule anywhere can shortcut a case into a substantive
reading.

The gate is a predicate over a **case**, not an observation. A case mixing a failed
pipeline with a human comment holds prose and goes to the classifier — the comment may be
about the failure. A gated case that later receives a reply becomes dirty, now holds
prose, and reclassifies through the model.

**Qualifies:** run completed with a conclusion enum; PR merged, closed, reopened; branch
or tag events; check suite transitions; deployment outcomes; a tracker field change
carrying `from`/`to`.

**Does not qualify**, despite appearances:

- A PR opened *with a body* — the event is structural, the body is where "this supersedes
  #412" lives.
- A label added — labels are a human vocabulary; `blocked` or `wontfix` is a judgement.
- An issue closed — the transition is typed, the reason is not, and fixed versus
  not-planned mean opposite things.
- A bot comment. This is the one people get wrong by filtering on author. Author is not
  the signal; payload shape is.

**The generalisation:** if the adapter had to read a free-text field to decide the kind,
it is not a gate case. A conclusion enum with an `other` or `neutral` member is the source
declining to classify, and defers.

Gate rules are versioned and their classifications enter the corpus stamped with the rule
version. A corpus holding only prose cases would be a biased sample of the bus's actual
behaviour.

---

## 8. Classification

Records what a case is. Never what to do about it.

```
kind      noise | fact | answer | question | change_request | new_work | unclear
subject   ticket id, where determinable
reasoning free text, for the corpus
```

`unclear` is a first-class outcome, not a failure. A classifier forced to a verdict on
every case is a classifier whose confusion is invisible.

Nothing about routing, no drafted comment prose, no target workflow. If the model emits
the action, old classifications cannot be replayed against a changed router and
evaluating a classifier change becomes impossible.

### 8.1 Two seams

```python
def assemble(case: Case, watermark: int) -> ClassifierInput: ...
def classify(input: ClassifierInput) -> Classification: ...
```

Context assembly is not a prompting problem. Fetching sources that may fail, deciding
whether a missing one degrades or aborts, distilling logs, enforcing a token budget —
all deterministic Python, testable without a model. Templating is the last five percent.

Keeping them separate is also what lets `assembled_input` be stored immutably.

### 8.2 The version stamp

Every classification carries a `classifier_version` identifying the triple **prompt +
schema + model** as one unit, and `served_by` recording the client that *actually*
answered. Retry policies, fallbacks and model rotations mean the model asked for is not
always the model that replied, and a corpus that misattributes its own outputs cannot
answer the model-comparison question.

Implementation behind `classify` is deliberately undecided (§13.1).

---

## 9. Routing

Deterministic. Plain code, keyed on kind, with subject as the second axis.

| Kind | Effects |
|---|---|
| `noise` | none — the classification row is the record |
| `fact` | ticket write (`status`, `link`) if the fact maps to a field; else none |
| `answer` | clear `waiting`, comment recording the answer, re-dispatch if the ticket was blocked on it |
| `question` | escalate |
| `change_request` | planner dispatch |
| `new_work` | planner dispatch |
| `unclear` | escalate |

```python
def route(c: Classification) -> list[Effect]:
    if c.kind == "noise":
        return []
    if c.kind in ("question", "unclear"):
        return [escalate(c)]
    if c.kind in ("new_work", "change_request"):
        return [dispatch_planner(c)]
    if c.subject is None:
        return [escalate(c)]
    if c.kind == "answer":
        return [clear_waiting(c), comment(c), *maybe_redispatch(c)]
    if c.kind == "fact":
        return field_write(c)
    return []
```

**Subject is not a footnote.** Four kinds cannot produce an effect without knowing which
ticket they concern. Noise produces no effect regardless of whether a subject was resolved;
other subject-less cases escalate — cheap, and a persistent stream of them is telling you an
adapter's subject resolution is broken.

**`fact` needs a mapping table, not a branch.** CI red → nothing (a failed build is not a
ticket status); PR merged → `review`; remote field changed → the mapped field. Config
data, since it is the row most likely to grow.

### 9.1 New work goes to the planner, not to `rp new`

`new_work` and `change_request` dispatch the planner. The bus never creates tickets
directly. The shortcut is tempting and would put ticket creation in two components with
two different notions of decomposition.

### 9.2 The iteration cap

A case that has classified N times without going clean escalates, whatever its kind. This
overrides the table. The counter is derived (§3), and it is distinct from
`effects.attempts`, which bounds retrying one effect against a flaky API.

### 9.3 The write partition

| | May write |
|---|---|
| Planner | `new`, `parent`, `blocked_by`, `priority`, `labels`, body, `drop` |
| Runner | `claim`, `comment`, `status=review` |
| Bus | `status` from facts, `comment`, `link` |

Intent versus execution. `drop` is a planning decision; `close` is an execution outcome
and belongs to neither the runner nor the bus. A runner that believes a ticket is invalid
comments and moves to `review`.

---

## 10. Effects and idempotency

```
idempotency_key = hash(classification_id, effect_kind, target)
```

Derived from the classification, not from the tick or a timestamp: a retry of the same
decision produces the same key; a genuinely new decision produces a different one.

What the key buys differs by target:

| Effect | Guard |
|---|---|
| Rohrpost write | Free — `rp set <id> status=done` is a no-op event when already done |
| Runner dispatch | The ticket is the lock — claim first; a second dispatch finds `in_progress` and declines |
| Post back | No native idempotency on comment creation; check for a prior comment carrying the key's marker before posting |
| Escalation | Idempotent by delivery channel, or a human is re-paged for a case they already saw |

Mark done in the same transaction that records `external_ref`. At-least-once with a
dedupe check, never at-most-once: a duplicate comment is visible and annoying, a dropped
effect is invisible.

---

## 11. The corpus

Every classification stored with its assembled input and version stamp (§3, §8.2). That
makes the corpus **replayable** — feed a stored input to a new classifier version and get
a new output.

Replay is not scoring. Replay says two versions disagree on 8% of cases; it cannot say
which was right. Scoring needs labels, and there is no source of truth to fill them
(§13, open).

```sql
create table labels (
  classification_id integer not null references classifications,
  kind              text not null,
  origin            text not null,   -- human | escalation_outcome | correction | audit
  vocabulary        text not null,
  created_at        text not null
);
```

`vocabulary` records which kind set the label was written against. Adding or renaming a
kind means every prior label answered a different question.

Labels concentrate on escalations and corrections — the hard and the wrong cases — so
accuracy on the labelled subset is not accuracy on the population. Record how each label
was selected or the improvement you read will not be real.

---

## 12. Implementation

- **Python**, single process, single host. Match Rohrpost's floor unless a dependency
  forbids it.
- **SQLite**, stdlib `sqlite3`, WAL mode. One advisory lock per tick.
- **`httpx`** for sources without a usable SDK.
- **Rohrpost via `rp --json` subprocess.** Never by writing `.rohrpost/`.
- **Classifier: undecided.** The seam is `classify(input) -> Classification`. Behind it,
  the null option is a Pydantic model plus a native structured-output call — roughly a
  hundred lines, no DSL, no codegen, no build stage between editing a prompt and running
  it. BAML fits the same seam and adds rendered-prompt preview, in-editor iteration and
  schema-aligned parsing, at the cost of a Rust toolchain and a generated client. For one
  function with a seven-value enum, the null option is hard to argue against; BAML earns
  its way in the first time prompt iteration genuinely hurts. Neither supplies the corpus
  or the scoring harness — that is our code either way.

---

## 13. Build order

| Phase | Contents | Done when |
|---|---|---|
| **0** | Schema, tick loop, one adapter (GitHub), gate, null-option classifier, escalation only | A real comment produces a real escalation |
| **1** | Full routing table, Rohrpost writes, runner dispatch | A case moves a ticket without a human |
| **2** | Corpus replay harness, escalation-outcome labels, gate sampling audit | A classifier change can be argued for with numbers |
| **3** | Echo suppression, second adapter (CI), planner dispatch | Own comments and sync writes do not re-triage; a CI case reclassifies red→green; `new_work` launches the planner |
| **4** | Further sources; BAML if prompt iteration has become painful | A Jira comment and a Linear comment produce the same kind of case a GitHub comment does. BAML stays out until editing the prompt actually hurts. |

Phase 0 exists to produce real cases. Every open question below is answerable with a
hundred of them and unanswerable without.

---

## 14. Open questions

Deliberately unresolved. Two of the original load-bearing questions are closed
in ADR-0005; the rest are cheap to get wrong.

1. **Echo suppression.** Correlation is identity, not author (ADR-0005). The
   adapter marks a payload that carries `<!-- vermittlung:{key} -->` or a
   configured sync actor. `Adapter.post` returns `external_ref` in the same
   form as `external_id`. The core also matches those keys at ingest, stores
   `observations.echo`, and excludes echo rows from the dirty select. **Closed.**
2. **Rohrpost sync and the GitHub adapter collide.** Sync writes are echoes
   with none of the bus's `external_ref`s. They are recognised by the same
   echo-actor set as the bus bot — a deployment fact, not a source fact.
   The two can both talk to a tracker; the bus will not re-triage sync's
   writes. **Closed.**
3. **Where do corpus labels come from?** Capturing escalation outcomes is the cheapest
   proposal and is untested. Without labels the corpus is replayable but not scoreable.
4. **Escalation is undefined concretely.** Channel, payload, what "resolved" means, and
   whether resolution is structured enough to yield a label (see 3).
5. **Is the CI case key right?** `(repo, branch, workflow)` is reasoned, not measured.
6. **Are the seven kinds right?** Inherited from `CONTEXT.md`. Kinds are cheap to add and
   awkward to remove, and every change invalidates prior labels (§11).
7. **Tick interval and batch cap.** Both are guesses until inbound volume is real.

### 14.1 What is actually load-bearing

Only the observations and classifications tables accumulate data that cannot be
regenerated. Everything else is code that gets rewritten anyway. Write observations
generously, keep the classification envelope strict — kind, subject, assembled input,
version — and whatever schema turns out to be right can be folded from them.

The classifier implementation is explicitly *not* load-bearing. That is the point of the
seam.

---

## Appendix A — Rejected alternatives

**Triage per observation.** The shape a webhook handler naturally takes. Supersession
then needs explicit machinery deciding that classification four invalidates one through
three, and every burst of replies multiplies cost for no additional judgement.
See ADR-0002.

**A queue and broker (Redis, BullMQ, Temporal) for dedup and debouncing.** Machinery to
recover a property the case-as-unit gives structurally, and it hauls in a broker and a
worker fleet against ADR-0003's single process.

**Classification carrying the routing decision** (`action`, `targetWorkflow`,
`responseComment` alongside the kind). Collapses classify and route, and makes replaying
old classifications against a changed router impossible.

**Adapters emitting classifications directly.** Puts interpretation in the adapters and
gives each source its own effective vocabulary.

**A cheap model as first-pass triage instead of the gate.** Keeps the per-call cost, adds
a second prompt-schema-model triple to version, and answers a question that is not
uncertain.

**A `dirty` boolean column.** Needs setting on ingest and clearing on classify; a crash
between them leaves it wrong. Derived from the watermark instead.

**Storing case references in the corpus instead of the assembled input.** Smaller, and
silently rots as threads grow and logs expire.

**Retry state on GitHub labels** (`bot:attempt-2`). State in the tracker, of exactly the
kind ADR-0003 pushes into bus state.

**The bus generating code fixes itself.** Collapses the bus into the runner. The bus
emits a dispatch as an effect and stays out of the workspace.

**Bus state in git, as Rohrpost does.** High-churn machine data, single writer, never
branched, never read as a diff. Mergeability buys nothing and commit volume would track
webhook traffic. See ADR-0003.

**Filtering bot authors for echo suppression.** Too blunt — CI bot output is wanted, the
bus's own effects are not. Author is not the signal.
