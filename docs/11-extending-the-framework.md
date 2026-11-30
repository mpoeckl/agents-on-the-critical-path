# 11. Extending the framework

The framework stays generic. A use case is built by adding extensions at defined points, each with a template, required tests and an approval. This document lists the extension points and the rules for each. The templates themselves follow with the reference implementation in the `templates` folder.

## 11.1 Extension points

| Extension | What it adds | Template | Required tests | Approved by |
| --- | --- | --- | --- | --- |
| Use-case canvas | The answers to the questions in [section 3.8](03-logical-architecture.md#38-mapping-a-use-case-to-the-building-blocks) | `templates/use-case-canvas.md` | n/a | Use-case owner, design authority |
| Agent | Specification, prompt template, output schema | `templates/agent/` | Manifest within the decision right; output schema; evaluation set | Design authority |
| Tool | A typed read, retrieval or calculation capability for agents | `templates/tool/` | Strict argument schema; scope enforcement; provenance; outcome codes | Design authority |
| Rule set | Deterministic checks with a capability contract | `templates/rule-set/` | Golden cases including not-assessable inputs | Owning business function |
| Calculation adapter | Access to a domain engine on scenario copies | `templates/calculation-adapter/` | Base-version handling; not-assessable on engine failure | Owning business function |
| Read connector | Reads, change feed and read-back of a system of record | `templates/connector/` | Read-only check; matching rule; stale versions | System owner |
| Action adapter | A qualified non-binding action | `templates/action-adapter/` | Status query after a lost response; cancellation; expiry | Use-case owner and system owner |
| Message type | Schema and, for outbound types, a release contract | `templates/message-type/` | Schema validation; release refusals; duplicates | Data owner |
| Decision type | Routing, validity, hand-off and read-back configuration | `templates/decision-type/` | Routing; segregation of duties; expiry; reconciliation outcomes | Use-case owner |
| Model role | A role-to-endpoint mapping and a model register entry | `templates/model-role/` | Evaluation on the agent's evaluation set | Design authority |
| Evaluation set | Cases, twins and failure cases | `templates/evaluation-set/` | Runs against the agent and the rules-only flow | Use-case owner |

Paths that define authority boundaries (agent manifests, permission configuration, release contracts, rule sets, decision types) have code owners, so that a change needs the approval of the responsible function.

## 11.2 Onboarding a use case

```mermaid
flowchart LR
    A["Use-case canvas"] --> B["Connectors and calculations"]
    B --> C["Rule sets and ranking objective"]
    C --> D["Rules-only flow"]
    D --> E["Decision type, hand-off and read-back"]
    E --> F["Agent, tools and prompt"]
    F --> G["Evaluation against the rules-only flow"]
    G --> H{"Targets met?"}
    H -- "Yes" --> I["Release at R0 to R2"]
    H -- "No" --> F
    I --> J{"Evidence supports R3?"}
    J -- "Yes" --> K["Action adapter and limits"]
    J -- "No" --> L["Stay at R2 or below"]
```

The order matters: the rules-only flow exists before the agent, so that the agent is measured against it, and non-binding actions come last, after the evidence from operation supports them.

## 11.3 Adding an agent

1. Write the agent specification ([agent specification](04-agent-and-rules-framework.md#45-agent-specification)): purpose, decision right, zone, model role, tools, output schema, budgets, second-round triggers, evaluation set.
2. Write the prompt template. It contains instructions only: no real data, no sensitive examples, no expected results. Untrusted content is inserted by the framework as a delimited data element.
3. Define the output schema. Every value the agent mentions refers to a tool result or an option ID; free numbers are not part of the schema.
4. Build the evaluation set: representative cases, twins that differ in one fact which must change the recommendation, and failure cases ([evaluation](14-evaluation-and-governance.md)).
5. Run the evaluation against the rules-only flow. Release only if the targets are met.

The release pipeline refuses an agent whose manifest contains a tool category above its decision right.

## 11.4 Adding a tool

| Element | Rule |
| --- | --- |
| Name and description | The description tells the model what the tool returns and what its result does not establish (for example "availability is not feasibility") |
| Category | Read, retrieval, calculation, rule pre-check or drafting; checked against the decision right of every agent that uses the tool |
| Argument schema | Strict JSON schema; no free-form paths, URLs, queries, methods or identities |
| Result schema | Records with `source`, `sourceId`, `sourceVersion` and `retrievedAt`; data class of the result |
| Scope | The tool applies the access scope that the gateway resolves from the run; it never accepts a scope from the arguments |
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

A read connector offers three capabilities. Each is optional, but a decision type that hands off to a system needs a read-back from it.

| Capability | Contract |
| --- | --- |
| Read | Queries with typed parameters; results with source ID and version; access scope applied |
| Change feed | Changes since a position (polling or change data capture); processed through an inbox for idempotency; each change carries its source version |
| Read-back | Finds a committed change by decision ID in a reference field, or by a matching rule (object, values, user, time window); returns all candidate matches so that ambiguity is visible |

```python
class ReadConnector(Protocol):
    """Interface of a read connector; implementations hold read-only credentials."""

    def read(self, query: Query, scope: AccessScope) -> list[SourceRecord]: ...

    def changes(self, since: FeedPosition) -> ChangeBatch: ...

    def read_back(self, match: MatchRule) -> list[SourceRecord]: ...
```

Rules:

- The connector's credentials are read-only. A test calls each known write and commit interface of the system with them and expects a refusal.
- Connectors never transform values into business conclusions; rule sets do that.
- A source version that is older than the last applied version of the same object is reported, not applied.

## 11.7 Adding a non-binding action adapter

Check the qualification first ([non-binding actions](05-decision-and-action-protocol.md#55-non-binding-actions)): non-binding by terms or internal rules, cancellable at no cost, expires on its own, supports cancellation and status by a key the solution assigns, and limits set by the use-case owner.

```python
class ActionAdapter(Protocol):
    """Interface of a non-binding action; implemented only in the action executor."""

    def request(self, key: IdempotencyKey, parameters: ActionParameters, expires_in: timedelta) -> ActionOutcome: ...

    def cancel(self, key: IdempotencyKey) -> ActionOutcome: ...

    def status(self, key: IdempotencyKey) -> ActionOutcome: ...
```

| Test | Expected behaviour |
| --- | --- |
| The response to a request is lost | The executor queries the status with the same key; it never sends a second request |
| The decision is rejected, expires or is superseded | The action is cancelled |
| No one converts the action | The action expires at the counterparty and the state becomes `Expired` |
| Limits are exceeded | The limits rule set refuses the request before it is sent |

## 11.8 Adding a message type

1. Define the JSON schema of the payload and the direction.
2. For an outbound type, write the release contract ([release contract](07-zone-exchange.md#77-release-contract)) and obtain the data owner's approval.
3. Configure the queue: name by direction, sessions if order matters, time to live, maximum delivery count.
4. Write tests: valid messages pass; each forbidden field, value or combination is refused by the release check; duplicates are discarded; unknown versions are refused.

## 11.9 Adding a decision type

Declare the fields listed in [decision type configuration](05-decision-and-action-protocol.md#58-decision-type-configuration): maximum decision right, approver mapping and consents, segregation of duties, deadline and approval validity, hand-off template, read-back matching rule, R3 switch and limits, escalation owner, rules-only fallback, retention class. Test the routing, the refusal of self-approval, expiry, supersession and each reconciliation outcome.

## 11.10 Adding or changing a model role

1. Add the model to the model register: source, licence, version, deployment, intended roles, retirement date.
2. Map the role to the endpoint per zone in configuration. Only models served in the local zone may receive data of the protected class.
3. Run the evaluation sets of every agent that uses the role. A change goes live only when the targets are met again.

## 11.11 Optional: tools for other agent products

Organisations may want agents built with other products to use the same read tools. A Model Context Protocol (MCP) server can act as a facade on the tool gateway, with the same manifests, scopes, budgets and logging. The reference implementation does not include it, and it must never expose decision, action or commit operations.

---

Reviewed and curated with the help of AI.
