---
status: accepted
---

# Echo suppression correlates effects with the observations they produce

An **echo** is an observation produced by the bus's own earlier effect, or by
Rohrpost sync writing through a source the bus also watches. Left unrecognised,
it dirties its case and is triaged as if the world had moved. The loop is
cheap on Rohrpost (`rp set` is a no-op when already done) and expensive
everywhere else: a post-back comment reclassified as `question` escalates;
a sync'd field change reclassified as `fact` writes the ticket again.

Author is not the signal. Filtering bots would drop CI output the bus needs
and would still miss a human-looking sync user. The correlation is identity.

## Decision

Two recognisers, each doing the job only it can do.

**The adapter** marks an observation as an echo when the payload is
source-specifically ours: a comment body carrying
`<!-- vermittlung:{idempotency_key} -->`, or an actor in the configured
echo-actor set (the Rohrpost sync account, the bus bot). Watching and acting
stay in one component because recognising a comment coming back uses the same
id scheme as writing it. `Adapter.post` returns `external_ref` in the same
form as the observation's `external_id`, so the hook in the effects table is
a real key rather than a souvenir.

**The core** treats `echo` like `has_prose`: a fact known at ingest, stored
on the observation row, never a derived flag that a crashed tick can leave
wrong. At ingest it also matches `external_id` against `effects.external_ref`,
which catches posts whose body was stripped of the marker. Echo rows are
written (observations stay generous) and excluded from the dirty select, so
they do not raise the watermark for unread work. Assembly still reads them
when a later real observation dirties the case; they are history, not a
trigger.

The marker covers the race where a webhook arrives before `mark_effect_done`
records the ref. Echo actors cover Rohrpost sync, which produces inbound
changes no bus effect recorded. Both are adapter-local. A second adapter
does not touch the core.

## Considered options

**Filter bot authors.** Rejected in the spec. CI bots are wanted; the bus's
own effects are not. Author is a property of the account, not of the write.

**Drop echo observations.** Smaller table, and a crash between post and ingest
loses the only record that the write came back. The corpus is supposed to
hold what arrived.

**Assign `noise` by rule.** The gate's vocabulary is `fact` and nothing else.
A rule that classified echoes would be a second classifier with a second
failure mode, and would still spend a triage on every echo.

**Core-only matching on `external_ref`.** Misses the webhook-before-done race
and cannot see Rohrpost sync, which never wrote a bus effect. The adapter has
to participate.

## Consequences

`observations.echo` is a new column. Existing databases gain it on open.
Dirty is still derived: `max(id)` over non-echo rows versus the latest
watermark. Echo actors are configuration, because which login is "sync"
is a deployment fact, not a source fact.
