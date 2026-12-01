# ADR-0008: Version-bound approvals

| Item | Value |
| --- | --- |
| Status | Proposed |
| Date | 30 November 2026 |
| Principles | P01, P07 |

## Context

Inputs change while a decision waits: a source document is revised, another decision is committed on the same objects, a validity date passes. An approval given to one set of options must not carry over to different content.

## Decision

- Every proposal version is immutable and carries a content hash over its options, evidence references, input snapshot, rule results, ranking and the versions of the decision type, models, prompts and rule sets.
- An approval names the decision, the version, the hash and the option. The decision service accepts it only if they match the current version. The decision is approved when every approval and consent that one option requires is recorded for that option and version, each by a different person and none expired.
- A validated event that changes an input, a withdrawn or changed source, or the commit of another decision on the same objects, once its read-back has observed it, **supersedes** the current version of every open decision that depends on it and has no reconciliation outcome yet. The workflow recalculates, and a new version enters the queue.
- Approvals **expire** after a time set per decision type.
- Before the hand-off, the decision service **re-checks** the source versions, re-runs the rules on current data and confirms that every cited source is still current and visible to the approver. A failed re-check supersedes the version.
- A decision keeps the configuration versions of its current proposal version. A release applies to open decisions only when its approving owner marks it so; it then supersedes their current versions. Switches apply at once to every decision.
- A correction after a deviation is a new version with a new approval and a new hand-off, never a resend of the earlier hand-off.
- The person who opened the case or supplied its triggering input cannot approve, consent to or reject it.

## Consequences

- An approval applies only to the version and content hash it names, which is the content the approver was shown.
- Supersession creates additional decision rounds when inputs change often; expiry times per decision type balance this.
- The client application must pass version, hash and option with every decision; the API enforces it with conditional requests.

## Alternatives considered

| Alternative | Reason not selected |
| --- | --- |
| Approval of a case rather than a version | Content could change after approval without a new decision |
| Silent refresh of an approved proposal | The approver would not have seen the new content |

---

Reviewed and curated with the help of AI.
