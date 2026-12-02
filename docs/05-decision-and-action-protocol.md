# 5. Decision and action protocol

The decision service holds the authoritative state of every decision. This document defines the protocol from a proposal to a reconciled commit, the protocol for non-binding actions, and the recovery rules that all workflows share. Client applications and other documents refer to this protocol instead of restating it.

## 5.1 Objects and identifiers

| Object | Identifier | Notes |
| --- | --- | --- |
| Case | `caseId` | One issue; can span several runs and decisions |
| Run | `runId` | One execution of a workflow, with its input snapshot |
| Proposal version | `decisionId` and `version` | Immutable; carries a content hash |
| Decision | `decisionId` | Holds the state; versions belong to it |
| Approval or consent | `approvalId` | Bound to `decisionId`, `version`, `contentHash` and one option |
| Hand-off | `handoffId` | One per approved and re-checked proposal version; its ID is the reference for the commit. Only the hand-off of the current version can be valid |
| Non-binding action | `actionId` and `idempotencyKey` | The key identifies the action at the counterparty. The action belongs to one run and one option (`optionId`) of a proposal version |
| Message | `messageId` | Stable across retries; used for duplicate detection |
| Correlation | `correlationId` | Carried by every log entry, message and trace of a case |

All identifiers are opaque. They never encode protected data such as internal object identifiers that must not leave the local zone.

## 5.2 Decision lifecycle

A decision holds one current proposal version at a time. When a version is superseded, the decision continues with a new version; **superseded** is a state of a proposal version, not of the decision.

```mermaid
stateDiagram-v2
    accTitle: Decision lifecycle
    accDescr: State diagram of a decision. From Proposed it awaits a decision, is escalated, or expires when its deadline passes. From Awaiting decision it is approved, rejected, closed without change or expired. An approved decision is handed off after the re-check, or returns to Proposed when the re-check fails. The read-back leads to committed as approved, committed with deviation, conflict or outcome unknown, handled as in the table of section 5.4. A superseded version returns the decision to Proposed, as stated below the diagram. Closed, rejected, expired and escalated are final.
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
    Proposed --> Escalated : no supported option
    Proposed --> Expired : deadline passed
    Awaiting --> Approved : one option approved
    Awaiting --> Rejected : all options rejected
    Awaiting --> Closed : no change needed
    Awaiting --> Expired : deadline passed
    Approved --> HandedOff : re-check passed
    Approved --> Proposed : re-check failed
    Approved --> Expired : approval validity passed
    HandedOff --> AsApproved : read-back matches
    HandedOff --> Deviation : read-back differs
    HandedOff --> Conflict : base changed or late commit
    HandedOff --> Unknown : no candidate, several, or incomplete evidence
    AsApproved --> Closed
    Deviation --> Closed : disposition recorded
    Deviation --> Proposed : correction requested
    Conflict --> Closed : re-assessed
    Unknown --> HandedOff : record named or found
    Unknown --> Expired : committer confirms no commit
    Unknown --> Closed : not verified, by the escalation owner
    Closed --> [*]
    Rejected --> [*]
    Expired --> [*]
    Escalated --> [*]
```

Not shown: a superseded version returns the decision to Proposed from Awaiting decision, Approved or Handed off (before the commit); closing a case as handled outside the solution closes its open decisions from any state ([section 5.6](#56-case-level-outcomes)).

| Stage | Rule |
| --- | --- |
| Proposal | A workflow creates a proposal version with its options, evidence references (source, version, hash), input snapshot, rule results, ranking, and the versions of decision type, model, prompt and rule sets. The version receives a number and a content hash over its canonical form. The decision service accepts one version per run, only from the most recent run of the decision; a repeated submission returns the recorded version, and one from an older run, or from a run without any recorded input label ([access scope](04-agent-and-rules-framework.md#413-access-scope)), is refused. |
| Routing | The decision service resolves the accountable approver from the decision type's configuration: role, organisational scope and the clearance that the proposal's label and its cited evidence require ([access scope](04-agent-and-rules-framework.md#413-access-scope)). The person who opened the case or supplied its triggering input cannot approve, consent to or reject it; requesting a new run does not make an approver a requester. |
| Decision | The approver sees the options, evidence, rule results, rejected options with reasons and the origin labels. The approver selects one option, rejects all, or decides that no change is needed, and records a reason. The approval names the decision, the version, the content hash and the option; any other version or hash is refused. The decision is approved when every approval and consent that one option requires is recorded for that option and version, each by a different person and none expired. Approvals and consents for other options do not count; a person's later approval or consent on the same version replaces the earlier one. |
| Supersession | A validated event that changes an input, a withdrawn or changed source, or the commit of another decision on the same objects, once its read-back has observed it, supersedes the current version of every open decision that depends on it and has no reconciliation outcome yet. The workflow recalculates: the decision continues with a new version, or it is escalated if no supported option remains. A hand-off of a superseded version becomes invalid. A change that carries the reference of a hand-off is the commit of that hand-off; signal intake leaves it to the read-back of its decision, which supersedes the other decisions on the same objects once it observes the commit. |
| Configuration | A decision uses the configuration versions recorded in its current proposal version (decision type, rule sets with their parameters, ranking objective), also for the re-check. Each release states what it applies to: `new-proposals` (the default) or, if its approving owner marks it so, `open-decisions`, whose current versions it then supersedes. Switches apply at once to every decision ([deployment and operations](13-deployment-and-operations.md#134-configuration-management)). At dispatch, the executor checks the limits of the current release. Rule set versions that an open decision records stay available for its re-check. |
| Expiry | Decisions waiting beyond their deadline, also while a new version is being calculated, and approvals older than their validity expire; an expired decision needs a new decision. A hand-off not committed within its validity becomes invalid: client applications no longer offer it, and a commit after that time is a conflict. The outcome of the decision then follows from the read-back ([section 5.4](#54-read-back-and-reconciliation)). |
| Re-check | Before the hand-off, the decision service re-checks the source versions of the inputs, re-runs the rules on current data and confirms that every cited source is still current and visible to the approver. A failed re-check supersedes the version. |
| Correction | After a deviation, the approver can request a correction: the decision service supersedes the version, and the workflow recalculates on current data, including the deviating commit. The new version needs a new approval and gets its own hand-off and read-back; the deviation stays recorded with the earlier hand-off. After the deadline of the decision, the approver closes the decision instead (`closed`), with the deviation recorded, and can request a new run, as for a conflict. |
| Late commit | A commit observed for a hand-off that is no longer valid (after its validity or the supersession of its version) is recorded as a conflict on that hand-off and never counts for another one. Until the decision reaches a reconciliation outcome, the commit supersedes its current version like any changed input; after that, or after the decision has ended, it is recorded as a validated event on the changed objects, which opens or updates a case. |
| Record | Every transition is written to the decision log in the same local transaction as the state change. The transitions of one decision are serialised, and each checks its condition (deadline, validity, current version) in that transaction. |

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
    accTitle: Hand-off, commit and read-back
    accDescr: The approval of version n is followed by the re-check, the hand-off with its ID to the committer, the commit in the system's own interface and the read-back by hand-off ID. The decision service reconciles the candidates with the approved values and closes the decision on a match. For a deviation, a conflict or an unknown outcome it asks the committer or the approver as in section 5.4.
    autonumber
    participant AP as Approver
    participant DS as Decision service
    participant RC as Read connector
    participant RS as Rules service
    participant CM as Committer
    participant SR as System of record
    AP->>DS: Approve version n with hash, selected option and reason
    DS->>RC: Re-check source versions
    DS->>RS: Re-run rules on current data
    DS->>CM: Hand-off with its ID, approved values, base versions, conditions, validity
    CM->>SR: Commit in the system's own interface, hand-off ID in the reference field
    DS->>RC: Read back at the interval of the decision type
    RC->>SR: Read by hand-off ID, or by object and time window
    RC-->>DS: Candidate changes with time, author and versions
    DS->>DS: Reconcile with the approved values
    alt Committed as approved
        DS->>DS: Close the decision
    else Committed with deviation
        DS->>CM: Ask for the reason
        DS->>AP: Ask for the disposition
    else Conflict
        DS->>AP: Ask for the re-assessment
    else Outcome unknown
        DS->>CM: Ask for the record of the commit, or confirmation that nothing was committed
    end
```

The hand-off record contains:

| Field | Source |
| --- | --- |
| Hand-off ID (the reference for the commit), decision ID, version and content hash | Decision record |
| Recipient (the committer role of the decision type) | Decision type configuration |
| Approved option and the change to apply, as structured fields for each object that it changes | Decision record; values from tool results, never from model text |
| Base versions of the objects that the change applies to, as the change was calculated on them | Input snapshot |
| Conditions and acknowledged warnings | Rule results and approval |
| Validity of the hand-off | Hand-off validity of the decision type |

The person revalidates the change in the system of record and commits it there, under the system's own authorisations, validations and audit trail. Where the system offers a reference field, the commit carries the hand-off ID. A hand-off becomes invalid when its validity ends, when its version is superseded or when its decision ends; client applications must no longer offer its values.

## 5.4 Read-back and reconciliation

The decision service reads the committed change back through a read connector. It polls at the interval set for the decision type, from the hand-off until a candidate is found for every object of the hand-off or the read-back deadline passes. The read-back deadline lies after the end of the hand-off validity by the time that the system of record needs to show a commit. Where the commit carries the hand-off ID, the connector finds it by reference; otherwise it finds candidates by object and time window and, where the decision type names it, by the committing user as the system of record records it. Values are compared only after a candidate is found, so that a deviating commit is still found.

For each candidate, the connector returns a `CommittedChange`: the commit time and author recorded by the system of record, the changed fields, and the object versions before and after the commit. The decision service classifies only on this evidence:

- A commit counts as made on the base version only if no other change lies between them.
- A condition that the evidence cannot show is never assumed: unless the evidence already shows a conflict, the outcome is unknown.
- A hand-off that changes several objects is committed as approved only when every object shows its approved change; a partial commit is a deviation. Candidates are counted per object of the hand-off: an object with more than one candidate leaves the outcome unknown, and an object without a candidate at the read-back deadline makes the commit partial.
- Without a reference field, a candidate that matches the values of an earlier hand-off of the decision rather than those of the current one is a late commit of that hand-off; where this cannot be decided, the outcome is unknown.

| Outcome | Condition | Handling |
| --- | --- | --- |
| Committed as approved | The evidence shows the approved values, committed on the base versions within the validity | The decision closes |
| Committed with deviation | The evidence shows values that differ from the approved values, for example in a quantity or a date, or a partial commit | The committer records a reason; the approver records a disposition (accepted with reason, correction requested, or closed after the deadline of the decision). A deviation is accepted only if the committed values pass the rules. The deviation stays in the decision log and in the evaluation of the decision type |
| Conflict | The base versions changed before the commit, or the commit happened after the validity or the supersession | The approver re-assesses the impact on current data; the decision closes with the conflict recorded, and the approver can request a new run if a change is still needed |
| Outcome unknown | No candidate by the read-back deadline, more than one candidate for an object, or evidence that cannot show the conditions above | The committer names the record that holds the commit, which is read back and reconciled like any candidate, or confirms that nothing was committed, which ends the decision as expired. A confirmation never closes a deviation or a conflict. If the outcome stays unknown, the escalation owner closes the decision as not verified |

Only "committed as approved" closes a decision without further input from a person. The read-back ends at the read-back deadline; a commit that becomes visible later is observed only through the change feed of the connector, where one exists, or by the re-check of a later decision on the same objects.

## 5.5 Non-binding actions

Non-binding actions (decision right R3) let the solution protect an option while a person decides, for example by holding a resource. They follow their own protocol.

### Qualification

An operation qualifies for R3 only if all of the following apply. A low value alone is not sufficient.

- The terms with the counterparty, or the operator's own rules for internal resources, define it as non-binding and cancellable at no cost before it expires.
- It expires on its own at an expiry time (`expiresAt`) that the request carries, fixed when the key is assigned, unless a person converts it into a binding commitment in the system of record. A repeated request never extends the expiry time, and a request that arrives after it is refused.
- The receiving system supports cancellation and a status query by an identifier that the solution assigns (the idempotency key). It deduplicates requests by that key: a repeated request with the same key and parameters returns the existing action, also when both arrive at the same time, and the same key with other parameters is refused. It keeps each key at least until the expiry time has passed.
- The use-case owner has set limits for number, quantity and duration, each for a scope (per case, per decision type or per counterparty), and a limits rule set that the workflow evaluates for the option before each request; the action executor enforces the limits at dispatch.

### States

```mermaid
stateDiagram-v2
    accTitle: States of a non-binding action
    accDescr: State diagram of a non-binding action with the states requested, accepted, refused, outcome unknown, cancellation pending, cancelled, expired and converted by a person. A status query under the same key resolves an unknown outcome or a pending cancellation to the state that the counterparty reports, as stated below the diagram. Refused, cancelled, expired and converted are final.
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
    Requested --> Refused : refused, or check at dispatch failed
    Requested --> Unknown : no response
    Unknown --> Accepted : status query
    Unknown --> Requested : not found, resent with the same key
    Requested --> Cancelling : no longer needed
    Unknown --> Cancelling : no longer needed
    Accepted --> Cancelling : no longer needed
    Cancelling --> Cancelled : confirmed, or never sent
    Cancelling --> Expired : expiry time passed or reported
    Accepted --> Expired : expiry time reached
    Accepted --> Converted : binding commit by a person
    Refused --> [*]
    Cancelled --> [*]
    Expired --> [*]
    Converted --> [*]
```

Not shown: a status query under the same key can also resolve Outcome unknown to Refused, Cancelled, Expired or Converted by a person, and Cancellation pending to Refused or Converted by a person, as the counterparty reports.

Client applications and records use the codes `Requested`, `Accepted`, `Refused`, `OutcomeUnknown`, `CancellationPending`, `Cancelled`, `Expired` and `Converted`.

### Rules

- The workflow requests the action that its workflow definition names for the first-ranked option, after the rules check, by writing the action request and its audit record in one transaction; agents have no action tools. The request is keyed by its run, option and action type: a workflow step that is repeated after a restart, also one whose checkpoint was not written, finds the existing action instead of creating another one. A run for an existing decision (a supersession, a correction or a person's request for a new run) requests its action in the same way.
- The **action executor** performs it under the only identity that can call action interfaces, and only those interfaces.
- One idempotency key per action, assigned before the first request and stored with the action record and its expiry time.
- The executor is the enforcement point. In the transaction that claims a request for dispatch, it checks the action again. An action with a cancellation, or of a decision type whose R3 switch is off, is cancelled without being sent. An action past its expiry time, or that would exceed a limit when every action in the scope of the limit that has not ended is counted, is not sent and ends as refused (`action.refused` with the reason `expired` or `limit-exceeded`). Claims within one limit scope are serialised.
- A request without a response has the state **outcome unknown**. The executor resolves it with a status query under the same key and never sends a request with a new key. A not-found answer does not prove that the request never arrived; the executor then resends it with the same key, which the counterparty deduplicates, but never after a cancellation or the expiry time.
- Cancellation is final. It is written in the same transaction as the change that makes the action unnecessary: by the decision service when the decision ends without converting the action, another option is selected or the proposal version of the action is superseded, and by the workflow host when the run of the action ends without an accepted proposal version, for example because the decision ended while the run was executing and its submission was refused. Switching R3 off cancels every open action of the decision type in the transaction of the switch change; the executor cancels any request that it claims afterwards. No request for a cancelled action is sent again.
- An action that was never sent is cancelled without contacting the counterparty; otherwise the executor sends the cancellation by key and, after a lost response, queries the status and repeats the cancellation while the action is accepted. A not-found status is queried again until the expiry time; the action then ends as expired.
- Only the binding commit of a person converts an action; the executor detects a conversion by status query or the decision service by the read-back of the binding commit.
- Every transition is recorded in the decision log. An action executed in the cloud zone (for example a hold at a partner) is committed there with an action report in the same transaction and reaches the decision log through the zone exchange ([zone exchange](07-zone-exchange.md)). A request to a partner that the partner answers in the cloud zone is recorded like an action executed there: `action.requested` when it is written to the outbox, and the reported `action.accepted`, `action.refused` or `action.expired`. The optional executor in the cloud zone follows the same rules; it receives the requests and cancellations of a case in order, in the session of the case.

## 5.6 Case-level outcomes

| Outcome | When | Handling |
| --- | --- | --- |
| Closed, reconciled | A decision was committed as approved, or a deviation was accepted | Case closes when no other decision is open |
| Closed, no action (`no-change`) | The approver decided that no change is needed, for example to accept a delay | Reason recorded; no hand-off |
| Closed, not verified (`not-verified`) | The read-back could not establish the outcome of a hand-off, and the escalation owner closed the decision with a reason | Recorded as not verified; never counted as reconciled |
| Closed after a conflict or a deviation (`conflict`, `deviation`) | The approver closed the decision with the conflict or deviation recorded and requested no new run | Case closes when no other decision is open |
| Escalated | No supported option, including a run whose agent step is switched off or fails while the fallback is not enabled ([section 5.8](#58-decision-type-configuration)); or a decision ended as rejected or expired and no new run was requested | Routed to the escalation owner of the decision type; non-binding actions are cancelled |
| Handled outside the solution (`handled-outside`) | The escalation owner decides to continue with existing procedures | Reason recorded; open decisions close, their hand-offs become invalid and open actions are cancelled |

## 5.7 Recovery rules

All workflows share these rules. In each zone, a state change and the log entries and messages that belong to it are written in one local transaction. No transaction spans the zones.

| Concern | Rule |
| --- | --- |
| Transaction boundary | Each zone commits locally. In the local zone, a state change, its audit record and any outgoing message (outbox) are written in one database transaction. In the cloud zone, a state change and its report for the local zone are written in one transaction of the exchange store. |
| Outbox and inbox | A dispatcher sends from each outbox. Receivers record processed message IDs in an inbox table and discard duplicates. A message is completed on the queue only after its receipt has committed in the inbox. Inbox processing follows [section 7.6](07-zone-exchange.md#76-inbound-path-cloud-to-local). |
| Delivery between the zones | Asynchronous and at least once; reports are appended once by key and report sequence, and no delay, retry or resubmission extends a request's `expiresat` ([zone exchange](07-zone-exchange.md#79-delivery-guarantees-and-ordering)). |
| Reconciliation between the zones | The cloud zone periodically reports its partner-side items; the local zone appends the transitions it has not recorded, the boundary gateway marks unmatched items as outcome unknown, and the decision service routes them to the escalation owner ([zone exchange](07-zone-exchange.md#79-delivery-guarantees-and-ordering)). |
| Stale and out-of-order input | Every event carries its source version or time stamp. An event older than the last applied version of the same object is recorded but not applied. Where order matters, messages of one case travel in one queue session. |
| Retries and dead letters | Idempotent calls are retried with exponential back-off and jitter up to a limit; the item then moves to a dead-letter queue or, for a received message, to the inbox status `dead-lettered`. Platform operations own technical dead letters (resubmit or close with a reason); the use-case owner owns business reconciliation; conflicts go to the approver and unresolved outcomes to the escalation owner ([section 5.4](#54-read-back-and-reconciliation)). |
| Restart | Workflows resume from their last checkpoint only with the workflow version that wrote it; otherwise the run stops with `workflow-version-changed`. The action executor reads action requests from a table in the operational store and checks the action record by key before it dispatches. A restart can repeat a request that was already sent, always with the same key, so that the counterparty's deduplication prevents a second action. |
| Replay | Replays of past cases for evaluation run in a separate environment or a replay mode without action tools and without hand-offs. |

## 5.8 Decision type configuration

Each decision type is declared in configuration and released like code; each release states what it applies to ([section 5.2](#52-decision-lifecycle)).

| Field | Meaning |
| --- | --- |
| Identifier and version | Stable name of the decision type |
| Maximum decision right | R0 to R3 |
| Approver mapping | Role and attributes of the accountable approver, and the clearance and access restrictions that the role requires: eligibility requires them, so every eligible approver holds them, and a run started by an event uses them ([access scope](04-agent-and-rules-framework.md#413-access-scope)); required consents per option: an option needs the consent of a role when one of its rule results carries a reason code that the decision type maps to that role |
| Committer role | The role that commits the approved change in the system of record; it can be the approver role |
| Segregation of duties | Who may not approve, consent or reject: always the person who opened the case or supplied its triggering input ([section 5.2](#52-decision-lifecycle)) |
| Deadline and validity | Time to decide; how long an approval stays valid before the hand-off; how long a hand-off stays valid before the commit |
| Hand-off template | Fields of the hand-off, each taken from a named value of the approved option, with its unit; values come from tool results, never from model text. Each field applies to every object of the base versions of the proposal, and the hand-off record names the object of each changed field |
| Read-back | Required for every decision type with a hand-off: matching rule (reference field, or object and time window, optionally with the committing user), polling interval and read-back deadline ([section 5.4](#54-read-back-and-reconciliation)) |
| R3 switch and limits | Whether non-binding actions are allowed; the limits rule set, which the workflow evaluates for the option before each request; and the limits for number, quantity and duration, each with its scope (per case, per decision type or per counterparty), which the action executor enforces at dispatch. A number limit counts the claimed actions of the scope that have not ended, a quantity limit adds their parameter `quantity`, a duration limit applies to the time from the request to the fixed expiry time, and the counterparty is the action adapter that serves the action type |
| Escalation owner | Who receives escalated cases ([section 5.6](#56-case-level-outcomes)), decisions whose outcome stays unknown and partner-side items that the reconciliation between the zones cannot match |
| Rules-only fallback | Whether the rules-only flow replaces the agent step in the same run when the agent step is switched off or fails ([rules-only flow](04-agent-and-rules-framework.md#49-the-rules-only-flow)); otherwise the run submits a proposal version without options, which is escalated as having no supported option |
| Switches | Agent step, R3 and intake on or off, and suspension of the decision type; changed through the Decision API for an emergency stop ([deployment and operations](13-deployment-and-operations.md#134-configuration-management)) |
| Retention | Retention rule and period of the evidence content of this decision type, with other periods per evidence kind where needed ([section 6.5](06-decision-log-and-observability.md#65-evidence-content)) |

---

Reviewed and curated with the help of AI.
