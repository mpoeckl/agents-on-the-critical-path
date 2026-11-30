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
- After approval and a re-check, the decision service hands the approved change to the committer (the accountable person named by the decision type) as a hand-off record: decision ID, approved values, the base versions they were calculated on, conditions and validity. Every value comes from the decision record or a system of record, never from model text.
- The person commits the change in the system of record's own interface and, where the system offers one, puts the decision ID into a reference field.
- A connector reads the committed change back. The decision service reconciles it with the approval and records one of four outcomes: committed as approved, committed with deviation, conflict, or outcome unknown. Only "committed as approved" closes the decision directly.
- Tests check that no workload identity can call a known commit interface.

## Consequences

- A compromised or mistaken agent cannot write a record; a wrong proposal still needs a person's approval and commit, and the read-back exposes deviations.
- The read-back does not assume that people are reliable either: a deviation surfaces with the approved and the committed value side by side.
- The manual entry costs minutes per decision.
- Each decision type needs a matching rule for the read-back (reference field, or object, values, user and time window).

## Alternatives considered

| Alternative | Reason not selected |
| --- | --- |
| Write-back after approval under a service identity | Moves the binding entry away from the accountable person and the system's own controls; makes a service identity a commit identity |
| Write-back under the approver's delegated identity | The approver has not entered or checked the record in the system; the system's own validations and four-eyes rules may be bypassed; tokens with commit rights would reach the solution |
| No read-back | The solution could not know whether the approved change was committed as approved |

---

Reviewed and curated with the help of AI.
