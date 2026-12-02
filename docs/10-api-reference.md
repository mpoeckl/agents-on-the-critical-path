# 10. API reference

The reference architecture contains no end-user application. Client applications (a workspace, a chat integration, a line-of-business application or a mobile app) use the **Decision API** of the local zone. Partners use the **partner API** of the cloud zone. This document describes both, the event stream, and the internal interfaces that extensions implement. The formal OpenAPI and JSON Schema contracts follow with the reference implementation in the `contracts` folder.

## 10.1 Design rules

| Rule | Realisation |
| --- | --- |
| Resource-oriented HTTP API | JSON over HTTPS; OpenAPI 3.1 description; base path `/api/v1` |
| Authentication | Microsoft Entra ID bearer tokens (OAuth 2.0) in the `Authorization` header, never in URLs. The Decision API accepts tokens for its own application that client applications obtain for a signed-in user; the partner API has its own application and audience ([section 10.6](#106-partner-api-cloud-zone)) |
| Authorisation on the server | App roles plus attributes (organisational scope, clearance) checked for every request; client applications only hide what the server refuses anyway |
| Version binding and concurrency | Decisions are made on a specific proposal version: requests carry `version` and `contentHash`. The `ETag` of a decision is `"<version>:<contentHash>:<stateSequence>"`, where the state sequence increases with every recorded approval, consent or state change. Commands on a decision require `If-Match` (a case closure needs none and closes the decisions open when it commits): a missing header is refused with `precondition-required`, an outdated one with `state-conflict` |
| Idempotency | Every `POST` carries an `Idempotency-Key`, scoped to the caller and the target resource. A repeat with the same key and request returns the original result (the state at that time) after authentication and authorisation but before any precondition, so that a lost response can be retried with its original `If-Match`. The same key with another request is refused with `idempotency-conflict`; a repeat while the first request is still running receives `request-in-progress`. Only a request that was accepted stores its key; a refused request can be repeated with the same key. Keys are kept at least while the case they refer to is open |
| Correlation | `X-Correlation-Id` is accepted if it has the format of a generated identifier, otherwise generated; it is returned and appears in every log entry |
| Errors | RFC 9457 problem details (`application/problem+json`) with stable `type` values; errors never echo content |
| Paging | Cursor-based with a `next` link and a maximum page size per resource. A cursor is opaque, bound to the filters and order of the first request, and expires (`cursor-expired`). Lists have a stable order; pages show current data, not a snapshot, and a client that needs a complete list after a change reads it again from the start |
| Content labels | Every element of a proposal carries its origin: `ai`, `calculated` or `person`; free text from models or partners is plain text, never markup |
| Evidence access | Generated content and evidence are returned only if the caller satisfies their label and may see every cited source; otherwise the element is withheld and marked as such |

### Client applications

A client application that lets people decide shows at least the following:

| The person can see | From the Decision API |
| --- | --- |
| The origin of every element (AI-generated, calculated or person) | `origin` of values and texts |
| Rule results, warnings to acknowledge, and options that are not feasible or not assessed, with reasons | `ruleResults`, `feasible`, rejected options of the proposal version |
| An incomplete search | `searchComplete` |
| Evidence withheld from the reader, marked as withheld | Evidence access rule above |
| Deadline and validity; a superseded version; an invalid or expired hand-off, whose values are no longer offered | `deadline`, `validUntil`, events `proposal.superseded` and `handoff.invalidated`, error types `superseded` and `expired` |
| The switches in force for the decision type | `GET /decision-types/{id}` |
| The next steps that the person's role permits | [Commands and transitions](#commands-and-transitions) |

Presentation, language and accessibility are the adopter's design; rehearsals with people check them ([rehearsals with people](14-evaluation-and-governance.md#rehearsals-with-people)).

## 10.2 Resource model

```mermaid
classDiagram
    accTitle: Resource model of the Decision API
    accDescr: Class diagram of the Decision API resources, described in the sentence below it.
    direction LR
    class Case {
        caseId
        state
        decisionType
        correlationId
    }
    class Run {
        runId
        outcome
        inputSnapshotHash
    }
    class Decision {
        decisionId
        state
        currentVersion
        deadline
    }
    class ProposalVersion {
        version
        contentHash
        options
        ruleResults
        ranking
        citations
    }
    class Approval {
        approvalId
        kind
        selectedOption
        reason
    }
    class Handoff {
        handoffId
        version
        validUntil
        invalidatedAt
        fields
    }
    class Reconciliation {
        outcome
        disposition
    }
    class Action {
        actionId
        idempotencyKey
        optionId
        expiresAt
        state
    }
    class EvidenceItem {
        hash
        kind
        dataClass
    }
    Case "1" --> "*" Run
    Case "1" --> "*" Decision
    Case "1" --> "*" Action
    Decision "1" --> "*" ProposalVersion
    Decision "1" --> "*" Approval
    ProposalVersion "1" --> "0..1" Handoff
    Handoff "1" --> "*" Reconciliation
    ProposalVersion "*" --> "*" EvidenceItem : cites
```

A case has runs, decisions and actions. A decision has proposal versions and approvals. A proposal version has at most one hand-off, which has its reconciliations, and cites evidence items.

## 10.3 Decision API

### Roles

| Role | Scope |
| --- | --- |
| Reader | Views identifiers and states of cases, decisions, actions and runs within the caller's organisational scope, directly or through the case. Content (proposal versions, hand-offs, action parameters, evidence) needs the role named for its route. Every other role includes it |
| Approver | Decides and consents on decisions routed to the caller |
| Committer | Receives hand-offs, records reasons for deviations and, when the outcome is unknown, names the record of the commit or confirms that nothing was committed |
| Use-case owner | Owns decision types; requests new runs; operates the switches of the decision type |
| Escalation owner | Receives escalated cases and decisions whose outcome stays unknown; requests new runs, closes such decisions as not verified and closes cases as handled outside the solution |
| Auditor | Reads audit records and evidence, and exports the decision log |
| Operator | Reads run traces and health without evidence content |
| Records manager | Manages legal holds, retention reports and the erasure of actor references |
| Security operations | Operates the switches of every decision type for an emergency stop |

Approver, committer and escalation owner are the roles that the decision type names (approver mapping and consents, committer role, escalation owner). Reader, use-case owner, auditor, operator, records manager and security operations are app roles of the Decision API; the use-case owner role covers every decision type within the caller's organisational scope. Organisational scope and clearance are attributes of the token.

### Cases and runs

| Method and path | Purpose | Roles |
| --- | --- | --- |
| `GET /cases` | List cases in the caller's scope; filters for state, decision type and time | Any role |
| `GET /cases/{caseId}` | Case with its decisions, actions and current state | Any role |
| `POST /cases/{caseId}/runs` | Request a new run, for example after a change of the data that the person knows of | Approver, use-case owner, escalation owner |
| `POST /cases/{caseId}/closures` | Close the case as handled outside the solution, with a reason ([case-level outcomes](05-decision-and-action-protocol.md#56-case-level-outcomes)); appends `case.closed` (`handled-outside`) | Escalation owner |
| `GET /runs/{runId}` | Status and outcome of a run | Any role |
| `GET /runs/{runId}/trace` | Steps, timings and outcome codes; evidence references the caller may open | Approver, auditor, operator (without evidence) |

### Decisions

| Method and path | Purpose | Roles |
| --- | --- | --- |
| `GET /decisions` | Decision queue; `assignedTo=me`, state and deadline filters | Any role |
| `GET /decisions/{decisionId}` | Current state, current version, deadline, required approvals and consents | Any role |
| `GET /decisions/{decisionId}/versions/{version}` | Proposal version: options, rule results, ranking, rejected options with reasons, citations, origin labels; its hand-off and reconciliation records, if any | Approver, escalation owner, auditor |
| `POST /decisions/{decisionId}/approvals` | Approve one option of a version; names the version, hash and option | Eligible approver |
| `POST /decisions/{decisionId}/consents` | Consent required by one option; names the version, hash and option | Eligible consenting role |
| `POST /decisions/{decisionId}/rejections` | Reject all options or decide that no change is needed, with a reason; optionally request a new run | Eligible approver |

### Hand-off and reconciliation

| Method and path | Purpose | Roles |
| --- | --- | --- |
| `GET /decisions/{decisionId}/handoff` | The valid hand-off of the current version, with the approved values, base versions, conditions and validity; `404` when no hand-off is valid. Earlier hand-offs are part of their version | Committer, approver |
| `GET /decisions/{decisionId}/reconciliation` | Read-back results and reconciliation outcome of the current hand-off | Committer, approver, escalation owner, auditor |
| `POST /decisions/{decisionId}/reconciliation/reasons` | Reason of the committer for a deviation | Committer |
| `POST /decisions/{decisionId}/reconciliation/dispositions` | Disposition on a deviation or a conflict; closure as not verified when the outcome stays unknown | Approver; escalation owner for `not-verified` |
| `POST /decisions/{decisionId}/reconciliation/confirmations` | When the outcome is unknown: the record that holds the commit, which is then read back, or confirmation that nothing was committed | Committer |

### Actions, evidence and decision log

| Method and path | Purpose | Roles |
| --- | --- | --- |
| `GET /cases/{caseId}/actions` | Non-binding actions of a case and their states | Any role; parameters for approver and auditor |
| `GET /actions/{actionId}` | One action with its transitions | Any role; parameters for approver and auditor |
| `GET /evidence/{hash}` | One evidence item, if the caller may see every cited source; a deleted item returns its deletion record | Approver (own decisions), auditor |
| `GET /log/records` | Audit records filtered by correlation, case, decision, action or event type | Auditor; approver for own decisions; records manager for retention and legal hold records |
| `POST /log/exports` | Start an audit export of a scope as of a time (default: now); returns an export resource ([audit export](06-decision-log-and-observability.md#68-access-queries-and-export)) | Auditor |
| `GET /log/exports/{exportId}` | Status of the export and, once it is completed, the signed export bundle | Auditor |
| `GET /log/verifications/latest` | Result of the latest ledger and chain verification | Auditor, operator |
| `GET /log/actor-references/{actorRef}` | Resolve an actor reference to the directory object ID of the person, from which a client application shows the name; each call is recorded as `actor-reference.resolved` | Auditor; approver and committer for the actors of their own decisions |
| `DELETE /log/actor-references/{actorRef}` | Erase the mapping of an actor reference under the erasure rule named by the parameter `rule`; refused under a legal hold; appends `actor-reference.erased` with the reference and the rule | Records manager |
| `POST /log/legal-holds` | Set a legal hold on a case or a decision type; appends `legal-hold.set` | Records manager |
| `DELETE /log/legal-holds/{holdId}` | Release a legal hold; appends `legal-hold.released` | Records manager |

### Configuration and health

| Method and path | Purpose | Roles |
| --- | --- | --- |
| `GET /decision-types` and `GET /decision-types/{id}` | Released decision types with their versions and the current switches | Any role |
| `PUT /decision-types/{id}/switches` | Emergency stop: switch the agent step, non-binding actions or intake off and on, or suspend the decision type; takes effect for all work not yet started when the change is committed ([deployment and operations](13-deployment-and-operations.md#134-configuration-management)) and is recorded as `config.switched` | Use-case owner; security operations |
| `GET /agents` and `GET /rule-sets` | Released agent specifications and rule sets with versions | Use-case owner, auditor |
| `GET /healthz`, `GET /readyz` | Liveness and readiness | Platform |

### Commands and transitions

Every transition that needs a person maps to one `POST` command, with the roles listed above; `.../` stands for `/decisions/{decisionId}/`. Commands on a reconciliation also name the `handoffId`.

| Transition | Command | Recorded as |
| --- | --- | --- |
| Awaiting decision to Approved | `.../approvals`, `.../consents` | `decision.approved`, `decision.consented` |
| Awaiting decision to Rejected, or to Closed without change | `.../rejections` with `rejected` or `no-change-needed` | `decision.rejected`, or `decision.closed` (`no-change`) |
| Reason for a deviation | `.../reconciliation/reasons` | `reconciliation.reason-recorded` |
| Committed with deviation to Closed, or to Proposed for a correction | `.../reconciliation/dispositions` with `accepted` (with a reason) or `correction`; after the deadline `closed`, optionally requesting a new run | `deviation.disposed`, then `decision.closed` or `proposal.superseded` |
| Conflict to Closed | `.../reconciliation/dispositions` with `closed`, optionally requesting a new run | `decision.closed`; `run.started` when the requested run opens |
| Outcome unknown to Handed off or Expired | `.../reconciliation/confirmations` with `committed` and `recordRef`, the object of the system of record that holds the commit, which is read back by object from the issue of the hand-off; or with `nothing-committed` | `reconciliation.confirmed`, then `readback.observed` or `decision.expired` |
| Outcome unknown to Closed, not verified | `.../reconciliation/dispositions` with `not-verified` | `decision.closed` (`not-verified`) |
| New run for a case | `/cases/{caseId}/runs` | A run request; `run.started` when the run opens |
| Case handled outside the solution | `/cases/{caseId}/closures` | `case.closed` (`handled-outside`); `decision.closed` for open decisions |

### Error types

| `type` (suffix) | Status | Meaning |
| --- | --- | --- |
| `superseded` | 409 | The version is no longer current |
| `expired` | 409 | The decision or approval has expired, or the validity of the hand-off has ended |
| `hash-mismatch` | 409 | `contentHash` does not match the version |
| `state-conflict` | 412 | The decision changed since the caller read it (`If-Match` is outdated); read it again |
| `precondition-required` | 428 | A command on a decision has no `If-Match` |
| `idempotency-conflict` | 422 | The `Idempotency-Key` was already used with another request |
| `request-in-progress` | 409 | A request with the same `Idempotency-Key` is still being processed; retry later |
| `cursor-expired` | 410 | The paging cursor or the event stream position is no longer available; read again from the start |
| `not-eligible` | 403 | The caller may not decide or consent on this decision |
| `self-approval` | 403 | The person who opened the case or supplied its triggering input tried to approve it |
| `evidence-not-visible` | 403 | The caller may not see a cited source |
| `rules-failed` | 422 | A deviation cannot be accepted because the committed values fail the rules |
| `validation` | 400 | The request does not match the schema |
| `authentication-failed` | 401 | The request has no valid bearer token |
| `forbidden` | 403 | The caller's roles or organisational scope do not permit the operation |
| `not-found` | 404 | The resource does not exist or is not visible to the caller, or the path is unknown |
| `method-not-allowed` | 405 | The path does not support the method |
| `legal-hold` | 409 | A legal hold prevents the erasure of an actor reference |
| `internal-error` | 500 | An unexpected error; the response carries only the correlation ID |
| `not-ready` | 503 | A readiness check failed |

Problem responses carry only `type`, `title` and `status`.

## 10.4 Examples

Decision with its current proposal version (abbreviated):

```json
{
  "decisionId": "dec-9A04",
  "version": 2,
  "contentHash": "sha256:5b8e...",
  "decisionType": "hello-decision@1",
  "state": "AwaitingDecision",
  "stateSequence": 7,
  "deadline": "2026-11-30T14:00:00Z",
  "options": [
    {
      "optionId": "OPT-1",
      "rank": 1,
      "feasible": true,
      "values": [ { "name": "effortHours", "value": 6, "origin": "calculated", "source": "estimate_effort", "sourceVersion": "3" } ],
      "ruleResults": [ { "ruleSet": "hello-limits@1.2.0", "rule": "within-limit", "result": "pass" } ],
      "rationale": { "text": "Lowest effort within the limit.", "origin": "ai", "citations": ["src:guidance-12@4"] }
    },
    {
      "optionId": "OPT-2",
      "rank": null,
      "feasible": false,
      "ruleResults": [ { "ruleSet": "hello-limits@1.2.0", "rule": "within-limit", "result": "fail", "reason": "over-limit" } ]
    }
  ],
  "requiredApprovals": [ { "role": "HelloApprover", "scope": "unit-7" } ],
  "versions": { "agent": "hello-explorer@1", "prompt": "hello-explorer-v1", "model": "reasoning:example-model@2026-01" },
  "searchComplete": true
}
```

Approval request:

```http
POST /api/v1/decisions/dec-9A04/approvals
Authorization: Bearer <token>
If-Match: "2:sha256:5b8e...:7"
Idempotency-Key: 6f1d1c1e-7a4b-4f0e-9c55-2c1f0d9f8a10
Content-Type: application/json

{
  "version": 2,
  "contentHash": "sha256:5b8e...",
  "selectedOption": "OPT-1",
  "acknowledgements": [],
  "reason": "Lowest effort, no warnings."
}
```

Hand-off record:

```json
{
  "handoffId": "ho-31C7",
  "decisionId": "dec-9A04",
  "version": 2,
  "contentHash": "sha256:5b8e...",
  "optionId": "OPT-1",
  "recipient": { "role": "HelloCommitter", "scope": "unit-7" },
  "change": [ { "field": "plannedEffort", "value": 6, "unit": "h", "source": "decision record" } ],
  "baseVersions": [ { "object": "sample-record:R-17", "version": "7" } ],
  "conditions": [],
  "referenceField": "ho-31C7",
  "validUntil": "2026-11-30T18:00:00Z"
}
```

## 10.5 Events

Client applications receive changes through an event stream of the Decision API instead of polling. `GET /events` (Server-Sent Events, `text/event-stream`) delivers the events in the caller's scope as CloudEvents in JSON: the client-relevant subset of the [event catalogue](06-decision-log-and-observability.md#64-event-catalogue), namely `case.*`, `proposal.versioned`, `proposal.superseded`, `decision.*`, `handoff.*`, `readback.observed`, `reconciliation.*`, `deviation.disposed` and `action.*`.

| Concern | Rule |
| --- | --- |
| Authentication | The bearer token in the `Authorization` header. The stream ends when the token expires, and each event is checked against the caller's current rights |
| Resume | The SSE `id` of each event is its position in the stream. A client reconnects with `Last-Event-ID` and receives the events after that position. Positions are kept for a configured period; an older position is refused with `cursor-expired`, and the client reads its resources again |
| Start | A client opens the stream before it reads the resources it shows, and ignores decision events whose `stateSequence` is not newer than the state it has read |
| Hand-offs | A client shows hand-off values only from a read of `GET /decisions/{decisionId}/handoff` made after its last reconnect; that read returns only a valid hand-off |

Events carry identifiers, states and, for decisions, the state sequence, never content; the client reads the resource it needs with the caller's token.

## 10.6 Partner API (cloud zone)

Partners use a separate API in the cloud zone behind the Application Gateway and API Management. Each partner sees only its own partition.

| Method and path | Purpose |
| --- | --- |
| `POST /partner/v1/messages` | Submit a structured message (type, references, fields); no attachments |
| `GET /partner/v1/messages/{messageId}` | Status of a submitted message (received, held, accepted, rejected) without internal detail |
| `GET /partner/v1/requests` | Requests addressed to the partner, from released message types |
| `POST /partner/v1/requests/{requestRef}/responses` | Respond to a request |

Partner systems authenticate with a client credential (certificate) and mutual TLS. Their tokens are app-only tokens for the partner API's own application, with one app role per partner. Application Gateway and API Management check the certificate, the token and the request as described for the [cloud zone](08-azure-architecture.md#83-cloud-zone). API Management removes partner headers that a client sends. `partner-exchange` accepts calls only from API Management, validates the token again and derives the partner partition from the token's client application ([data protection](09-security.md#95-data-protection)); a body that names another partner is refused. In a test environment whose pipeline cannot register applications, partner tokens come from a test issuer ([test environment](12-test-environment.md#125-tier-a-design)).

## 10.7 Internal interfaces

These interfaces are not offered to client applications. Extensions implement or call them ([extending the framework](11-extending-the-framework.md)).

| Interface | Provider | Consumer | Operations |
| --- | --- | --- | --- |
| Run registration | `decision-service` | `workflow-host` (local zone), `evaluation-runner`; `tool-gateway` for withdrawn sources | Open a run for a case, decision type and workflow version; returns the run ID and a signed run token, and records the label of the input that triggered the case; the request carries no label. Renew the token of an open run without changing its scope or budgets. Submit the proposal version, accepted once per run, only from the most recent run of the decision and only from a run with a recorded input label (otherwise `refused:unlabelled-run`). Read the run requests that `decision-service` records with the change that needs them (a person's request, a supersession, a correction). Report validated events, and changed or withdrawn sources with their current versions, that affect open decisions. The workflow host, and the evaluation runner for its evaluation runs, records the outcome of its run in the operational store with `run.completed` or `run.stopped`; the run record stays unwritable for both |
| Tool invocation | `tool-gateway` | `workflow-host` and `evaluation-runner` with a run token; under their own identities, `workflow-host` for the validation of a candidate and `decision-service` for re-checks | Invoke a tool by name with arguments; returns a result with provenance or an outcome code |
| Rule evaluation | `tool-gateway` | `workflow-host` and `evaluation-runner` with a run token; `decision-service` for re-checks | Evaluate rule sets for a list of options; rank feasible options. The rule sets and the ranking objective come from the workflow definition that the run token names or, for a re-check, from the proposal version ([responsibilities of the tool gateway](04-agent-and-rules-framework.md#responsibilities-of-the-tool-gateway)) |
| Read connector | `connector-host` | `tool-gateway`, `decision-service`; `workflow-host` for the change feed | Read by query; change feed since a position; read-back by hand-off ID, or by object and time window, optionally with the committing user, returning each candidate as a `CommittedChange` with commit time, author, changed fields and versions; validation of the references and sender of a candidate (`tool-gateway` only) |
| Action requests | `action-executor` | `workflow-host` and `decision-service` write action requests and cancellations to tables in the operational store, each with its audit record in one transaction ([non-binding actions](05-decision-and-action-protocol.md#55-non-binding-actions)); the executor reads them | Request with key and expiry time (`expiresAt`), cancel by key, status by key; a cancellation is final |
| Exchange envelope | `boundary-gateway`, `exchange-relay` | Both zones | CloudEvents envelope over Service Bus ([zone exchange](07-zone-exchange.md)) |
| Notification requests | `notification-service` | `decision-service` through the outbox | A notification request names the approver role, the decision ID and the deadline; the notification service composes the link from its own configuration and sends it through its channel; it never reads decision content |

Internal interfaces answer errors with the problem details of [section 10.3](#103-decision-api). An error or refusal for which section 10.3 has no type, for example a run for a suspended decision type or an unavailable source behind a tool, answers `409` with its outcome code as its type (`refused:suspended`, `source-unavailable`), so that the caller can record it as the outcome of its step.

---

Reviewed and curated with the help of AI.
