# 6. Decision log and observability

This document defines the logging framework: which records the solution keeps about its decisions, actions and evidence, where each record is stored, how integrity is protected, and how telemetry stays free of content. The framework is generic; use cases add event details, not new mechanisms.

## 6.1 Four kinds of records

| Record | Purpose | Content | Store | Integrity | Retention |
| --- | --- | --- | --- | --- | --- |
| Audit records | Verifiable history of every decision, action and boundary transfer | Identifiers, actor reference, event type, states, versions, evidence hashes, outcome codes | Local zone database, ledger tables (append-only) | Ledger with digests on write-once storage; hash chain per decision, action or case | Records policy of the decision type ([section 6.3](#retention-of-audit-records)) |
| Evidence content | What the decision was based on, as it was shown | Input snapshots, tool results, model interactions, cited excerpts, hand-off and read-back records | Local zone database, ordinary tables | Addressed by a salted hash of its canonical form; the hash is in the audit records | Per kind and decision type; deleted by a logged job |
| Run trace | Diagnosis of workflow runs | Steps, timings, budgets used, outcome codes, references to evidence | Operational store | Ordinary tables | Shorter, for example the life of the case plus a few months |
| Telemetry | Operations, performance, cost, alerting | Identifiers, event types, outcome codes, durations, counts, token usage | Azure Monitor, or local monitoring in disconnected operation | Platform controls | Platform retention |

Content (prompts, model outputs, documents, message bodies) appears only in evidence content. It never appears in audit records, run traces or telemetry.

## 6.2 Where records go

![Records and where they go](images/decision-log-flows.svg)

- Every service writes its audit records **in the same local transaction as its state change**. Because both are written in one transaction, neither is committed without the other. Every local deployment unit that writes audit records has insert-only rights on the audit record, evidence and run trace tables; no unit can update or delete them.
- The cloud zone keeps its own records in the exchange store and reports its transitions through the zone exchange. The boundary gateway appends them to the decision log once, keyed by idempotency key and report sequence number, with their original time stamps and a late-entry flag where applicable.
- Telemetry passes two filters: an allowlist in each service and an attribute filter in the collector.

### Records in the cloud zone

The cloud zone keeps its own records in the exchange store: screening results, extraction model interactions and candidate events as evidence with their own retention, original partner messages in the message archive, and audit records of cloud transitions in ledger tables of Azure SQL Database. Transitions that matter for a decision are reported to the decision log of the local zone through the zone exchange. Model calls in the cloud zone are stateless, but the abuse monitoring of Azure OpenAI may store flagged prompts and outputs for human review in the geography of the resource; apply for modified abuse monitoring where the data class requires it.

## 6.3 Audit records

### Fields

| Field | Content |
| --- | --- |
| `recordId`, `recordSequence` | Unique identifier; sequence assigned by the database, used for ordering and export |
| `chainId` | The decision, action or case whose hash chain the record belongs to |
| `recordedAt` | UTC time stamp; for late entries also `occurredAt` |
| `eventType` | From the event catalogue ([section 6.4](#64-event-catalogue)) |
| `zone` | `local` or `cloud` (origin of the transition) |
| `correlationId`, `caseId`, `runId`, `decisionId`, `version`, `actionId`, `messageId` | Identifiers that apply to the event |
| `actor` | Type (`person`, `workload`, `system`) and identifier. A person appears only through a pseudonymous actor reference; workloads and systems through their workload identity. Names are resolved when the record is read, for authorised roles only ([retention of audit records](#retention-of-audit-records)) |
| `fromState`, `toState` | For state transitions |
| `versions` | Versions of the agent specification, prompt, model, rule sets, schemas and release contract that applied |
| `evidence` | Hashes of the evidence items the event refers to |
| `outcome` | Outcome code, for example `approved`, `refused:manifest`, `committed-with-deviation` |
| `reportSequence` | For transitions reported by the cloud zone: the report sequence number per action |
| `previousHash`, `recordHash` | Hash of the previous record of the same chain; hash of this record's canonical form including `previousHash` |

```json
{
  "recordId": "ar-01J9Z6K3M4",
  "recordSequence": 48211,
  "chainId": "dec-9A04",
  "recordedAt": "2026-11-30T09:41:07.412Z",
  "eventType": "decision.approved",
  "zone": "local",
  "correlationId": "cor-7Q2M",
  "caseId": "case-5F1C",
  "decisionId": "dec-9A04",
  "version": 2,
  "actor": { "type": "person", "ref": "per-3K8W2QX7" },
  "fromState": "AwaitingDecision",
  "toState": "Approved",
  "versions": { "agent": "hello-explorer@1", "prompt": "hello-explorer-v1", "model": "reasoning:example-model@2026-01", "ruleSets": ["hello-limits@1.2.0"] },
  "evidence": ["sha256:3f1c...", "sha256:a9e0..."],
  "outcome": "approved",
  "previousHash": "sha256:77b2...",
  "recordHash": "sha256:0c5d..."
}
```

### Integrity

- Audit records are stored in **append-only ledger tables**. The database refuses updates and deletes, and the ledger detects changes to recorded history.
- **Database digests** are stored outside the database on write-once storage. In the local zone this is write-once storage on premises; because digests contain hashes only, an organisation may additionally store them in immutable Azure Blob Storage.
- A **hash chain** per decision, action or case (`chainId`, `previousHash`, `recordHash`) makes exported records verifiable outside the database. The previous hash is read when a record is inserted; transitions of one object are serialised by the service that owns it, so the chains do not serialise unrelated writes.
- A scheduled job verifies the ledger against its digests and checks the chains. A failed verification raises a security incident.

### Retention of audit records

Audit records carry identifiers, versions and hashes, not content, and are kept for the full records period of the decision type in one decision log database. Ledger tables do not allow rows to be updated or deleted, and a dropped ledger table keeps its data in the database. The design therefore keeps personal data out of the ledger instead of deleting it there ([ADR-0009](adr/ADR-0009-decision-log.md)):

- **Pseudonymous actor references.** A person appears in audit records only through an actor reference: a random identifier issued when the person first acts, not derived from the directory identity, one per person. The actor mapping (reference, directory object ID, issue date) is held in an ordinary table of the decision log database, outside the ledger, and is written in the same transaction as the first audit record that uses the reference. Workload and system identities are not personal data and are recorded directly.
- **Resolution.** The Decision API resolves actor references to names only for roles that may see them: approvers and committers for their own decisions, auditors and investigators. Every resolution by an auditor or investigator is recorded as `actor-reference.resolved`.
- **Erasure.** When the retention rule for person references ends, or an erasure obligation applies and no legal hold prevents it, a records manager erases the mapping entry, and an `actor-reference.erased` record with the reference and the rule is appended. The audit records and their hash chains stay complete and verifiable, but the solution can no longer attribute the actions to the person. Database backups keep the entry until they expire under their own retention.
- **Residual identifiability.** Systems of record keep their own audit trails, in which a commit carries the decision ID and the committing user. The data protection impact assessment covers re-identification through such records and their retention.

Where a records policy requires the physical deletion of audit records, a database per retention period that is retired as a whole remains an option; it must be checked against the ledger limitations before adoption.

## 6.4 Event catalogue

The catalogue fixes the event types. Use cases add details to the evidence, not new event types for existing transitions.

| Group | Event types |
| --- | --- |
| Intake | `signal.received`, `screening.completed`, `candidate.created`, `candidate.validated`, `candidate.rejected` |
| Case and run | `case.opened`, `case.updated`, `case.escalated`, `case.closed`, `run.started`, `run.completed`, `run.stopped`, `run.fallback` |
| Agent and tools | `model.called`, `tool.called`, `tool.refused`, `budget.exhausted`, `output.invalid`, `citations.failed` |
| Rules and calculations | `rules.evaluated`, `calculation.completed`, `calculation.not-assessed` |
| Proposal and decision | `proposal.versioned`, `proposal.superseded`, `decision.queued`, `decision.approved`, `decision.consented`, `decision.rejected`, `decision.rechecked`, `decision.expired`, `decision.escalated`, `decision.closed` |
| Hand-off and reconciliation | `handoff.issued`, `handoff.reissued`, `handoff.invalidated`, `readback.observed`, `reconciliation.recorded`, `reconciliation.reason-recorded`, `reconciliation.confirmed`, `deviation.disposed` |
| Non-binding actions | `action.requested`, `action.accepted`, `action.refused`, `action.unknown`, `action.status-queried`, `action.cancel-requested`, `action.cancelled`, `action.expired`, `action.converted` |
| Zone exchange | `exchange.sent`, `exchange.received`, `exchange.refused`, `exchange.duplicate`, `exchange.dead-lettered` |
| Configuration and models | `config.released`, `config.switched`, `model.changed`, `fallback.switched` |
| Retention | `evidence.deleted`, `legal-hold.set`, `legal-hold.released`, `actor-reference.erased` |
| Security | `access.denied`, `release.refused`, `injection.detected`, `self-approval.refused`, `actor-reference.resolved` |

Every model call produces a `model.called` record with the model role, model and version, token counts and the hash of the model interaction stored as evidence. Every tool call produces a `tool.called` or `tool.refused` record.

## 6.5 Evidence content

| Kind | Content | Typical retention driver |
| --- | --- | --- |
| Input snapshot | The values a run used, with source IDs and versions | Records policy of the decision |
| Tool result | The result as returned to the workflow | Records policy of the decision |
| Model interaction | Prompt version reference, the data passed, the output, the tool calls, token counts | Shorter period for interaction payloads; legal minimums for AI system logs |
| Cited excerpt | The excerpt as shown to the approver, with source ID and version | Records policy of the decision, so that decisions stay verifiable after a source is withdrawn |
| Rule evaluation detail | Facts and results per rule and option | Records policy of the decision |
| Hand-off and read-back | The hand-off record and the committed values read back | Records policy of the decision |

- **Addressing.** Each item is stored with a random salt under the hash of the salt and its canonical JSON form ([RFC 8785](https://www.rfc-editor.org/rfc/rfc8785)), written as `sha256:<hex>`. Retained content can always be checked against the hash in the audit records. The salt is deleted with the content, so that the hash of short content cannot be guessed after deletion.
- **Access.** Evidence content is readable only by named roles (for example approvers for their decisions, auditors and investigators), and the Decision API checks each reader's current rights against the access attributes of the cited sources.
- **Deletion.** A retention job deletes an item only when the longest retention of all records that reference it has ended, and appends an `evidence.deleted` record with the hash, the retention rule and the time. After deletion, the audit records still show what was decided, on which evidence, and when and why the content was removed.
- **Legal hold.** A records manager can set a hold on a case or decision type. Holds suspend deletion and are themselves logged.
- **Minimums.** Retention rules must respect legal minimums. For example, the EU AI Act requires deployers of high-risk AI systems to keep automatically generated logs under their control for at least six months, unless other law provides otherwise.

## 6.6 Run trace

The run trace records each step of a workflow run: step name, start and end, budgets consumed, outcome code and references to tool calls and evidence hashes. It contains no content. Client applications use it to show how a proposal came about, opening evidence items only where the reader may see them. Operators use it to diagnose failures without access to content.

## 6.7 Telemetry without content

All services emit OpenTelemetry traces, metrics and logs with correlation identifiers.

| Allowed | Not allowed |
| --- | --- |
| Identifiers: correlation, case, run, decision, action and message IDs | Prompts, completions, tool results, document text, message bodies |
| Event types and outcome codes | Free text of any kind, including exception messages from external systems |
| Durations, counts, sizes, token counts, cost estimates | Names, e-mail addresses or other personal data |
| Model role, model and version, rule-set and prompt versions | Values of business objects |
| Service, zone, environment, error class names | Secrets, tokens, connection strings |

- **Enforcement.** A logging library applies an allowlist of attribute names in every service. The collector applies a second attribute filter. Tests assert that exported telemetry contains only allowed attributes.
- **Agent framework.** Agent Framework and OpenTelemetry instrumentations can record prompts and completions when sensitive-data capture is enabled. Sensitive-data capture must stay disabled in every environment that processes real data.
- **Platform log collection.** Container insights collects metrics and inventory only; collection of container logs (standard output and error) is off for application namespaces, so that application logs reach the monitoring platform only through the filtered collector. Model servers run with request logging off.
- **Security alerts.** Some alert types can contain fragments of content, for example statement text in database alerts. The data owner reviews these alert types; those that can contain protected content stay in local security tooling.
- **Verification.** A test scans the exported monitoring tables of the test environment for attributes and strings outside the allowlist.
- **Export.** The cloud zone exports to Application Insights and Log Analytics through an Azure Monitor private link scope. The local zone exports through a collector with local buffering to Azure Monitor in connected operation, or to a local monitoring stack in disconnected operation.

### Metrics and alerts

| Metric | Use |
| --- | --- |
| Time from validated event to proposal, per decision type (percentiles) | Service level objective of the machine path |
| Proposals by outcome; approvals, rejections, supersessions, expiries | Flow health and acceptance |
| Deviations and conflicts after hand-off | Quality of hand-offs and data |
| Budget stops, tool refusals, invalid outputs, citation failures | Agent health |
| Screening holds, release refusals, access denials | Security signals |
| Outbox age, queue depth, dead-letter count | Exchange health |
| Tokens and cost per case, per model role | Cost control |
| Ledger verification result, digest upload age | Integrity of the decision log |

Alerts follow from the service level objectives and from the security signals; security signals also feed the SIEM ([security](09-security.md)).

## 6.8 Access, queries and export

| Role | Access |
| --- | --- |
| Approver | Audit records and evidence of the decisions routed to them, subject to source access checks; names of the actors in these decisions |
| Use-case owner | Aggregated statistics per decision type; no statistics per person |
| Auditor and investigator | Audit records and evidence content, read-only, with every access logged; resolution of actor references, each one logged |
| Records manager | Legal holds, retention reports and the erasure of actor references |
| Platform operator | Telemetry and run traces; no evidence content |

The Decision API offers read-only queries by correlation, case, decision or action, and an **audit export**: the audit records of a scope, the hash chain, the evidence hashes and the verification result as one signed bundle ([API reference](10-api-reference.md)).

## 6.9 Data model

```mermaid
erDiagram
    AUDIT_RECORD {
        string recordId
        long recordSequence
        string chainId
        datetime recordedAt
        string eventType
        string correlationId
        string actorType
        string actorRef
        string fromState
        string toState
        string outcome
        string previousHash
        string recordHash
    }
    EVIDENCE_ITEM {
        string hash
        string kind
        string dataClass
        string accessAttributes
        datetime storedAt
        string retentionRule
    }
    RUN_TRACE_STEP {
        string runId
        int step
        string name
        datetime startedAt
        int durationMs
        string outcome
    }
    ACTOR_MAPPING {
        string actorRef
        string directoryObjectId
        datetime issuedAt
    }
    LEDGER_DIGEST {
        long blockId
        string digest
        datetime storedAt
        string location
    }
    AUDIT_RECORD }o--o{ EVIDENCE_ITEM : "references by hash"
    RUN_TRACE_STEP }o--o{ EVIDENCE_ITEM : "references by hash"
    AUDIT_RECORD }o--|| LEDGER_DIGEST : "covered by"
    AUDIT_RECORD }o--o| ACTOR_MAPPING : "resolved through"
```

---

Reviewed and curated with the help of AI.
