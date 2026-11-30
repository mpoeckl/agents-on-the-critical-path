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
  - **Audit records** in append-only ledger tables: one record per transition, with identifiers, an actor reference, states, versions, the hash of each referenced evidence item and the hash of the previous record of the same decision, action or case. Records are never updated or deleted. Database digests are stored on write-once storage. Each deployment unit can append only the event types assigned to it; the ledger records the writing login, and verification checks it.
  - **Evidence content** in ordinary tables: input snapshots, tool results, model interactions and cited excerpts, each addressed by a salted hash of its canonical form, with its own retention period. Deletion runs as a logged job that appends a deletion record.
- **Pseudonymous actor references.** Persons appear in audit records only through a random actor reference. The mapping to the directory identity is held outside the ledger, is resolved only for authorised roles, and is erased when the retention rule for person references ends. The decision log stays in one database.
- A **run trace** in the operational store records the steps, timings and outcome codes of each workflow run for diagnosis.
- **Telemetry** (OpenTelemetry metrics, traces and logs) carries identifiers and operational measures only. The services and the collector of each zone apply an allowlist of fields and value formats to every signal, and tests check it with canary values.
- The cloud zone keeps its own exchange records and reports transitions to the local zone, where they are appended to the decision log once, by key.

## Consequences

- History stays verifiable after evidence content has expired: the audit records still show which decision and outcome were recorded, by which actor, when, under which versions and with which evidence hashes, and when and why content was removed. The deleted values and texts are no longer available.
- Ledger tables show that recorded history is unchanged, not that a record is true; the append rights per unit limit who can add records.
- Content is filtered out before telemetry leaves the zone that processed it.
- Investigations use the decision log for content and the monitoring platform for metadata.
- Ledger tables keep every row version, so content with a retention limit must not be stored in them.
- Erasing an actor mapping removes the link to the person without touching the ledger; the hash chains stay verifiable.
- Actor references remain pseudonymous personal data while a person can still be identified; the records of processing and the data protection impact assessment cover them.
- Every read path that shows names resolves actor references and logs resolutions by auditors.

## Alternatives considered

| Alternative | Reason not selected |
| --- | --- |
| Logging prompts and outputs to the monitoring platform | Content would leave the local zone or reach operators without a need to know |
| Evidence content in ledger tables | Could never be deleted when its retention ends |
| Separate audit product | Possible, but a second store breaks the single local transaction of state change and log entry |
| Directory identities of persons in audit records | Ledger rows cannot be deleted, so personal data would stay for the full records period without a way to erase it |
| A database per retention period, retired as a whole | Allows physical deletion, but decisions span periods, more databases must be operated, and the operational state must move with them to keep the single transaction; kept as an option where a records policy requires it |

---

Reviewed and curated with the help of AI.
