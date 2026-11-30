# ADR-0009: Decision log with audit records apart from evidence content

| Item | Value |
| --- | --- |
| Status | Proposed |
| Date | 30 November 2026 |
| Principles | P07, P11 |

## Context

Every decision and action must be verifiable later: what was proposed, on which evidence, with which model, prompt and rule versions, who decided, what was committed. Evidence content such as prompts, model outputs and cited excerpts may contain sensitive data and is subject to retention limits, while the audit history must never change. Monitoring platforms are often operated by other teams or reside outside the local zone.

## Decision

- The **decision log** has two parts in the local zone database:
  - **Audit records** in append-only ledger tables: one record per transition, with identifiers, actor, states, versions, the hash of each referenced evidence item and the hash of the previous record of the same decision, action or case. Records are never updated or deleted. Database digests are stored on write-once storage.
  - **Evidence content** in ordinary tables: input snapshots, tool results, model interactions and cited excerpts, each addressed by a salted hash of its canonical form, with its own retention period. Deletion runs as a logged job that appends a deletion record.
- A **run trace** in the operational store records the steps, timings and outcome codes of each workflow run for diagnosis.
- **Telemetry** (OpenTelemetry metrics, traces and logs) carries identifiers and operational measures only. A logging library enforces an allowlist of attributes, and tests check it.
- The cloud zone keeps its own exchange records and reports transitions to the local zone, where they are appended to the decision log once, by key.

## Consequences

- History stays verifiable after evidence content has expired: the audit records still show what was decided, on which evidence hash, and when and why the content was removed.
- Content is filtered out before telemetry leaves the zone that processed it.
- Investigations use the decision log for content and the monitoring platform for metadata.
- Ledger tables keep every row version, so content with a retention limit must not be stored in them.

## Alternatives considered

| Alternative | Reason not selected |
| --- | --- |
| Logging prompts and outputs to the monitoring platform | Content would leave the local zone or reach operators without a need to know |
| Evidence content in ledger tables | Could never be deleted when its retention ends |
| Separate audit product | Possible, but a second store breaks the single local transaction of state change and log entry |

---

Reviewed and curated with the help of AI.
