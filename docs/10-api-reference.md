# 10. API reference

The reference architecture contains no end-user application. Client applications (a workspace, a chat integration, a line-of-business application or a mobile app) use the **Decision API** of the local zone. Partners use the **partner API** of the cloud zone. This document describes both, the event stream, and the internal interfaces that extensions implement. The formal OpenAPI and JSON Schema contracts follow with the reference implementation in the `contracts` folder.

## 10.1 Design rules

| Rule | Realisation |
| --- | --- |
| Resource-oriented HTTP API | JSON over HTTPS; OpenAPI 3.1 description; base path `/api/v1` |
| Authentication | Microsoft Entra ID bearer tokens (OAuth 2.0); the audience is the Decision API application |
| Authorisation on the server | App roles plus attributes (organisational scope, clearance) checked for every request; client applications only hide what the server refuses anyway |
| Version binding and concurrency | Decisions are made on a specific proposal version: requests carry `version` and `contentHash`. The `ETag` of a decision is `"<version>:<contentHash>:<stateSequence>"`, where the state sequence increases with every recorded approval, consent or state change; a request with an outdated `If-Match` is refused with `state-conflict`, so that two approvers cannot select different options unnoticed |
| Idempotency | `POST` requests accept an `Idempotency-Key` header; a repeated request with the same key returns the original result |
| Correlation | `X-Correlation-Id` is accepted or generated and returned; it appears in every log entry |
| Errors | RFC 9457 problem details (`application/problem+json`) with stable `type` values; errors never echo content |
| Paging | Cursor-based with a `next` link; a maximum page size per resource |
| Content labels | Every element of a proposal carries its origin: `ai`, `calculated` or `person`; free text from models or partners is plain text, never markup |
| Evidence access | Evidence is returned only if the caller may see every cited source; otherwise the element is withheld and marked as such |

## 10.2 Resource model

```mermaid
classDiagram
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
        validUntil
        fields
    }
    class Reconciliation {
        outcome
        disposition
    }
    class Action {
        actionId
        idempotencyKey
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
    Decision "1" --> "0..1" Handoff
    Handoff "1" --> "*" Reconciliation
    ProposalVersion "*" --> "*" EvidenceItem : cites
```

## 10.3 Decision API

### Roles

| Role | Scope |
| --- | --- |
| Reader | Views cases, decisions and runs within the caller's organisational scope; every other role includes it |
| Approver | Decides and consents on decisions routed to the caller |
| Committer | Receives hand-offs, records reasons for deviations and confirms commits |
| Use-case owner | Owns decision types; requests new runs; operates the switches of the decision type |
| Auditor | Reads audit records and evidence, and exports the decision log |
| Operator | Reads run traces and health without evidence content |
| Records manager | Manages legal holds, retention reports and the erasure of actor references |

### Cases and runs

| Method and path | Purpose | Roles |
| --- | --- | --- |
| `GET /cases` | List cases in the caller's scope; filters for state, decision type and time | Any role |
| `GET /cases/{caseId}` | Case with its decisions, actions and current state | Any role |
| `POST /cases/{caseId}/runs` | Request a new run, for example a new search with a changed constraint permitted by the decision type | Approver, use-case owner |
| `GET /runs/{runId}` | Status and outcome of a run | Any role |
| `GET /runs/{runId}/trace` | Steps, timings and outcome codes; evidence references the caller may open | Approver, auditor, operator (without evidence) |

### Decisions

| Method and path | Purpose | Roles |
| --- | --- | --- |
| `GET /decisions` | Decision queue; `assignedTo=me`, state and deadline filters | Approver, committer, use-case owner, auditor |
| `GET /decisions/{decisionId}` | Current state, current version, deadline, required approvals and consents | Approver, committer, auditor |
| `GET /decisions/{decisionId}/versions/{version}` | Proposal version: options, rule results, ranking, rejected options with reasons, citations, origin labels | Approver, auditor |
| `POST /decisions/{decisionId}/approvals` | Approve one option of a version | Eligible approver |
| `POST /decisions/{decisionId}/consents` | Consent required by the selected option | Eligible consenting role |
| `POST /decisions/{decisionId}/rejections` | Reject all options, with a reason; optionally request a new run | Eligible approver |

### Hand-off and reconciliation

| Method and path | Purpose | Roles |
| --- | --- | --- |
| `GET /decisions/{decisionId}/handoff` | Hand-off record with the approved values, base versions, conditions and validity | Committer, approver |
| `GET /decisions/{decisionId}/reconciliation` | Read-back result and reconciliation outcome | Committer, approver, auditor |
| `POST /decisions/{decisionId}/reconciliation/reasons` | Reason of the committer for a deviation | Committer |
| `POST /decisions/{decisionId}/reconciliation/dispositions` | Disposition of the approver: accepted with reason, or corrected | Approver |
| `POST /decisions/{decisionId}/reconciliation/confirmations` | Confirmation of what was committed when the outcome is unknown | Committer |

### Actions, evidence and decision log

| Method and path | Purpose | Roles |
| --- | --- | --- |
| `GET /cases/{caseId}/actions` | Non-binding actions of a case and their states | Approver, auditor |
| `GET /actions/{actionId}` | One action with its transitions | Approver, auditor |
| `GET /evidence/{hash}` | One evidence item, if the caller may see every cited source; a deleted item returns its deletion record | Approver (own decisions), auditor |
| `GET /log/records` | Audit records filtered by correlation, case, decision or action | Auditor; approver for own decisions |
| `POST /log/exports` | Start an audit export of a scope; returns an export resource | Auditor |
| `GET /log/exports/{exportId}` | Status and download of a signed export bundle | Auditor |
| `GET /log/verifications/latest` | Result of the latest ledger and chain verification | Auditor, operator |
| `GET /log/actor-references/{actorRef}` | Resolve an actor reference to the person; each call is recorded as `actor-reference.resolved` | Auditor |
| `DELETE /log/actor-references/{actorRef}` | Erase the mapping of an actor reference; refused under a legal hold; appends `actor-reference.erased` | Records manager |

### Configuration and health

| Method and path | Purpose | Roles |
| --- | --- | --- |
| `GET /decision-types` and `GET /decision-types/{id}` | Released decision types with their versions and the current switches | Any role |
| `PUT /decision-types/{id}/switches` | Emergency stop: switch the agent step, non-binding actions or intake off and on; takes effect immediately and is recorded as `config.switched` | Use-case owner; security operations |
| `GET /agents` and `GET /rule-sets` | Released agent specifications and rule sets with versions | Use-case owner, auditor |
| `GET /healthz`, `GET /readyz` | Liveness and readiness | Platform |

### Error types

| `type` (suffix) | Status | Meaning |
| --- | --- | --- |
| `superseded` | 409 | The version is no longer current |
| `expired` | 409 | The decision or approval has expired |
| `hash-mismatch` | 412 | `contentHash` does not match the version |
| `state-conflict` | 409 | The decision changed since the caller read it (`If-Match` is outdated); read it again |
| `not-eligible` | 403 | The caller may not decide or consent on this decision |
| `self-approval` | 403 | The person who opened the case or supplied its triggering input tried to approve it |
| `evidence-not-visible` | 403 | The caller may not see a cited source |
| `rules-failed` | 422 | A deviation cannot be accepted because the committed values fail the rules |
| `validation` | 400 | The request does not match the schema |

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
  "recipient": { "role": "HelloCommitter", "scope": "unit-7" },
  "change": [ { "field": "plannedEffort", "value": 6, "unit": "h", "source": "decision record" } ],
  "baseVersions": [ { "object": "sample-record:R-17", "version": "7" } ],
  "conditions": [],
  "referenceField": "dec-9A04",
  "validUntil": "2026-11-30T18:00:00Z",
  "followUp": "entry-with-read-back"
}
```

## 10.5 Events

Client applications receive changes through an event stream of the Decision API instead of polling:

| Interface | Content |
| --- | --- |
| `GET /events` (Server-Sent Events) | Events in the caller's scope, as CloudEvents in JSON. The stream carries the client-relevant subset of the [event catalogue](06-decision-log-and-observability.md#64-event-catalogue): `case.*`, `proposal.versioned`, `proposal.superseded`, `decision.*`, `handoff.*`, `readback.observed`, `reconciliation.*`, `deviation.disposed`, `action.*` |
| Webhook subscriptions (optional) | The same events, signed, to endpoints inside the operator network that an administrator registers |

Events carry identifiers and states, never content; the client reads the resource it needs with the caller's token. Notifications outside the operator network (chat, e-mail) are sent by the notification service of the cloud zone and contain a link only.

## 10.6 Partner API (cloud zone)

Partners use a separate API in the cloud zone behind the Application Gateway and API Management. Each partner sees only its own partition.

| Method and path | Purpose |
| --- | --- |
| `POST /partner/v1/messages` | Submit a structured message (type, references, fields); no attachments |
| `GET /partner/v1/messages/{messageId}` | Status of a submitted message (received, held, accepted, rejected) without internal detail |
| `GET /partner/v1/requests` | Requests addressed to the partner, from released message types |
| `POST /partner/v1/requests/{requestRef}/responses` | Respond to a request |

Partner systems authenticate with a client credential (certificate) and mutual TLS; The Application Gateway verifies the client certificate and forwards it to API Management, which validates issuer, audience and app role of the token, checks that the token's client application matches the certificate, applies quotas and validates requests against the API schema.

## 10.7 Internal interfaces

These interfaces are not offered to client applications. Extensions implement or call them ([extending the framework](11-extending-the-framework.md)).

| Interface | Provider | Consumer | Operations |
| --- | --- | --- | --- |
| Run registration | `decision-service` | `workflow-host` | Open a run for a case and decision type; returns the run ID and a signed run token |
| Tool invocation | `tool-gateway` | `workflow-host`; `decision-service` and `evaluation-runner` for reads and rule evaluation | Invoke a tool by name with arguments and the run token; returns a result with provenance or an outcome code |
| Rule evaluation | `tool-gateway` | `workflow-host`, `decision-service` | Evaluate rule sets for a list of options; rank feasible options |
| Read connector | `connector-host` | `tool-gateway`, `decision-service` | Read by query; change feed since a position; read-back by decision ID or matching rule |
| Action requests | `action-executor` | `workflow-host` and `decision-service` write action requests to a table in the operational store, in the same transaction as their state change; the executor reads them | Request with key, cancel by key, status by key |
| Exchange envelope | `boundary-gateway`, `exchange-relay` | Both zones | CloudEvents envelope over Service Bus ([zone exchange](07-zone-exchange.md)) |

---

Reviewed and curated with the help of AI.
