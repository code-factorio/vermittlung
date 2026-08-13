---
status: accepted
---
 
# The case is the unit of triage
 
Observations are never triaged individually. An arriving observation marks its **case**
dirty, and the classifier judges the current state of that case as a whole. The question
asked is therefore "where does this stand now", not "what did message four mean" — which
makes supersession, debouncing and idempotency structural rather than features. Six
replies in a burst cost one classification and produce one routing outcome; a case whose
observations have not changed reclassifies to the same result, so a tick that crashes
part-way is safe to re-run.
 
## Considered options
 
**Triage per observation.** The obvious shape, and what a webhook handler naturally
does. Rejected because supersession then needs explicit machinery — some rule deciding
that classification four invalidates classifications one through three — and because
every burst of replies multiplies model cost for no additional judgment.
 
## Consequences
 
Every source adapter must produce a stable case identity, including for sources with no
native thread concept. GitHub review threads and Jira comment chains supply one
directly; CI runs and remote field changes do not, and their adapters have to synthesise
one. That work is the price of this decision and belongs in the adapters, where the
source-specific knowledge already lives.
 