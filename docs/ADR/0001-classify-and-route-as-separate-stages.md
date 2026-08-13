---
status: accepted
---

# Classify and route as separate stages

Triage policy is a model prompt we expect to rewrite weekly for the first months of the
bus's life. Rather than have one stage decide both what a case means and what to do
about it, the classifier emits a durable **classification** recording interpretation
only, and a deterministic **router** maps classification plus subject state onto
effects. Interpretations then stay valid across policy changes, which keeps the
accumulated history usable as labelled data and lets a candidate classifier be replayed
against real traffic rather than judged by feel.

## Consequences

Every classification must carry the classifier version and the observations present when
it was made. Without both, a replay diff compares two things that never saw the same
input, and the main benefit of the split evaporates. These two fields cannot be
retrofitted.

A corollary for the `kind` vocabulary: anything the router can derive must not be a
kind. Whether a complaint becomes a reopen or a fresh ticket depends on the subject
ticket's status, which the router already knows — so `defect` and `change_request` are
one kind, not two. Kinds that encode routing outcomes put policy back in the classifier
by the back door.
