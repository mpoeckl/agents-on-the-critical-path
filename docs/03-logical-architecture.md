# 3. Logical architecture

This document describes the solution independently of products: its context, the two hosting zones, the data classes and their placement, the building blocks and their deployment units, the information model and an end-to-end flow. The realisation with Azure services follows in [Azure architecture](08-azure-architecture.md).

## 3.1 System context

![Reference architecture at a glance](images/architecture-overview.svg)

- The solution sits between the people who coordinate the work and the systems of record. It reads from the systems of record, proposes, routes decisions and reconciles commits. People commit binding changes.
- External partners reach only the cloud zone: partner systems through APIs, partner staff through a portal or a dedicated mailbox.
- The solution has no connection to industrial control, protection or safety systems. Information about them reaches the solution only through business systems of record.
- A shared management plane provides identity, hybrid management, monitoring, security operations and policy for both zones. For the local zone, it is an administrative channel and a destination for telemetry without content ([Azure architecture](08-azure-architecture.md#85-planes-between-the-local-zone-and-azure)).

## 3.2 Hosting zones

| Zone | Location | Data classes | Hosts | Connected parties |
| --- | --- | --- | --- | --- |
| Local zone (protected) | Operator data centres, on Azure Local | All classes that the solution processes | Every building block that processes data which must stay under the operator's control | Internal users over the operator network; systems of record |
| Cloud zone (exchange) | Azure region chosen for the required data boundary | Only classes released for the cloud | Partner exchange, intake and screening, cloud model endpoints for released data, exchange store and queues, notifications | Partners over the internet; e-mail and chat platform |

Four rules govern the zones:

- **Placement rule.** A building block runs in the cloud zone only if every data item it processes is released for the cloud. Otherwise it runs in the local zone. Blocks that run in both zones are separate instances of the same image.
- **Connection rule.** The local zone opens every connection to the cloud zone. No component of the cloud zone can open a connection into the local zone.
- **Exchange rule.** Only allowlisted message types cross the boundary. Messages from the local zone carry only values released for the cloud zone, and no free text ([zone exchange](07-zone-exchange.md)).
- **Management rule.** Both zones are administered from one management plane. It sends administrative commands to the local zone and receives telemetry without content; its use is restricted and audited.

## 3.3 Data classes and placement

The reference architecture uses four generic data classes. Each adopting organisation maps them to its own classification scheme.

| Class | Typical content | Local zone | Cloud zone | Key controls |
| --- | --- | --- | --- | --- |
| DC1 Internal | Schedules, progress, status of resources, general guidance | Yes | Yes | Role-based access |
| DC2 Confidential | Contracts, prices, partner availability and messages, names and roles of staff | Yes | Yes, with partitioning per partner and customer-managed keys | Partitioning, minimisation, encryption with customer-managed keys |
| DC3 Protected | Technical data that must stay under the operator's control, for example detailed procedures, design data, export-controlled information | Yes | No | Access attributes, access filter before retrieval, release contract at the boundary, keys in the operator's HSMs |
| DC4 Special category | Health data and other special categories of personal data | Not processed unless an extension is approved | No | Data protection impact assessment, eligibility status instead of the data itself |

Content that must never be processed (for example classified information or control system data) has no interface into the solution.

Generated content (proposals, drafts, summaries, cached results) carries a label derived from every input of its run; citations never lower it ([access scope](04-agent-and-rules-framework.md#413-access-scope)).

## 3.4 Building blocks

![Building blocks by layer and hosting zone](images/building-blocks.svg)

| Building block | Responsibility | Zone |
| --- | --- | --- |
| Decision API and events | Interface for client applications: cases, proposals, decisions, hand-offs, evidence, decision-log queries, event stream | Local |
| Notification service | Tells a person that a decision waits, with a link and no content, through chat or e-mail | Cloud |
| Decision service | Run registration with signed run tokens, proposal versions, approver resolution, version-bound approvals, supersession, expiry, re-check, hand-off and reconciliation ([protocol](05-decision-and-action-protocol.md)) | Local |
| Workflow host | Deterministic workflows with checkpoints; hosts the bounded agents | Both |
| Signal intake | Turns the change feeds of systems of record, read through `connector-host` into the inbox, and partner messages into candidate events; validates candidates in the local zone | Both |
| Bounded agents | Choose tools and arguments within a manifest; nominate candidates; explain and draft ([framework](04-agent-and-rules-framework.md)) | Both |
| Retrieval and evidence | Index of approved documents with versions and access attributes; access filter before the search; citations | Local |
| Model endpoints | Language and embedding models behind one OpenAI-compatible interface per zone | Both |
| Tool gateway | Enforces the tool manifest of each agent, or in a run without an agent the tools of the workflow definition, the access scope of the run and the budgets; logs every tool call | Both |
| Rules service | Versioned rule sets with owners; results pass, warning, fail or not assessed | Both |
| Calculation adapters | Calls to domain engines (for example a scheduling engine) on scenario copies; dates, quantities and costs | Local |
| Operational store | Working state: events, cases, runs with input snapshots, proposal status, action states | Local |
| Decision log | Append-only audit records and evidence content with its own retention ([decision log](06-decision-log-and-observability.md)) | Local |
| Exchange store | Partner data, the cloud outbox and inbox, the message archive | Cloud |
| Configuration | Workflow definitions, rule sets, decision types, approver mapping, prompts, model roles, message schemas, release contracts; source control with a runtime copy in each zone | Both |
| System-of-record connectors | Read interfaces, validation of the references and sender of a candidate, change feeds and read-back of committed changes; no commit credentials | Local |
| Action executor | Non-binding actions (request, cancel, status) under its own identity with idempotency keys | Local; optional instance in the cloud zone for partner-side actions |
| Boundary gateway | The only path between the zones: opens every connection, applies schema validation and the release check | Local |
| Exchange queues and relay | Queues per message type and direction; the relay dispatches the cloud outbox and applies inbound messages to the exchange store | Cloud |
| Partner exchange | Partner APIs, portal and mailbox intake, partitioned per partner | Cloud |
| Guardrails and evaluation | Input screening, output schema and citation checks, evaluation runner | Both |

## 3.5 Deployment units

Building blocks are grouped into deployment units. A block gets its own unit where a trust boundary, a different scaling pattern or an independent lifecycle requires it.

| Deployment unit | Building blocks | Zone | Reason for a separate unit |
| --- | --- | --- | --- |
| `decision-service` | Decision API and events, decision service | Local | Serves users and holds the decision state |
| `workflow-host` | Workflow host, signal intake, bounded agents, runtime guardrails | Both | Processes untrusted content and model output; holds no credentials for systems of record or actions |
| `tool-gateway` | Tool gateway, rules service, calculation adapters, retrieval | Both | Enforces manifests and access filters outside the agent runtime; rule sets are released on their own. Rule sets for safety-relevant functions run in their own unit so that they can be qualified independently |
| `connector-host` | System-of-record connectors | Local | Holds the read credentials of the systems of record |
| `action-executor` | Action executor | Local (cloud optional) | Holds the only identity that can call action interfaces |
| `boundary-gateway` | Boundary gateway | Local | Holds the only local identity for the exchange queues |
| `exchange-relay` | Exchange relay | Cloud | Dispatches the cloud outbox; applies inbound messages to the exchange store |
| `partner-exchange` | Partner exchange backend and mailbox intake | Cloud | Internet-facing through the partner gateway; partitioned per partner |
| `notification-service` | Notification service | Cloud | Own permissions for Teams activity feed notifications and e-mail, with a link only |
| `evaluation-runner` | Evaluation part of guardrails and evaluation | Local | Batch workload; runs without action tools and without hand-offs |
| Platform services | Model serving, databases, queues, registry, monitoring | Both | Operated by the platform team with their own lifecycle |

## 3.6 Information model

Systems of record stay authoritative for operational data. The solution owns events, cases, runs, proposals, decisions and actions, and it keeps input snapshots and cited excerpts only as evidence.

```mermaid
erDiagram
    accTitle: Information model of the solution
    accDescr: A signal is interpreted as at most one candidate event, which is validated as at most one validated event. Validated events open or update a case. A case has runs and holds actions. A run evaluates options and produces at most one proposal version. Proposal versions belong to a decision, which requires approvals. Each proposal version is handed off as at most one hand-off, which is reconciled by reconciliation records. Audit records reference evidence items by hash.
    SIGNAL ||--o| CANDIDATE_EVENT : "interpreted as"
    CANDIDATE_EVENT ||--o| VALIDATED_EVENT : "validated as"
    VALIDATED_EVENT }o--|| CASE : "opens or updates"
    CASE ||--o{ RUN : "has"
    RUN ||--o{ OPTION : "evaluates"
    RUN ||--o| PROPOSAL_VERSION : "produces"
    PROPOSAL_VERSION }o--|| DECISION : "belongs to"
    DECISION ||--o{ APPROVAL : "requires"
    PROPOSAL_VERSION ||--o| HANDOFF : "is handed off as"
    HANDOFF ||--o{ RECONCILIATION : "is reconciled by"
    CASE ||--o{ ACTION : "holds"
    AUDIT_RECORD }o--o{ EVIDENCE_ITEM : "references by hash"
```

| Object | Authoritative owner | Held in the solution | Changes |
| --- | --- | --- | --- |
| Plans, orders, resources, assets, contracts, documents | Their systems of record | References with versions; values used by a run in its input snapshot | Changed by people in the system of record; non-binding actions are the only writes of the solution |
| Signal, candidate event, validated event | The solution (signal intake) | Operational store; original partner messages in the cloud message archive | Signal and candidate are immutable; only a validated event starts a workflow |
| Case | The solution: opened and updated by the workflow host, or for an evaluation run opened by the evaluation runner; escalated and closed by the decision service | Operational store | Status changes; one case per issue |
| Run and input snapshot | The solution | Operational store; hash in the decision log | Immutable |
| Option and rule results | The solution | Operational store and decision log | Immutable per run |
| Proposal version | The solution (decision service) | Each version in the decision log; current status in the operational store | Versions are immutable; the current proposal is the latest version that is not superseded |
| Decision, approval, hand-off, reconciliation | The accountable person; recorded by the decision service | Decision log | Immutable |
| Non-binding action | The solution and the counterparty | State in the store of the executing zone; every transition in the decision log | One idempotency key per action |
| Evidence item | The owner of the source; the excerpt as shown is kept by the solution | Evidence content of the decision log, addressed by hash | Immutable; deleted when its retention ends, with a deletion record |

**Concurrent cases.** Several cases can affect the same objects. Each proposal records the base versions of the objects it would change. When the read-back observes the commit of a decision on those objects, every open proposal version that relies on an older base version and has no reconciliation outcome yet is superseded and recalculated; proposals on other objects continue.

## 3.7 End-to-end flow

The two diagrams below follow a partner message from the cloud zone to a reconciled commit; step numbers continue from the first to the second. A change detected through the change feed of a system of record enters at step 7 and follows the same path, without the cloud zone; a change that carries the reference of a hand-off is the commit of that hand-off and is left to the read-back of its decision ([supersession](05-decision-and-action-protocol.md#52-decision-lifecycle)).

```mermaid
sequenceDiagram
    accTitle: End-to-end flow, part 1, from a partner message to a proposal version
    accDescr: In the cloud zone, intake screens a partner message, extracts a candidate event as data and writes it to the outbox for the exchange queues. The boundary gateway in the local zone opens the connection, receives the candidate and commits the receipt in the inbox. The workflow takes the candidate as untrusted input, checks its references and sender against the system of record, runs the agent step through the tool gateway, has the options evaluated and ranked, and submits a proposal version with evidence and hash to the decision service.
    autonumber
    participant PA as Partner
    participant CI as Cloud intake
    participant Q as Exchange queues
    participant BG as Boundary gateway
    participant WF as Workflow and agent
    participant TG as Tool gateway and rules
    participant DS as Decision service
    PA->>CI: Message or API call
    CI->>CI: Screen, extract candidate event as data
    CI->>Q: Candidate event (outbox)
    BG->>Q: Receive (local zone opens the connection)
    BG->>BG: Envelope and schema, receipt in the inbox
    WF->>BG: Take the candidate from the inbox (untrusted input)
    WF->>TG: Check references and sender against the system of record
    WF->>TG: Agent step: tool calls within the manifest
    WF->>TG: Evaluate nominated options and rank them
    WF->>DS: Proposal version with evidence
```

```mermaid
sequenceDiagram
    accTitle: End-to-end flow, part 2, from the proposal version to a reconciled commit
    accDescr: The decision service queues the proposal version to the accountable approver, whose approval is bound to the version and hash. It re-checks sources and rules and hands the approved values with the hand-off ID to the committer, who commits in the system's own interface. The decision service reads the change back by hand-off ID through the read connector, receives it with time, author and versions, and reconciles it with the approval.
    autonumber 11
    participant DS as Decision service
    participant AP as Approver
    participant CM as Committer
    participant CH as Read connector
    participant SR as System of record
    DS->>AP: Queued to the accountable approver
    AP->>DS: Approval bound to version and hash
    DS->>DS: Re-check sources and rules
    DS->>CM: Hand-off with approved values and its ID
    CM->>SR: Commit in the system's own interface
    DS->>CH: Read back by hand-off ID
    CH->>SR: Read the committed change
    CH-->>DS: Committed change with time, author and versions
    DS->>DS: Reconcile with the approval
```

| Step | Zone | What happens |
| --- | --- | --- |
| 1 to 3 | Cloud | The partner exchange receives the message. Intake screens it before a model reads it, passes it to the extraction model as delimited data and writes a candidate event to the outbox. The relay sends it to its queue. |
| 4 and 5 | Local | The boundary gateway receives the candidate, validates envelope and schema and commits the receipt in the inbox before it completes the message. Content from the cloud zone is untrusted. |
| 6 and 7 | Local | The workflow takes the candidate from the inbox and, before any run is opened, checks its references and sender against the system of record through the validation tool of its workflow definition, in its own transaction and outside any queue lock. Only a validated event opens or updates a case; the facts it reports stay reports of the sender until a system of record shows them. |
| 8 and 9 | Local | The agent step explores within its manifest and nominates candidates. The rules service evaluates them and ranks the feasible options by the objective of the use-case owner. |
| 10 to 12 | Local | The decision service registers the proposal version, resolves the approver and queues the decision. The approval is bound to the version and its hash. |
| 13 and 14 | Local | The decision service re-checks sources and rules and hands the approved change to the committer. |
| 15 to 19 | Local | The committer commits in the system of record. The decision service reads the change back through a read connector, at the interval set for the decision type, and reconciles it with the approval. |

Steps in the local zone write their audit records in the same local transaction as their state change ([decision log](06-decision-log-and-observability.md)). Steps 1 to 3 are recorded in the cloud zone; where an intake report type is configured, they reach the decision log later through the zone exchange, with their original time stamps ([records in the cloud zone](06-decision-log-and-observability.md#records-in-the-cloud-zone)). The commit in step 15 happens in the system of record; the decision log records the hand-off and the read-back, not the commit itself.

## 3.8 Mapping a use case to the building blocks

The framework stays generic; a use case is expressed in configuration and a small amount of adapter code. The canvas below lists what each use case must define. The [extension guide](11-extending-the-framework.md) explains each item, and the templates folder (planned) will provide a file for each.

| Item | Question to answer | Realised in |
| --- | --- | --- |
| Purpose and applicability | What is the capability for, who is affected and how could it be misused? Which laws and rules apply, in which version, and in which role does the organisation act under each? | Applicability record, reviewed before the first release ([evaluation and governance](14-evaluation-and-governance.md#148-regulatory-considerations)) |
| Trigger and signals | Which changes start the work, from which source? | Workflow definition (trigger); signal intake, connector change feeds, partner message types |
| Validation | Against which system of record is a candidate validated? | Validation step of the workflow, read connector |
| Data classes and zone | Which classes does each step read; where must it run? | Placement rule, deployment configuration |
| Calculations | Which numbers are needed, from which engine? | Calculation adapters |
| Candidate options | Which options exist without an agent, from which catalogue or query? | Candidate provider of the workflow definition |
| Rule sets | Which checks decide feasibility; who owns them? | Rules service |
| Ranking objective | In which order are feasible options preferred? | Rules service |
| Agent role and decision right | What may the agent explore, nominate or draft? Up to which right (R0 to R3)? | Agent specification and tool manifest |
| Decision type | Who approves, who consents, who commits, how long is an approval valid? | Decision service configuration |
| Hand-off and read-back | Who commits where; how is the commit matched? | Hand-off template, read-back connector, matching rule |
| Non-binding actions | Is an action qualified for R3; with which limits? | Action adapter; the optional action of the workflow definition; limits and limits rule set of the decision type |
| Partner exchange | Which message types cross the boundary; what is released? | Message schemas and release contracts |
| Evaluation | Which cases, twins and failure cases show whether the agent beats the rules-only flow? | Evaluation sets |

---

Reviewed and curated with the help of AI.
