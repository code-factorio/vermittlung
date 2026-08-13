---
status: proposed
---

# Only cases holding prose reach the classifier

A **gate** sits between dirty cases and classification. A case whose observations carry
no prose — a build result, a merged branch, a changed remote field — is assigned the
kind `fact` by rule, and never reaches a model. Everything else is classified as
ADR-0002 describes. This follows from the vocabulary rather than adding to it: a `fact`
is already defined as the world having moved with no interpretation required, and an
adapter that produced a CI run knows it produced a CI run. Asking a model to confirm it
buys nothing and costs a call on the highest-volume traffic the bus sees.

The gate's output vocabulary is exactly one kind. It may assign `fact` and nothing
else. `noise` is a judgment about relevance, `unclear` is a judgment about the limits of
judgment, and neither is available to a rule; a rule that cannot assign `fact` defers to
the classifier rather than guessing. This asymmetry is what keeps the gate auditable —
its failure mode is a bounded one, and there is no rule anywhere that can shortcut a
case into a substantive reading.

The gate is a predicate over a case, not over an observation. Adapters mark each
observation as prose-bearing at ingest, where the source-specific knowledge lives; the
gate then asks whether the case holds any such observation. A case mixing a failed
pipeline with a human comment holds prose and goes to the classifier, which is correct —
the comment may be about the failure. A case that was gated as `fact` and later receives
a reply becomes dirty, now holds prose, and reclassifies through the model. Both fall
out of the case being the unit rather than needing rules of their own.

## Considered options

**Classify everything.** One path, no second vocabulary of rules to maintain, and no
risk of a gate bug hiding a case from judgment. Rejected on cost and on latency: CI and
field-change traffic dominates inbound volume, is almost entirely `fact`, and would
otherwise set the floor on what a tick costs to run.

**A cheap model as first-pass triage.** Replaces a rule with a smaller classifier.
Rejected because it keeps the per-call cost, adds a second prompt-schema-model triple to
version, and answers a question that is not actually uncertain.

**Let adapters emit classifications directly.** Superficially the same decision, but it
puts interpretation in the adapters and gives each source its own effective vocabulary.
Keeping the gate as one bus-level stage with a single permitted output preserves one
place where kinds are assigned.

## Consequences

The gate is code that decides what a case means, which makes it a classifier by any
honest reading, and it must therefore be versioned and stamped the way the model path
is. Gated classifications enter the corpus alongside model ones, marked with the rule
version that produced them. A corpus holding only the prose cases would be a biased
sample of the bus's actual behaviour, and gate changes would be unevaluable.

A gate bug is silent in a way a classifier error is not. A case that needed judgment and
was assigned `fact` routes to nothing and disappears quietly rather than producing a
wrong effect someone notices. The mitigation is sampling: send a fraction of gated cases
through the classifier anyway and compare, treating disagreement as a signal about the
rules. This is cheap precisely because the gated population is the high-volume one.

Adapters gain one obligation — marking observations prose-bearing — which is small
beside the case-identity work ADR-0002 already places on them.
