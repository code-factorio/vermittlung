status: accepted
SQLite for bus state, not the repository

Observations, cases, classifications and source cursors live in a local SQLite database. This deviates deliberately from Rohrpost, whose entire thesis is that work items belong in git as committed files, and the deviation is the point: the properties that make git right there do not hold here. Bus state is high-churn machine data written by a single process on a single host, never branched, never merged, and never read by a human as a diff — so mergeability buys nothing, and committing it would add commit volume proportional to inbound webhook traffic.

Consequences

The bus is not restorable from a clone, and so needs a backup story that Rohrpost explicitly does not. Losing the database loses replay history — the corpus that ADR-0001 depends on for evaluating classifier changes — but not decisions, which have already landed in Rohrpost as ticket events, nor the underlying observations, most of which remain re-fetchable from their sources. Treat it as recoverable-but-expensive rather than disposable.