# 11. Extending the framework

The framework stays generic. A use case is built by adding extensions at defined points, each with a template, required tests and an approval. This document lists the extension points and the rules for each. The templates themselves follow with the reference implementation in the `templates` folder.

## 11.1 Extension points

| Extension | What it adds | Template | Required tests | Approved by |
| --- | --- | --- | --- | --- |
| Use-case canvas | The answers to the questions in [section 3.8](03-logical-architecture.md#38-mapping-a-use-case-to-the-building-blocks), including the applicability record | `templates/use-case-canvas.md` | Applicability record reviewed | Use-case owner, design authority; legal and data protection for the applicability record |
| Workflow | A workflow definition with its candidate provider ([workflow definition](#workflow-definition)) | `templates/workflow/` | Rules-only path end to end; fallback with the agent step off; same candidates in the same order for the same inputs; no resume across workflow versions | Use-case owner, design authority |
| Agent | Specification, prompt template, output schema | `templates/agent/` | Manifest within the decision right; output schema; evaluation set | Design authority |
| Tool | A typed read, retrieval or calculation capability for agents | `templates/tool/` | Strict argument schema; scope enforcement; provenance; outcome codes | Design authority |
| Rule set | Deterministic checks with a capability contract | `templates/rule-set/` | Golden cases including not-assessable inputs | Owning business function |
| Calculation adapter | Access to a domain engine on scenario copies | `templates/calculation-adapter/` | Base-version handling; not-assessable on engine failure | Owning business function |
| Read connector | Reads, change feed and read-back of a system of record | `templates/connector/` | Read-only check; matching rule; commit time, author and versions of each candidate; intervening change; stale versions | System owner |
| Action adapter | A qualified non-binding action | `templates/action-adapter/` | Status query after a lost response; deduplication by key; fixed expiry time; cancellation; expiry | Use-case owner and system owner |
| Message type | Schema and, for outbound types, a release contract | `templates/message-type/` | Schema validation; release refusals; duplicates | Data owner |
| Notification channel | A channel of the notification service, for example Microsoft Graph for Teams activity feed notifications and e-mail | `templates/notification-channel/` | A link only, no decision content; expired requests not sent | Security and use-case owner |
| Decision type | Routing, validity, hand-off and read-back configuration | `templates/decision-type/` | Routing; segregation of duties; expiry; reconciliation outcomes | Use-case owner |
| Model role | A role-to-endpoint mapping, a client profile and a model register entry | `templates/model-role/` | Client profile tests; evaluation on the agent's evaluation set | Design authority |
| Evaluation set | Case families with cases, twins and failure cases; targets with tolerances; the decision method | `templates/evaluation-set/` | Runs against the agent and the rules-only flow; no case family in both the development and the held-out set | Use-case owner; a relaxed target is also reviewed by independent oversight |

Paths that define authority boundaries (agent manifests, permission configuration, release contracts, rule sets, decision types) have code owners, so that a change needs the approval of the responsible function.

## 11.2 Onboarding a use case

```mermaid
flowchart TD
    accTitle: Onboarding a use case
    accDescr: The canvas comes first, then connectors and calculations, rule sets and the ranking objective, the workflow definition with the rules-only flow, and the decision type with hand-off and read-back. The agent, its tools and its prompt follow and are revised until the evaluation against the rules-only flow passes the evaluation gate. The use case is then released at R0 to R2. Action adapters and limits follow only when the evidence supports R3.
    A["Use-case canvas"] --> B["Connectors and calculations"]
    B --> C["Rule sets and ranking objective"]
    C --> D["Workflow definition and rules-only flow"]
    D --> E["Decision type, hand-off and read-back"]
    E --> F["Agent, tools and prompt"]
    F --> G["Evaluation against the rules-only flow"]
    G --> H{"Evaluation gate passed?"}
    H -- "Yes" --> I["Release at R0 to R2"]
    H -- "No" --> F
    I --> J{"Evidence supports R3?"}
    J -- "Yes" --> K["Action adapter and limits"]
    J -- "No" --> L["Stay at R2 or below"]
```

The order matters: the rules-only flow exists before the agent, so that the agent is measured against it, and non-binding actions come last, after the evidence from operation supports them.

### Workflow definition

A use case writes no workflow code; its own code lives only in tools, rule sets, calculation adapters, connectors and action adapters. A **workflow definition** binds the standard workflow of [section 4.4](04-agent-and-rules-framework.md#44-the-standard-workflow) to a decision type: trigger (candidate event type and schema version), validation of references and sender, context tools, candidate provider, optional agent, rule sets, ranking objective and an optional non-binding action (action type, the option values that form its parameters, its validity), which the workflow requests for the first-ranked option where the switch R3 is on and the limits rule set of the decision type passes. It is configuration in `config/workflows/`, released like code; cloud intake has none ([intake in the cloud zone](04-agent-and-rules-framework.md#intake-in-the-cloud-zone)).

```yaml
# Illustrative workflow definition of the hello-world sample
workflow: hello-request
version: 1
appliesTo: new-proposals
decisionType: hello-decision
trigger: org.example.exchange.candidate-event.v1
validation: get_reference_record
contextTools: [get_reference_record]
candidateProvider: list_hello_options
agent: hello-explorer@1   # optional; without it, the workflow is the rules-only flow
ruleSets: [hello-limits]
rankingObjective: [no_unacknowledged_warning, "lowest:effortHours", option_id]
# optional non-binding action, requested for the first-ranked option:
# action: {actionType: sample-hold, parameters: {effortHours: effortHours}, validitySeconds: 1800}
```

- **Candidate provider.** A deterministic tool that lists every candidate option for a case from a catalogue or query, with source versions, in the same order for the same inputs. It supplies the candidates of the rules-only flow and of the fallback; they pass the same rule sets and ranking as candidates that an agent nominates.
- **One active definition per trigger.** The release pipeline refuses a second active definition for the same trigger and decision type, and a definition that names anything unreleased.
- **Version per run.** The run record names the workflow and its version. A run whose checkpoint another workflow version wrote stops with `workflow-version-changed` (`run.stopped`), and a new run can be requested. This is the default; an adopter may instead keep the earlier version deployed until its runs end. Open decisions follow the `appliesTo` attribute of the release ([section 5.2](05-decision-and-action-protocol.md#52-decision-lifecycle)).

## 11.3 Adding an agent

1. Write the agent specification ([agent specification](04-agent-and-rules-framework.md#45-agent-specification)): purpose, decision right, zone, model role, tools, output schema, budgets, second-round triggers, evaluation set.
2. Write the prompt template. It contains instructions only: no real data, no sensitive examples, no expected results. Untrusted content is inserted by the framework as a delimited data element.
3. Define the output schema. Every value the agent mentions refers to a tool result or an option ID; free numbers are not part of the schema.
4. Build the evaluation set in case families, with failure cases and the mandatory cases marked ([evaluation sets](14-evaluation-and-governance.md#143-evaluation-sets)).
5. Run the evaluation against the rules-only flow. Release only if the evaluation gate passes ([release gate](14-evaluation-and-governance.md#145-release-gate)).

The release pipeline refuses an agent whose manifest contains a tool category above its decision right.

## 11.4 Adding a tool

| Element | Rule |
| --- | --- |
| Name and description | The description tells the model what the tool returns and what its result does not establish (for example "availability is not feasibility") |
| Category | Read, retrieval, calculation, rule pre-check or drafting; checked against the decision right of every agent that uses the tool |
| Argument schema | Strict JSON schema; no free-form paths, URLs, queries, methods or identities |
| Result schema | Records with `source`, `sourceId`, `sourceVersion` and `retrievedAt`, each with its data class and access restrictions |
| Scope | The tool applies the access scope that the gateway resolves from the run; it never accepts a scope from the arguments. A validation tool returns only the validation result, never record content |
| Errors | Outcome codes only: `source-unavailable`, `source-refused`, `not-found`, `budget-exhausted`, `invalid-arguments` |
| Limits | Timeout and maximum result size |
| Implementation | In `tool-gateway`; system-of-record reads go through `connector-host` |

## 11.5 Adding a rule set

1. Write the capability contract: inputs with sources, method and owner, outputs, behaviour when not assessable, golden tests ([rule sets](04-agent-and-rules-framework.md#47-rule-sets)).
2. Implement the rule set behind the fixed interface: evaluate a list of options against facts and parameters, and return one result per rule and option (`pass`, `warning`, `fail`, `not_assessed`) with reason codes and the facts used. Compose it from the [generic building blocks](04-agent-and-rules-framework.md#generic-building-blocks) where they fit.
3. Keep thresholds and limits as parameters in configuration, released with the rule set.
4. Write golden tests for representative and boundary cases, including every not-assessable path.
5. Classify the rule set. If it supports a safety-relevant function, deploy it in its own unit and follow the operator's qualification process.

## 11.6 Adding a system-of-record connector

A read connector offers four capabilities. Each is optional, but a decision type that hands off to a system needs a read-back from it with the evidence below; there is no hand-off without read-back.

| Capability | Contract |
| --- | --- |
| Read | Queries with typed parameters; results with source ID and version; access scope applied |
| Validation | Whether each referenced object exists, its version and organisational unit, and whether the sender may report on it; no record content and no access scope; called only by the tool gateway for the validation tool of a workflow definition |
| Change feed | Changes since a position (polling or change data capture); processed idempotently, through an inbox where a change opens or updates a case; each change carries its source system and source version, the organisational unit, data class and access restrictions of the changed record and, where the system records one, the value of the reference field |
| Read-back | Finds committed changes by the hand-off ID in a reference field, or by object and time window, optionally with the committing user, never by values; returns every candidate as a `CommittedChange` ([read-back](05-decision-and-action-protocol.md#54-read-back-and-reconciliation)) |

```python
class ReadConnector(Protocol):
    """Interface of a read connector; implementations hold read-only credentials."""

    def read(self, query: Query, scope: AccessScope) -> list[SourceRecord]: ...

    def changes(self, since: FeedPosition) -> ChangeBatch: ...

    def read_back(self, match: MatchRule) -> list[CommittedChange]: ...


class ReferenceValidator(Protocol):
    """Validation of the references and the sender of a candidate; returns no record content."""

    def validate(self, object_ids: list[str], sender: str) -> list[ReferenceCheck]: ...
```

Rules:

- The connector's credentials are read-only. A test calls each known write and commit interface of the system with them and expects a refusal.
- Connectors never transform values into business conclusions; rule sets do that.
- A source version that is older than the last applied version of the same object is reported, not applied.

## 11.7 Adding a non-binding action adapter

Check the qualification first ([non-binding actions](05-decision-and-action-protocol.md#55-non-binding-actions)): non-binding by terms or internal rules, cancellable at no cost, expires on its own at a fixed expiry time, deduplicates requests and supports cancellation and status by a key the solution assigns, and limits set by the use-case owner.

```python
class ActionAdapter(Protocol):
    """Interface of a non-binding action; implemented only in the action executor."""

    def request(self, key: IdempotencyKey, parameters: ActionParameters, expires_at: datetime) -> ActionOutcome: ...

    def cancel(self, key: IdempotencyKey) -> ActionOutcome: ...

    def status(self, key: IdempotencyKey) -> ActionOutcome: ...
```

The template's tests cover the cases of [non-binding actions](05-decision-and-action-protocol.md#55-non-binding-actions): a lost response to a request or a cancellation, a not-found status, the same key twice or with other parameters, a cancellation while a request is unanswered, R3 switched off or a shared limit used up before dispatch, and expiry without conversion.

## 11.8 Adding a message type

1. Define the JSON schema of the payload and the direction.
2. For an outbound type, write the release contract ([release contract](07-zone-exchange.md#77-release-contract)) with the source of each field, and obtain the data owner's approval.
3. Configure the queue: name by direction, sessions if order matters, maximum delivery count. A request type takes `expiresat` from its producing record ([message envelope](07-zone-exchange.md#74-message-envelope)); other types get a time to live longer than the longest tolerated link outage.
4. Write tests: valid messages pass; each forbidden field, value or combination is refused by the release check, as are references that were not released or were released to another recipient; duplicates are discarded, and a changed message with a known ID is refused; unknown versions are refused; an expired request is neither sent nor applied.

## 11.9 Adding a decision type

Declare every field of the [decision type configuration](05-decision-and-action-protocol.md#58-decision-type-configuration). Test the routing, the refusal of self-approval, approvals for different options, expiry, supersession and each reconciliation outcome.

## 11.10 Adding or changing a model role

1. Add the model to the [model register](14-evaluation-and-governance.md#147-governance).
2. Map the role to the endpoint per zone in configuration. Only models served in the local zone may receive data of the protected class.
3. Run the client profile tests and the evaluation sets of every agent that uses the role. A change goes live only when it passes the evaluation gate; a fallback profile passes it before it can be selected.

## 11.11 Optional: tools for other agent products

Organisations may want agents built with other products to use the same read tools. A Model Context Protocol (MCP) server can act as a facade on the tool gateway, with the same manifests, scopes, budgets and logging. The reference implementation does not include it, and it must never expose decision, action or commit operations.

---

Reviewed and curated with the help of AI.
