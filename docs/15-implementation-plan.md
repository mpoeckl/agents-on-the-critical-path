# 15. Implementation plan

This document describes the scope and structure of the deployable reference implementation that follows the review of the guidance. The implementation demonstrates the framework, not a use case: hello-world agents, a sample rule set, a sample connector and a sample message type exercise every mechanism once.

## 15.1 Scope

| Included | Excluded |
| --- | --- |
| Framework packages for the mechanisms of documents 04 to 07 | Use-case logic, domain rule content, domain prompts |
| The deployment units of both zones with minimal behaviour | Simulators of systems of record or partners |
| Hello-world agents, a sample rule set, a sample connector backed by a table, a sample action adapter and one sample message type per direction | An end-user application; the Decision API and its event stream are the interface |
| Templates and placeholders for every extension point | Production sizing, high availability and disaster recovery automation |
| Contracts: OpenAPI for the Decision API and the partner API; JSON schemas for the envelope, message types, audit records and agent outputs | Evaluation tooling beyond basic checks |
| Bicep for the cloud zone, the platform group and the Tier A test site; Kustomize manifests and Flux configuration for the local zone; templates for AKS enabled by Azure Arc on Azure Local | Extensive test suites |
| Basic tests that check the framework and its boundaries | |

## 15.2 Technology choices

| Concern | Choice |
| --- | --- |
| Language and runtime | Python 3.12 or later |
| Agents and workflows | Microsoft Agent Framework (Python), self-hosted |
| HTTP services | FastAPI with Pydantic models |
| Model access | OpenAI-compatible client through Agent Framework; model roles from configuration |
| Messaging | Azure Service Bus SDK with Microsoft Entra authentication; the Service Bus emulator for the inner loop |
| Data | SQL Server 2025 and Azure SQL Database; ledger tables; vector data type; migrations as idempotent SQL scripts |
| Validation | JSON Schema (Draft 2020-12) for messages, tool arguments and agent outputs |
| Telemetry | OpenTelemetry SDK with an attribute allowlist; Azure Monitor exporter in the cloud zone; OpenTelemetry Collector in the local zone |
| Containers | One Dockerfile pattern for all services; pinned base images; non-root user |
| Infrastructure | Bicep with Azure Verified Modules; Kustomize; Flux |
| Continuous integration | GitHub Actions: checks without Azure access on every pull request; deployment to a test subscription through workload identity federation |

## 15.3 Repository layout

```text
agents-on-the-critical-path/
├── docs/                          Guidance, diagrams, architecture decision records
├── contracts/
│   ├── api/                       OpenAPI: Decision API, partner API
│   ├── exchange/                  CloudEvents envelope profile and message type schemas
│   ├── decision/                  Proposal version, decision, hand-off, reconciliation, action
│   ├── decision-log/              Audit record and evidence reference
│   └── agents/                    Output schemas of the hello-world agents
├── config/
│   ├── models/                    Model roles per zone and environment
│   ├── agents/                    Agent specifications and prompt templates
│   ├── tools/                     Tool manifests per decision right
│   ├── rule-sets/                 Rule set metadata and parameters
│   ├── decision-types/            Decision type configuration
│   ├── release-contracts/         Release contracts of outbound message types
│   └── telemetry/                 Attribute allowlist
├── src/
│   ├── framework/                 Shared packages (section 15.4)
│   └── services/                  One folder per deployment unit (section 15.5)
├── templates/                     Copy-and-adapt templates for every extension point
├── samples/hello-world/           Hello-world agents, sample rule set, sample connector, sample message types
├── infra/
│   ├── cloud-zone/                Bicep: network spoke, Container Apps, SQL, Service Bus, Key Vault, registry, AI services
│   ├── platform/                  Bicep: shared platform group for test environments
│   ├── local-zone/                Bicep templates for AKS enabled by Azure Arc and its extensions on Azure Local
│   └── test-site/                 Bicep and scripts for the Tier A test site
├── deploy/
│   ├── base/                      Kustomize base of the local zone
│   ├── overlays/                  test-site, pre-production, production
│   └── flux/                      Flux sources and kustomizations
├── tests/                         Basic tests (section 15.7)
├── scripts/                       Deployment, verification and teardown scripts
├── tools/diagrams/                Scripts that generate the diagrams in docs/images
└── LICENSE                        MIT License
```

## 15.4 Framework packages

| Package | Responsibility |
| --- | --- |
| `core` | Identifiers, canonical JSON and hashing, clock abstraction, outcome codes, errors without content |
| `decision_log` | Audit record writer in the same transaction as the state change, hash chains, pseudonymous actor references and their erasure, evidence store with salted hashes and retention, verification, export |
| `telemetry` | OpenTelemetry setup, attribute allowlist, correlation propagation |
| `exchange` | CloudEvents envelope, outbox dispatcher, inbox, Service Bus adapter, schema validation, release check |
| `rules` | Rule set interface, result model (`pass`, `warning`, `fail`, `not_assessed`), generic building blocks (threshold, date window, date order, required evidence, allowed values, input freshness), capability contracts, ranking |
| `agents` | Agent specification loader, tool manifest, tool gateway client with run tokens, budgets, structured output validation, citation check, prompt assembly with delimited data |
| `decisions` | Decision protocol state machine, routing, version binding, supersession, expiry, re-check, hand-off, reconciliation |
| `actions` | Non-binding action protocol: idempotency keys, outcome unknown, status queries, cancellation |
| `connectors` | Read connector and action adapter interfaces; provenance types |
| `models` | Model role configuration and OpenAI-compatible client factory |
| `security` | Token validation for users and service accounts, access scope, data class checks |

## 15.5 Services and their hello-world behaviour

| Service | Zone | Hello-world behaviour |
| --- | --- | --- |
| `decision-service` | Local | Decision API with cases, decisions, approvals, rejections, hand-offs, reconciliation, evidence and log queries; event stream |
| `workflow-host` | Both | Local: `hello-explorer` workflow. Cloud: `hello-intake` workflow with screening and extraction |
| `tool-gateway` | Both | Manifest enforcement; tools `get_reference_record`, `search_guidance`, `estimate_effort`; rule set `hello-limits`; ranking |
| `connector-host` | Local | Sample read connector backed by a table, with change feed and read-back |
| `action-executor` | Local | Sample action adapter backed by a table: request, cancel and status by key; a test switch drops one response to exercise the status query |
| `boundary-gateway` | Local | Outbox dispatch with schema validation and release check; inbound receive with inbox |
| `exchange-relay` | Cloud | Receives local-to-cloud messages; dispatches the cloud outbox |
| `partner-exchange` | Cloud | Partner API endpoint for a sample structured message |
| `notification-service` | Cloud | Logs a notification request with a link; optional Microsoft Graph adapter |
| `evaluation-runner` | Local | Runs the hello-world cases through the agent and the rules-only flow and reports the basic measures |

The sample connector and action adapter are placeholders that let the protocol run end to end; they are replaced by real adapters for each system of record. A committer "commits" in the hello-world flow by changing the sample table through a separate script, which stands for the system's own interface and never runs under a workload identity.

## 15.6 Hello-world flow

```mermaid
sequenceDiagram
    autonumber
    participant P as Sample partner call
    participant CI as hello-intake (cloud)
    participant Q as Exchange queues
    participant BG as boundary-gateway
    participant WF as hello-explorer (local)
    participant TG as tool-gateway
    participant DS as decision-service
    participant U as Approver (API client)
    participant C as Committer
    participant S as Sample system interface (script)
    participant CH as connector-host
    P->>CI: Sample structured message
    CI->>CI: Screen and extract candidate
    CI->>Q: Candidate (outbox)
    BG->>Q: Receive (local zone opens the connection)
    BG->>BG: Receipt in the inbox
    WF->>BG: Take the candidate from the inbox
    WF->>DS: Open a run, receive the run token
    WF->>TG: Validate against the sample record
    WF->>TG: Agent tool calls within the manifest
    WF->>TG: Evaluate and rank options with hello-limits
    WF->>DS: Proposal version
    U->>DS: Approve version and hash
    DS->>C: Hand-off record
    C->>S: Change the sample record with the decision ID
    DS->>CH: Read back by decision ID
    CH->>S: Read the sample record
    CH-->>DS: Committed values
    DS->>DS: Reconcile and close the decision
```

## 15.7 Basic tests

| Area | Tests |
| --- | --- |
| Framework core | Canonical hashing; audit record chain; ledger append in the same transaction as a state change; erasure of an actor reference leaves the chain verifiable |
| Agents | Run token verification; manifest refusal; scope cannot be widened; budget stop; invalid output stops the run; citation check |
| Rules | Golden cases of each generic building block and of `hello-limits`, including `not_assessed` |
| Protocol | Version binding; self-approval refused; supersession; expiry; each reconciliation outcome |
| Actions | Status query after a lost response; cancellation after rejection |
| Exchange | Schema refusal; release refusal; duplicate discarded; outbox survives a link failure |
| Security | Permission matrix rows; commit boundary; cloud-to-site connection fails; public Service Bus access refused; telemetry allowlist |
| End to end | The hello-world flow on the Tier A test site |

## 15.8 Milestones

| Milestone | Content |
| --- | --- |
| M1 Foundations | Repository skeleton, contracts, framework `core`, `decision_log`, `telemetry`; inner-loop containers |
| M2 Decisions | `decisions` and `actions` packages; `decision-service` with the Decision API; protocol tests |
| M3 Agents and rules | `agents` and `rules` packages; `workflow-host` and `tool-gateway`; hello-world agents; sample connector |
| M4 Exchange | `exchange` package; `boundary-gateway`, `exchange-relay`, cloud intake; exchange tests |
| M5 Infrastructure | Bicep for the cloud zone, the platform group and the test site; Kustomize and Flux; deployment scripts |
| M6 Verification | Security tests on the test site; end-to-end run; documentation aligned with the implementation |

## 15.9 Open decisions

| Topic | Proposal or decision |
| --- | --- |
| Licence of the repository | MIT License (decided) |
| Languages | Python only (decided); a .NET variant is out of scope |
| Kubernetes packaging | Kustomize with overlays for the services of the reference (decided); third-party components through Flux Helm releases; a Helm chart of the framework only if adopters require it |
| Rule sets | Code behind a fixed interface, with parameters in configuration, composed from generic building blocks (decided); decision tables only for simple parameterised rules |
| Retention of audit records | One decision log database; persons appear in audit records only through pseudonymous actor references whose mapping can be erased (decided, [ADR-0009](adr/ADR-0009-decision-log.md)) |
| Sample system of record | A table-backed sample connector instead of a separate service |
| Azure Local templates | Provided as parameterised Bicep for an existing Azure Local instance; not deployed in continuous integration |
| Local model serving manifests | Foundry Local and vLLM as optional overlays; the test site uses a CPU model |
| Default region and naming | Parameters without defaults that imply a specific organisation |
| Continuous integration with Azure | Deployment of the test site from GitHub Actions through workload identity federation to a dedicated test subscription |

---

Reviewed and curated with the help of AI.
