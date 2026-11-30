# 5. Decision and action protocol

The decision service holds the authoritative state of every decision. This document defines the protocol from a proposal to a reconciled commit, the protocol for non-binding actions, and the recovery rules that all workflows share. Client applications and other documents refer to this protocol instead of restating it.

## 5.1 Objects and identifiers

| Object | Identifier | Notes |
| --- | --- | --- |
| Case | `caseId` | One issue; can span several runs and decisions |
| Run | `runId` | One execution of a workflow, with its input snapshot |
| Proposal version | `decisionId` and `version` | Immutable; carries a content hash |
| Decision | `decisionId` | Holds the state; versions belong to it |
| Approval or consent | `approvalId` | Bound to `decisionId`, `version` and `contentHash` |
| Hand-off | `handoffId` | One per approved and re-checked version |
| Non-binding action | `actionId` and `idempotencyKey` | The key identifies the action at the counterparty |
| Message | `messageId` | Stable across retries; used for duplicate detection |
| Correlation | `correlationId` | Carried by every log entry, message and trace of a case |

All identifiers are opaque. They never encode protected data such as internal object identifiers that must not leave the local zone.

## 5.2 Decision lifecycle

A decision holds one current proposal version at a time. When a version is superseded, the decision continues with a new version; **superseded** is a state of a proposal version, not of the decision.

```mermaid
stateDiagram-v2
    direction LR
    state "Proposed" as Proposed
    state "Awaiting decision" as Awaiting
    state "Approved" as Approved
    state "Handed off" as HandedOff
    state "Committed as approved" as AsApproved
    state "Committed with deviation" as Deviation
    state "Conflict" as Conflict
    state "Outcome unknown" as Unknown
    state "Closed" as Closed
    state "Rejected" as Rejected
    state "Expired" as Expired
    state "Escalated" as Escalated
    [*] --> Proposed
    Proposed --> Awaiting : approver resolved
    Proposed --> Escalated : no supported option after recalculation
    Awaiting --> Approved : approvals bound to the version
    Awaiting --> Proposed : version superseded
    Awaiting --> Rejected : all options rejected
    Awaiting --> Closed : no change needed
    Awaiting --> Expired : deadline passed
    Approved --> HandedOff : re-check passed
    Approved --> Proposed : re-check failed, version superseded
    Approved --> Expired : approval validity passed
    HandedOff --> AsApproved : read-back matches
    HandedOff --> Deviation : read-back differs
    HandedOff --> Conflict : base versions changed
    HandedOff --> Unknown : no or ambiguous match
    HandedOff --> Proposed : version superseded before the commit
    HandedOff --> Expired : hand-off validity passed
    HandedOff --> Closed : manual follow-up
    AsApproved --> Closed
    Deviation --> Closed : reason and disposition
    Deviation --> HandedOff : correction requested
    Conflict --> Closed : re-assessed, follow-up decision opened if needed
    Unknown --> Closed : committer confirms
    Expired --> Conflict : late commit observed
    Closed --> [*]
    Rejected --> [*]
    Expired --> [*]
    Escalated --> [*]
```

| Stage | Rule |
| --- | --- |
| Proposal | A workflow creates a proposal version with its options, evidence references (source, version, hash), input snapshot, rule results, ranking, and the versions of model, prompt and rule sets. The version receives a number and a content hash over its canonical form. |
| Routing | The decision service resolves the accountable approver from the decision type's configuration: role, organisational scope and the clearance that the cited evidence requires. The person who opened the case or supplied its triggering input cannot approve it; requesting a new run does not make an approver a requester. |
| Decision | The approver sees the options, evidence, rule results, rejected options with reasons and the origin labels. The approver selects one option, rejects all, or decides that no change is needed, and records a reason. The approval names the decision, the version and the content hash; any other version or hash is refused. Required approvals and consents follow the selected option; the decision is approved only when all of them are recorded for the same version. |
| Supersession | A validated event that changes an input, a withdrawn or changed source, or the reconciled commit of another decision on the same objects supersedes the current version of every open decision that depends on it. The workflow recalculates: the decision continues with a new version, or it is escalated if no supported option remains. A hand-off of a superseded version becomes invalid. |
| Expiry | Decisions waiting beyond their deadline, approvals older than their validity and hand-offs not committed within their validity expire. An expired decision needs a new decision. |
| Re-check | Before the hand-off, the decision service re-checks the source versions of the inputs, re-runs the rules on current data and confirms that every cited source is still current and visible to the approver. A failed re-check supersedes the version. |
| Correction | After a deviation, the approver can request a correction: the same hand-off is issued again with the approved values (`handoff.reissued`), and the read-back starts again. Each read-back result produces its own reconciliation record. |
| Late commit | A commit observed for an invalidated hand-off (after expiry or supersession) is recorded as a conflict on its decision, whatever the current state, and its impact is re-assessed. |
| Record | Every transition is written to the decision log in the same local transaction as the state change. |

Client applications and records use canonical state codes:

| State | Code | State | Code |
| --- | --- | --- | --- |
| Proposed | `Proposed` | Committed with deviation | `CommittedWithDeviation` |
| Awaiting decision | `AwaitingDecision` | Conflict | `Conflict` |
| Approved | `Approved` | Outcome unknown | `OutcomeUnknown` |
| Handed off | `HandedOff` | Closed | `Closed` |
| Committed as approved | `CommittedAsApproved` | Rejected, Expired, Escalated | `Rejected`, `Expired`, `Escalated` |

## 5.3 Hand-off and commit

The hand-off transfers the approved change to the accountable person, who commits it in the system of record.

```mermaid
sequenceDiagram
    autonumber
    participant AP as Approver
    participant DS as Decision service
    participant RC as Read connector
    participant CM as Committer
    participant SR as System of record
    AP->>DS: Approve version n with hash, selected option and reason
    DS->>RC: Re-check source versions
    DS->>DS: Re-run rules on current data
    DS->>CM: Hand-off with decision ID, approved values, base versions, conditions, validity
    CM->>SR: Commit in the system's own interface, decision ID in the reference field
    DS->>RC: Read back at the interval of the decision type
    RC->>SR: Read by decision ID or matching rule
    RC-->>DS: Committed values with versions
    DS->>DS: Reconcile with the approved values
    alt Committed as approved
        DS->>DS: Close the decision
    else Committed with deviation
        DS->>CM: Ask for the reason
        DS->>AP: Ask for the disposition
    else Conflict or outcome unknown
        DS->>AP: Re-assessment or confirmation
    end
```

The hand-off record contains:

| Field | Source |
| --- | --- |
| Decision ID, version and content hash | Decision record |
| Recipient (the committer role of the decision type) | Decision type configuration |
| Approved option and the change to apply, as structured fields | Decision record; values from tool results, never from model text |
| Base versions of the objects the change was calculated on | Input snapshot |
| Conditions and acknowledged warnings | Rule results and approval |
| Validity of the hand-off | Approval validity of the decision type |
| Follow-up type | Entry with read-back, or manual follow-up where no read-back exists |

The person revalidates the change in the system of record and commits it there, under the system's own authorisations, validations and audit trail. Where the system offers a reference field, the commit carries the decision ID. A hand-off becomes invalid when its decision expires or is superseded; client applications must no longer offer its values.

## 5.4 Read-back and reconciliation

The decision service reads the committed change back through a read connector. It polls at the interval set for the decision type, from the hand-off until a match is found or the hand-off deadline passes. Where the commit carries the decision ID, the connector matches by reference; otherwise it matches by object, values, user and time window as defined in the decision type. The decision service compares the result with the approved option on its base versions.

| Outcome | Condition | Handling |
| --- | --- | --- |
| Committed as approved | The read-back matches the approved values on the expected base versions | The decision closes |
| Committed with deviation | The read-back differs from the approved values, for example in a quantity or a date | The committer records a reason; the approver records a disposition (accepted with reason, or corrected). A deviation is accepted only if the committed values pass the rules. The deviation stays in the decision log and in the evaluation of the decision type |
| Conflict | The base versions changed between approval and commit, or the commit happened after expiry or supersession | The impact is re-assessed on current data; the decision closes with the conflict recorded, and a follow-up decision is opened if a change is still needed |
| Outcome unknown | No matching change by the hand-off deadline, or more than one candidate match | The committer confirms what was committed; the decision stays open until then |

Only "committed as approved" closes a decision without further input from a person.

## 5.5 Non-binding actions

Non-binding actions (decision right R3) let the solution protect an option while a person decides, for example by holding a resource. They follow their own protocol.

### Qualification

An operation qualifies for R3 only if all of the following apply. A low value alone is not sufficient.

- The terms with the counterparty, or the operator's own rules for internal resources, define it as non-binding and cancellable at no cost before it expires.
- It expires on its own after a set time unless a person converts it into a binding commitment in the system of record.
- The receiving system supports cancellation and a status query by an identifier that the solution assigns (the idempotency key).
- The use-case owner has set limits for number, quantity and duration, and the limits rule set checks them before each request.

### States

```mermaid
stateDiagram-v2
    direction LR
    state "Requested" as Requested
    state "Accepted" as Accepted
    state "Refused" as Refused
    state "Outcome unknown" as Unknown
    state "Cancellation pending" as Cancelling
    state "Cancelled" as Cancelled
    state "Expired" as Expired
    state "Converted by a person" as Converted
    [*] --> Requested : rules passed, key assigned
    Requested --> Accepted : confirmed
    Requested --> Refused : refused
    Requested --> Unknown : no response
    Unknown --> Accepted : status query
    Unknown --> Refused : status query
    Unknown --> Cancelled : status query
    Unknown --> Expired : status query
    Unknown --> Converted : status query
    Unknown --> Requested : not found, resent with the same key
    Accepted --> Cancelling : no longer needed
    Cancelling --> Cancelled : confirmed
    Cancelling --> Unknown : no response
    Accepted --> Expired : time limit reached
    Accepted --> Converted : binding commit by a person
    Refused --> [*]
    Cancelled --> [*]
    Expired --> [*]
    Converted --> [*]
```

### Rules

- The workflow requests an action after the rules check by writing an action request in the same transaction as its state change; agents have no action tools.
- The **action executor** performs it under the only identity that can call action interfaces, and only those interfaces.
- One idempotency key per action, assigned before the first request and stored with the action record.
- A request without a response has the state **outcome unknown**. The executor resolves it with a status query under the same key and never sends a second request with a new key. If the counterparty reports the key as not found, the request never arrived, and the executor sends it again with the same key.
- Actions are cancelled when the decision that needed them is rejected, expires or is superseded, when another option is selected, or when the case is escalated. Only the binding commit of a person converts an action; the executor detects a conversion by status query or the decision service by the read-back of the binding commit.
- Every transition is recorded in the decision log. An action executed in the cloud zone (for example a hold at a partner) is committed there with an action report in the same transaction and reaches the decision log through the zone exchange ([zone exchange](07-zone-exchange.md)).

## 5.6 Case-level outcomes

| Outcome | When | Handling |
| --- | --- | --- |
| Closed, reconciled | A decision was committed as approved, or a deviation was accepted | Case closes when no other decision is open |
| Closed, no action | The approver decided that no change is needed, for example to accept a delay | Reason recorded; no hand-off |
| Closed, manual follow-up | The change happens outside the scope of the read-back | Recorded as such; the decision log shows that no reconciliation took place |
| Escalated | No supported option, or a decision was not taken in time | Routed to the escalation owner of the decision type; non-binding actions are cancelled |
| Handled outside the solution | The escalation owner decides to continue with existing procedures | Reason recorded; open actions cancelled |

## 5.7 Recovery rules

All workflows share these rules. In each zone, a state change and the log entries and messages that belong to it are written in one local transaction. No transaction spans the zones.

| Concern | Rule |
| --- | --- |
| Transaction boundary | Each zone commits locally. In the local zone, a state change, its audit record and any outgoing message (outbox) are written in one database transaction. In the cloud zone, a state change and its report for the local zone are written in one transaction of the exchange store. |
| Outbox and inbox | A dispatcher sends from each outbox. Receivers record processed message IDs in an inbox table and discard duplicates. A message is completed on the queue only after its receipt has committed in the inbox. |
| Delivery between the zones | Asynchronous and at least once. Reported transitions are appended to the decision log once, keyed by the action's idempotency key and a report sequence number per action. |
| Reconciliation between the zones | The cloud zone periodically reports the current state of its open items (for example open holds). The local zone compares them with the decision log, records missing transitions as late entries with their original time stamps, and passes items whose state differs or stays unknown to the escalation owner of the decision type as outcome unknown. |
| Stale and out-of-order input | Every event carries its source version or time stamp. An event older than the last applied version of the same object is recorded but not applied. Where order matters, messages of one case travel in one queue session. |
| Retries and dead letters | Idempotent calls are retried with exponential back-off and jitter up to a limit; the item then moves to a dead-letter queue. Platform operations own technical dead letters (resubmit or close with a reason); the use-case owner owns business reconciliation (conflict, outcome unknown). |
| Restart | Workflows resume from their last checkpoint. The action executor reads action requests from a table in the operational store; before it dispatches an action, it checks the action record by key, so a restart never repeats an action. |
| Replay | Replays of past cases for evaluation run in a separate environment or a replay mode without action tools and without hand-offs. |

## 5.8 Decision type configuration

Each decision type is declared in configuration and released like code.

| Field | Meaning |
| --- | --- |
| Identifier and version | Stable name of the decision type |
| Maximum decision right | R0 to R3 |
| Approver mapping | Role and attributes of the accountable approver; rules for required consents per option |
| Committer role | The role that commits the approved change in the system of record; it can be the approver role |
| Segregation of duties | Who may not approve (by default the person who opened the case or supplied its triggering input) |
| Deadline and validity | Time to decide; how long an approval stays valid before the hand-off; how long a hand-off stays valid before the commit |
| Hand-off template | Fields of the hand-off and their sources |
| Read-back | Matching rule (reference field, or object, values, user and time window), polling interval and deadline |
| R3 switch and limits | Whether non-binding actions are allowed, and the limits rule set |
| Escalation owner | Who receives cases without a supported option |
| Rules-only fallback | Whether the rules-only flow may replace the agent step when the model is unavailable |
| Switches | Agent step, R3 and intake on or off; changed through the Decision API for an emergency stop ([deployment and operations](13-deployment-and-operations.md#134-configuration-management)) |
| Retention class | Retention of evidence content for this decision type |

---

Reviewed and curated with the help of AI.
