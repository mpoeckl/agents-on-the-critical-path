# 6. Decision log and observability

This document defines the logging framework: which records the solution keeps about its decisions, actions and evidence, where each record is stored, how integrity is protected, and how telemetry stays free of content. The framework is generic; use cases add event details, not new mechanisms.

## 6.1 Four kinds of records

| Record | Purpose | Content | Store | Integrity | Retention |
| --- | --- | --- | --- | --- | --- |
| Audit records | Verifiable history of every decision, action and boundary transfer | Identifiers, actor reference, event type, states, versions, evidence hashes, outcome codes | Local zone database, ledger tables (append-only) | Ledger with digests on write-once storage; hash chain per decision, action or case | Records policy of the decision type ([section 6.3](#retention-of-audit-records)) |
| Evidence content | What the decision was based on, as it was shown | Input snapshots, tool results, model interactions, cited excerpts, decision records, hand-off and read-back records, messages received from the cloud zone | Local zone database, ordinary tables | Addressed by a salted hash of its canonical form; the hash is in the audit records | Per kind and decision type; deleted by a logged job |
| Run trace | Diagnosis of workflow runs | Steps, timings, budgets used, outcome codes, references to evidence | Operational store | Ordinary tables | Shorter, for example the life of the case plus a few months |
| Telemetry | Operations, performance, cost, alerting | Identifiers, event types, outcome codes, durations, counts, token usage | Azure Monitor, or local monitoring in disconnected operation | Platform controls | Platform retention |

Content (prompts, model outputs, documents, message bodies) appears only in evidence content. It never appears in audit records, run traces or telemetry.

## 6.2 Where records go

![Records and where they go](images/decision-log-flows.svg)

- Every service writes its audit records **in the same local transaction as its state change**. Because both are written in one transaction, neither is committed without the other. Each local deployment unit can append only the event types assigned to it in the [event catalogue](#64-event-catalogue), and can only insert evidence and run trace entries. No unit can update or delete them; only the retention job deletes evidence content and run trace entries ([section 6.5](#65-evidence-content)).
- The cloud zone keeps its own records ([records in the cloud zone](#records-in-the-cloud-zone)) and reports its transitions through the zone exchange. The boundary gateway appends them to the decision log once, keyed by idempotency key and report sequence number, with their original time stamps and a late-entry flag where applicable. They are reports of the cloud zone, not local observations ([zone exchange](07-zone-exchange.md#76-inbound-path-cloud-to-local)).
- Telemetry passes two filters, in each service and in the collector of its zone; both apply to every field and value ([section 6.7](#67-telemetry-without-content)).

### Records in the cloud zone

The cloud zone keeps its own records: screening results, extraction model interactions and candidate events as evidence in the exchange store, with their own retention; original partner messages in the message archive in Blob Storage, with a retention policy; and audit records of cloud transitions in ledger tables of Azure SQL Database. Transitions that matter for a decision are reported to the decision log of the local zone through the zone exchange. Model calls in the cloud zone are stateless, but the abuse monitoring of Azure OpenAI may store flagged prompts and outputs for human review in the geography of the resource; apply for modified abuse monitoring where the data class requires it. The append rights of [section 6.3](#integrity) apply to the audit records of the cloud zone in the same way. Cloud audit records and reports name workloads and partner partitions as actors, never persons; the identity of a portal user or mail sender stays with the message in the exchange store, under its retention.

## 6.3 Audit records

### Fields

| Field | Content |
| --- | --- |
| `recordId`, `recordSequence` | Unique identifier; sequence assigned by the database, used for ordering and export |
| `chainId` | The decision, action or case whose hash chain the record belongs to; for an event without one, the chain of the writing unit |
| `recordedAt` | UTC time stamp of the local write; for reported and late entries also `occurredAt`, as reported |
| `eventType` | From the event catalogue ([section 6.4](#64-event-catalogue)) |
| `zone` | `local` or `cloud` (origin of the transition). A `cloud` record states what the cloud zone reported; its actor and `occurredAt` are as reported |
| `correlationId`, `caseId`, `runId`, `decisionId`, `version`, `actionId`, `messageId` | Identifiers that apply to the event |
| `actor` | Type (`person`, `workload`, `system`) and identifier. A person appears only through a pseudonymous actor reference, recorded only by `decision-service` for the person it has authenticated. A `workload` is a deployment unit of the solution acting on its own (a timer, a recheck, an agent run, a dispatch), identified by its workload identity; for local records the database takes it from the writing unit. A `system` is an external system acting through the solution, such as a partner system, identified by its partition or system identifier as the receiving unit established it; a transition reported by the cloud zone keeps the actor it reported. Names are resolved when the record is read, for authorised roles only ([retention of audit records](#retention-of-audit-records)) |
| `subjectRef` | The object of an event that has no identifier field of its own: for `actor-reference.resolved` and `actor-reference.erased` the actor reference that was resolved or erased; for `legal-hold.set` and `legal-hold.released` the hold |
| `fromState`, `toState` | For state transitions |
| `versions` | Versions of the decision type, workflow definition, agent specification, prompt, model, rule sets, schemas and release contract that applied |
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
  "versions": { "decisionType": "hello-decision@1", "workflow": "hello-request@1", "agent": "hello-explorer@1", "prompt": "hello-explorer-v1", "model": "reasoning:example-model@2026-01", "ruleSets": ["hello-limits@1.2.0"] },
  "evidence": ["sha256:3f1c...", "sha256:a9e0..."],
  "outcome": "approved",
  "previousHash": "sha256:77b2...",
  "recordHash": "sha256:0c5d..."
}
```

### Integrity

- Audit records are stored in **append-only ledger tables**. The database refuses updates and deletes, and the ledger detects changes to recorded history.
- **Database digests** are stored outside the database on write-once storage. In the local zone this is write-once storage on premises; because digests contain hashes only, an organisation may additionally store them in immutable Azure Blob Storage.
- A **hash chain** per decision, action or case (`chainId`, `previousHash`, `recordHash`) makes exported records verifiable outside the database. The previous hash is read when a record is inserted; transitions of one object are serialised by the service that owns it, so the chains do not serialise unrelated writes. The database refuses a second record with the same predecessor in a chain, so that concurrent writers cannot fork it; the refused writer retries on the new head.
- **Append rights.** The database refuses a record whose event type is not assigned to the writing unit, or whose chain is not the one that `chainId` defines for the event. The ledger records the database login of every transaction. The ledger shows that recorded history is unchanged; the append rights decide who may add to it.
- A scheduled job verifies the ledger against its digests, checks the chains and compares the login that wrote each record with the units assigned to its event type. A failed verification raises a security incident.

The ledger digest claim also has a binding Job that mounts it at deployment. A claim used only by a scheduled job stays pending on storage classes that bind on first use, leaving a release whose objects Flux waits for non-compliant until the first schedule. The binding Job gives the claim a consumer at deployment.

### Retention of audit records

Audit records carry identifiers, versions and hashes, not content, and are kept for the full records period of the decision type in one decision log database. Ledger tables do not allow rows to be updated or deleted, and a dropped ledger table keeps its data in the database. The design therefore records persons in the ledger only through pseudonymous actor references, whose mapping can be erased, instead of deleting ledger rows ([ADR-0009](adr/ADR-0009-decision-log.md)):

- **Pseudonymous actor references.** A person appears in audit records only through an actor reference: a random identifier issued when the person first acts, not derived from the directory identity, one per person. The actor mapping (reference, directory object ID, issue date) is held in an ordinary table of the decision log database, outside the ledger, and is written in the same transaction as the first audit record that uses the reference. Workload and system identities are not personal data and are recorded directly. Actor references are pseudonymous personal data while a person can still be identified, through the mapping or by other means; the records of processing cover them.
- **Resolution.** The Decision API resolves actor references to the directory object ID of the person, from which a client application shows the name, only for roles that may see them: approvers and committers for their own decisions, and auditors. Every resolution is recorded as `actor-reference.resolved`.
- **Erasure.** When the retention rule for person references ends, or an erasure obligation applies and no legal hold prevents it, a records manager erases the mapping entry, and an `actor-reference.erased` record with the reference and the rule is appended. The audit records and their hash chains stay complete and verifiable, but the solution can no longer attribute the actions to the person. Database backups keep the entry until they expire under their own retention.
- **Residual identifiability.** Systems of record keep their own audit trails, in which a commit carries the hand-off ID and the committing user. The data protection impact assessment covers re-identification through such records and their retention.

Where a records policy requires the physical deletion of audit records, a database per retention period that is retired as a whole remains an option; it must be checked against the ledger limitations before adoption. A database is retired only when no legal hold covers any of its records, and the retirement is recorded in the decision log that remains.

## 6.4 Event catalogue

The catalogue fixes the event types. Use cases add details to the evidence, not new event types for existing transitions.

| Group | Event types | Written by |
| --- | --- | --- |
| Intake | `signal.received`, `screening.completed`, `candidate.created`, `candidate.validated`, `candidate.rejected` | `workflow-host`; cloud intake in the cloud ledger, and through `boundary-gateway` where an intake report type is configured |
| Case and run | `case.opened`, `case.updated`, `case.escalated`, `case.closed`, `run.started`, `run.completed`, `run.stopped`, `run.fallback` | `workflow-host` for all but `run.started`; `evaluation-runner` for `case.opened`, `run.completed` and `run.stopped` of its evaluation runs; `decision-service` for `run.started`, `case.escalated` and `case.closed` |
| Agent and tools | `model.called`, `tool.called`, `tool.refused`, `budget.exhausted`, `output.invalid`, `citations.failed` | `workflow-host` for all but `tool.*`; `evaluation-runner` for `model.called`, `budget.exhausted`, `output.invalid` and `citations.failed` of its evaluation runs; `tool-gateway` for `tool.*` and `budget.exhausted` |
| Rules and calculations | `rules.evaluated`, `calculation.completed`, `calculation.not-assessed` | `tool-gateway` |
| Proposal and decision | `proposal.versioned`, `proposal.superseded`, `decision.queued`, `decision.approved`, `decision.consented`, `decision.rejected`, `decision.rechecked`, `decision.expired`, `decision.escalated`, `decision.closed` | `decision-service` |
| Hand-off and reconciliation | `handoff.issued`, `handoff.invalidated`, `readback.observed`, `reconciliation.recorded`, `reconciliation.reason-recorded`, `reconciliation.confirmed`, `deviation.disposed` | `decision-service` |
| Non-binding actions | `action.requested`, `action.accepted`, `action.refused`, `action.unknown`, `action.status-queried`, `action.cancel-requested`, `action.cancelled`, `action.expired`, `action.converted` | `action-executor`; `workflow-host` for `action.requested`; `decision-service` and `workflow-host` for `action.cancel-requested`; actions of the cloud zone through `boundary-gateway`, which also appends `action.unknown` for a request to a partner that the periodic report leaves unmatched |
| Zone exchange | `exchange.sent`, `exchange.received`, `exchange.refused`, `exchange.duplicate`, `exchange.expired`, `exchange.dead-lettered` | `boundary-gateway`; also `workflow-host` for `exchange.dead-lettered` of the inbox entries it processes ([section 7.6](07-zone-exchange.md#76-inbound-path-cloud-to-local)) |
| Configuration and models | `config.released`, `config.switched`, `model.changed`, `fallback.switched` | `decision-service` for `config.released` and `config.switched`; `workflow-host` for `model.changed` and `fallback.switched`; `evaluation-runner` for `model.changed` of its evaluation runs; events of the cloud zone through `boundary-gateway` |
| Retention | `evidence.deleted`, `legal-hold.set`, `legal-hold.released`, `actor-reference.erased` | Retention job for `evidence.deleted`; `decision-service` for the others |
| Security | `access.denied`, `release.refused`, `injection.detected`, `self-approval.refused`, `actor-reference.resolved` | `decision-service` for `access.denied`, `self-approval.refused` and `actor-reference.resolved`; `boundary-gateway`, `decision-service` and `workflow-host` for `release.refused`; `injection.detected` only by cloud intake: in the cloud ledger, and through `boundary-gateway` where an intake report type is configured |

The column "Written by" lists the only units that may append each event type ([integrity](#integrity)); `boundary-gateway` appends events of other groups only as reports of the cloud zone. In the cloud zone, the cloud instances of `workflow-host` and `action-executor` append their types, `exchange-relay` the zone exchange types and `action.expired` of requests that expire there, and `partner-exchange` `signal.received` for partner messages and `action.accepted` and `action.refused` for answers to requests, to the cloud ledger. As reports of the cloud zone, `boundary-gateway` appends to the local decision log only the event types that the cloud zone may report. Every model call produces a `model.called` record with the model role, the model and version as reported by the endpoint (the configured deployment where the endpoint reports none) and the hash of the model interaction stored as evidence, which holds the token counts; tokens per case and per model role are also reported as metrics ([metrics and alerts](#metrics-and-alerts)); a call whose endpoint reports another model than the one its model role names also produces a `model.changed` record. Every tool call produces a `tool.called` or `tool.refused` record. `access.denied` records each refusal of an authenticated request on an existing resource (403), except an attempted self-approval, recorded as `self-approval.refused`.

## 6.5 Evidence content

| Kind | Content | Typical retention driver |
| --- | --- | --- |
| Input snapshot | The values a run used, with source IDs and versions | Records policy of the decision |
| Tool result | The result as returned to the workflow | Records policy of the decision |
| Model interaction | Prompt version reference, the data passed, the output, the tool calls, token counts | Shorter period for interaction payloads; legal minimums for AI system logs |
| Cited excerpt | The excerpt as shown to the approver, with source ID and version | Records policy of the decision, so that decisions stay verifiable after a source is withdrawn |
| Rule evaluation detail | Facts and results per rule and option | Records policy of the decision |
| Decision record | Proposal versions and the commands of persons on them (approvals, consents, rejections, reasons, dispositions, confirmations), as recorded | Records policy of the decision |
| Hand-off and read-back | The hand-off record and the committed values read back | Records policy of the decision |
| Exchange message | A message received from the cloud zone, as received ([section 7.6](07-zone-exchange.md#76-inbound-path-cloud-to-local)) | Records policy of the case it starts or updates; until then, the replay horizon |
| Screening result | The result of screening a partner message in the cloud zone, without the message | As for the message archive ([records in the cloud zone](#records-in-the-cloud-zone)) |

- **Addressing.** Each item is stored with a random salt under the hash of the salt and its canonical JSON form ([RFC 8785](https://www.rfc-editor.org/rfc/rfc8785)), written as `sha256:<hex>`. Retained content can always be checked against the hash in the audit records. The salt is deleted with the content, so that the hash of short content cannot be guessed after deletion.
- **Access.** Evidence content is readable only by named roles (approvers for their decisions and auditors). The Decision API checks each reader's current rights against the label of generated content, derived from every input of its run, and against the access attributes of the cited sources ([access scope](04-agent-and-rules-framework.md#413-access-scope)).
- **Deletion.** A retention job deletes an item and its salt when the retention rules of every decision and kind that use it have ended and no legal hold covers it, and appends an `evidence.deleted` record with the hash, the retention rule and the time. The hash in an audit record does not extend the retention of the content. An item belongs to at most one case and decision type: a later decision of the same case and type that cites it extends its retention, which is never shortened, and other cases and decision types store their own copy. The job runs under its own database login, the only one that may delete evidence content and run trace entries, and checks holds in the same transaction as each deletion.
- **What remains.** After deletion, the audit records still show which decision, version and outcome were recorded, by which actor reference, when, under which versions and with which evidence hashes, and when and why content was removed. They no longer show the deleted values or texts, and the hash can no longer be checked against any copy. For example, seven months after a decision whose type keeps model interactions for six months, the model interaction is deleted; its `model.called` record keeps the model, versions, token counts and hash, while the proposal version, the approval and the hand-off stay readable.
- **Legal hold.** A records manager can set a hold on a case or on a decision type, which covers all its versions. Holds suspend deletion and erasure and are themselves logged: `legal-hold.set` and `legal-hold.released` name the hold in `subjectRef` and its scope in `caseId` or, for a decision type, in `versions.decisionType` without a version.
- **Restore.** Before a restored database is used, the retention job runs, and the records manager re-applies erasures of actor references made after the restore point.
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

- **Enforcement.** A logging library in every service and the collector of each zone apply an allowlist to every field of a signal, not only to attribute names:
  - span names, event names, log bodies and status descriptions are fixed codes, never built from data;
  - each attribute value must match the type and format allowed for its name;
  - HTTP and database instrumentation records route templates and operation names, never paths with values, query strings, headers or statement text;
  - exceptions export only their error class name;
  - baggage is not propagated, and resource attributes come from deployment configuration;
  - where the collector cannot filter the attributes of individual span links, it removes every link of a span and counts the span as a violation; the span itself is exported without its links.

  Identifiers received from clients or partners are used only if they match the format of generated identifiers; otherwise the service generates its own. Anything outside the allowlist is dropped and counted.
- **Agent framework.** Agent Framework and OpenTelemetry instrumentations can record prompts and completions when sensitive-data capture is enabled. Sensitive-data capture must stay disabled in every environment that processes real data.
- **Platform log collection.** Container insights collects metrics and inventory only; collection of container logs (standard output and error) is off for application namespaces, so that application logs reach the monitoring platform only through the filtered collector. In the cloud zone, the Container Apps environment keeps system logs only; console output is not collected. Console lines of the services are content-free as well: the `Readiness failed:` and `Configuration load failed:` lines name only checks, loading steps and error classes; they are read from the console output of the container, which is not collected. Model servers run with request logging off.
- **Security alerts.** Some alert types can contain fragments of content, for example statement text in database alerts. The data owner reviews these alert types; those that can contain protected content stay in local security tooling.
- **Verification.** A test sends canary values through every field (log bodies, span names, status descriptions, attribute values, URLs, exceptions, console output) and scans the exported monitoring tables of the test environment for them and for fields outside the allowlist. Azure Monitor adds columns that it derives from each record, such as the number of records represented, the kind of span or a binning of its duration; the scan accepts them when their values have the documented form, and a derived name only when it is an allowed span name or the name of the span itself. Any other populated column is a finding, because it would carry exported data that the allowlist does not name. Empty values carry no data.
- **Deployment diagnostics.** Azure operations and Tier B diagnostics use the same content-free rule. Result rows contain fixed step names, statuses and outcome codes; diagnostics may show resource states and masked identifiers or addresses, never prompts, message bodies, credentials or container secrets. Continuation markers contain a validated run command and no Azure result data. A continuation is dispatched only after the script has checked the marker, active workflow runs and the continuation limit.
- **Audit delivery evidence.** Kubernetes audit events are operational telemetry and are not the decision log. On AKS enabled by Azure Arc, evidence of collection requires both the deployed diagnostic setting and delivered records in the resource-specific table. The site template explicitly enables `kube-audit-admin` with a `Dedicated` Log Analytics destination, but that template configuration is not evidence that a run independently observed and delivered events. Installing `Microsoft.AKSArc.AzureMonitor` alone does not establish collection or delivery. Diagnostic reports therefore identify the setting, category or category group, destination and workspace, and corroborate them with table evidence.

  An accurate category response of `none` means that the setting has no enabled log categories. That is a different result from the earlier 14 December 2026 CLI report, which was unreliable because the parser could not handle the response shape and therefore must not be used as evidence that no category was enabled. Separate workspace observations on that date showed write operations in `ArcK8sAuditAdmin` and empty results in `ArcK8sControlPlane` and `ArcK8sAudit`. Those table observations are independent evidence, distinct from the diagnostic category response; they do not turn the old `none` report into proof of absence.
- **Export.** By default, each zone runs a collector and exports only through it: the cloud zone to Application Insights and Log Analytics through an Azure Monitor private link scope, the local zone with local buffering to Azure Monitor in connected operation, or to a local monitoring stack in disconnected operation. Services hold no connection string of the monitoring platform.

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
| Committer | Names of the actors in the decisions handed off to them |
| Use-case owner | Aggregated statistics per decision type; no statistics per person |
| Auditor (investigators act under this role) | Audit records and evidence content, read-only, every request in the request telemetry; resolution of actor references, each one recorded in the decision log |
| Records manager | Legal holds, retention reports and the erasure of actor references |
| Operator | Telemetry and run traces; no evidence content |

The Decision API offers read-only queries by correlation, case, decision or action, and an **audit export**: one signed bundle for a scope as of a stated time ([API reference](10-api-reference.md)).

| Element | Content |
| --- | --- |
| Scope and as-of time | The query that defines the records, and the time up to which they are included |
| Records | All audit records of the scope up to the as-of time, in `recordSequence` order, with their evidence hashes; no evidence content |
| Chains | For each chain: the first and the last record, the number of records and the hash of the last record (the chain head at the as-of time) |
| Ledger anchor | The latest database digest that covers the records, with its location on write-once storage; later records are listed as not yet covered |
| Verification | Result and time of the ledger and chain verification for the scope |
| Signature | Over the whole bundle, with the export key of the decision log, named by its key ID; only the export function can use the key |

The bundle shows that the listed records are unchanged and that each chain is complete up to its head at the as-of time. It does not show that the recorded claims are true, and it contains no content.

## 6.9 Data model

```mermaid
erDiagram
    accTitle: Data model of the decision log
    accDescr: Audit records and run trace steps reference evidence items by hash. Ledger digests cover the audit records. Each audit record carries its chain, sequence, time, event type, correlation, actor reference, states, outcome and the previous and own record hash, and its actor reference is resolved through the actor mapping. Evidence items carry their hash, kind, data class, access attributes, storage time and retention rule.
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
