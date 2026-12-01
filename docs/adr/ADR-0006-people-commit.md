# ADR-0006: People commit; hand-off and read-back

| Item | Value |
| --- | --- |
| Status | Proposed |
| Date | 30 November 2026 |
| Principles | P01, P06, P07 |

## Context

Binding changes in systems of record commit the organisation. Law, licences, contracts or company policy often name the person accountable for them. Technically, writing the approved change back would be one more tool. It would also move the entry outside the system's own authorisations and validations, and it would make the agent's identity a commit identity.

## Decision

- No component of the solution holds credentials that can commit a binding change. Connector identities can read; the action executor can only perform qualified non-binding actions ([ADR-0007](ADR-0007-non-binding-actions.md)).
- After approval and a re-check, the decision service hands the approved change to the committer (the accountable person named by the decision type) as a hand-off record: hand-off ID, decision ID and version, approved values, the base versions they were calculated on, conditions and validity. Each approved version has its own hand-off. Every value comes from the decision record or a system of record, never from model text.
- The person commits the change in the system of record's own interface and, where the system offers one, puts the hand-off ID into a reference field.
- A connector reads the committed change back with its commit time, author and versions. The decision service reconciles it with the approval and records one of four outcomes: committed as approved, committed with deviation, conflict, or outcome unknown. Only "committed as approved" closes the decision directly.
- When the outcome is unknown, the committer names the record that holds the commit, which is read back, or confirms that nothing was committed. If the outcome stays unknown, the escalation owner can close the decision as not verified, which never counts as reconciled.
- Every decision type with a hand-off has a read-back.
- Tests check that no workload identity can call a known commit interface.

## Consequences

- A compromised or mistaken agent cannot write a record; a wrong proposal still needs a person's approval and commit, and the read-back exposes deviations.
- The read-back does not assume that people are reliable either: a deviation surfaces with the approved and the committed value side by side.
- The manual entry costs minutes per decision.
- Each decision type needs a matching rule for the read-back (reference field, or object and time window, optionally with the committing user) and a system of record that shows the commit time, author and versions of a change.

## Alternatives considered

| Alternative | Reason not selected |
| --- | --- |
| Write-back after approval under a service identity | Moves the binding entry away from the accountable person and the system's own controls; makes a service identity a commit identity |
| Write-back under the approver's delegated identity | The approver has not entered or checked the record in the system; the system's own validations and four-eyes rules may be bypassed; tokens with commit rights would reach the solution |
| No read-back | The solution could not know whether the approved change was committed as approved |

---

Reviewed and curated with the help of AI.
