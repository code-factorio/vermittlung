Vermittlung

The component of Code Factorio that watches the outside world and works out what, if anything, it means for the work in flight. It is the only part of the system permitted to listen.

Language
The pipeline

Observation: A single thing that happened outside the system, recorded exactly as it arrived and before any interpretation. Avoid: event, message, notification, delivery, comment

Case: The durable grouping of observations that must be judged together — a review conversation, a pipeline's runs, a question and the answer to it. The unit of triage. Avoid: thread, topic, conversation, discussion

Dirty: Said of a case holding observations not yet reflected in its current classification. Avoid: pending, unprocessed, stale

Classification: Vermittlung's reading of what a case currently means. Records interpretation only, never intended action. Avoid: decision, judgment, verdict, triage result

Effect: Something vermittlung does to the world — a Rohrpost write, a post back to a source, a runner dispatch, an escalation. Avoid: action, command, side effect, output

Triage: The stage that turns a case into effects, comprising classify then route. Never used for either half on its own. Avoid: processing, handling, interpretation

Tick: One complete pass: ingest, classify every dirty case, execute the resulting effects. The vermittlung's unit of work. Avoid: run, cycle, poll, batch

Classification vocabulary

Kind: What a case is, as judged by the classifier. One of noise, fact, answer, question, change_request, new_work, unclear. Avoid: type, category, label, class

Fact: A kind. The world moved and no interpretation is required — a build failed, a branch merged, a remote field changed. Avoid: signal, event, status update

Unclear: A kind. The classifier declined to judge. A first-class outcome, not a failure. Avoid: unknown, ambiguous, low-confidence

Subject: What a case is about, where that can be determined. Usually a ticket. Avoid: target, entity, ref, parent

The outside world

Source: A system vermittlung watches and can post back to — GitHub, Jira, Linear, CI. Deliberately not remote: in Rohrpost a remote is a tracker whose ticket fields are merged against a shadow base, which is a narrower relationship than this one. Avoid: remote, provider, integration, connector, adapter

Escalation: An effect that puts a case in front of a human because vermittlung will not act on it itself. Avoid: alert, notification, ping, handoff

Echo: An observation produced by vermittlung's own earlier effect. Avoid: loop, feedback, self-trigger

Inherited from Rohrpost

Defined there, never redefined here. Rohrpost's rule carries over unchanged: ticket is ours, issue is theirs.

Ticket, Runner, Workspace, Batch — as in the Rohrpost specification.

Note: Reserved, and not vermittlung's word. In Rohrpost a note is a local, never-synced remark on a ticket. Inbound prose from a source is an observation.