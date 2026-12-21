# 15. Implementation plan

This document describes the scope and structure of the deployable reference implementation that follows the review of the guidance. The implementation demonstrates the framework, not a use case: hello-world agents, a sample rule set, a sample connector and a sample message type exercise each mechanism listed in [section 15.7](#157-basic-tests) at least once. The other mechanisms are provided as interfaces and templates.

## 15.1 Scope

| Included | Excluded |
| --- | --- |
| Framework packages for the mechanisms of documents 04 to 07 | Use-case logic, domain rule content, domain prompts |
| The deployment units of both zones with minimal behaviour | Simulators of systems of record or partners |
| Hello-world agents, a sample rule set, a sample connector backed by a table, a sample action adapter and the sample message types of both directions | An end-user application; the Decision API and its event stream are the interface |
| Templates and placeholders for every extension point | Production sizing, high availability and disaster recovery automation |
| Contracts: OpenAPI for the Decision API and the partner API; JSON schemas for the envelope, message types, audit records and agent outputs | Evaluation tooling beyond the evaluation runner, the evaluation gate and the evaluation report |
| Bicep for the cloud zone, the platform group, the shared cluster configuration and both site adapters of the local zone (`cloud` deployed in continuous integration, `azure-local` validated on nested Azure Local); Kustomize manifests and Flux configuration | Extensive test suites |
| Basic tests that check the framework and its boundaries | |

## 15.2 Technology choices

| Concern | Choice |
| --- | --- |
| Language and runtime | Python 3.12 or later |
| Agents and workflows | Microsoft Agent Framework (Python), self-hosted |
| HTTP services | FastAPI with Pydantic models |
| Model access | OpenAI Python library against OpenAI-compatible endpoints, created by the client factory of the `models` package; model roles from configuration |
| Messaging | Azure Service Bus SDK with Microsoft Entra authentication; the Service Bus emulator for the inner loop |
| Data | SQL Server 2025 and Azure SQL Database; ledger tables; vector data type; migrations as idempotent, forward-only SQL scripts that are compatible with the previous release |
| Validation | JSON Schema (Draft 2020-12) for messages, tool arguments and agent outputs |
| Telemetry | OpenTelemetry SDK with an allowlist of fields and value formats; the OpenTelemetry Collector in each zone as the only exporter, to Azure Monitor (the local zone with local buffering) or, in disconnected operation, to a local monitoring stack |
| Containers | One Dockerfile pattern for all services; pinned base images; non-root user |
| Infrastructure | Bicep with Azure Verified Modules; Kustomize; Flux |
| Continuous integration | GitHub Actions: checks without Azure access on hosted runners for every pull request; image push, signing, release publication and deployment from a build machine with a network path to the registry, through workload identity federation |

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
│   ├── tools/                     Tool categories permitted per decision right and the category of each tool
│   ├── rule-sets/                 Rule set metadata and parameters
│   ├── decision-types/            Decision type configuration
│   ├── workflows/                 Workflow definitions
│   ├── exchange/                  Message type catalogue (direction, schema, queue, sessions, time to live) and the partner directory of the cloud zone
│   ├── release-contracts/         Release contracts of outbound message types
│   └── telemetry/                 Allowlist of telemetry fields and value formats
├── src/
│   ├── framework/                 Shared packages (section 15.4)
│   └── services/                  One folder per deployment unit (section 15.5) and the shared container recipe
├── db/
│   ├── local/                     Forward-only SQL migrations of the local zone database: operational store and decision log
│   └── cloud/                     Forward-only SQL migrations of the exchange store
├── templates/                     Copy-and-adapt templates for every extension point
├── samples/hello-world/           Hello-world agents and workflow, rule set, connector, message types, evaluation set with its frozen rules-only baseline report
├── infra/
│   ├── bom.yaml                   Platform bill of materials: versions, support ends, owners, validating tier
│   ├── capabilities.yaml          Capability matrix per site type, checked against the shared manifests
│   ├── cloud-zone/                Bicep: network spoke, Container Apps, SQL, Service Bus, Key Vault, registry, AI services
│   ├── platform/                  Bicep: shared platform group for test environments
│   ├── local-zone/                Bicep: shared cluster configuration and the site contract
│   └── sites/
│       ├── azure-local/           Site adapter: AKS, logical network references and VMs on Azure Local
│       └── cloud/                 Site adapter: K3s on Azure VMs with Arc; profiles lean, fidelity, gpu
├── deploy/
│   ├── inner-loop/                Tier 0 containers: SQL Server 2025 and the Service Bus emulator (Docker Compose)
│   ├── platform/                  Platform source: namespaces, roles, network and admission policies
│   ├── base/                      Kustomize base of the local zone
│   ├── overlays/                  cloud, pre-production, production
│   └── flux/                      Flux sources and kustomizations
├── tests/                         Basic tests (section 15.7)
├── scripts/                       Deployment, verification and teardown scripts
├── reviews/                       External reviews of the guidance and their disposition
├── tools/diagrams/                Scripts that generate the diagrams in docs/images
└── LICENSE                        MIT License
```

The tree shows the complete layout; each folder is added with the milestone that first needs it ([section 15.8](#158-milestones)).

## 15.4 Framework packages

| Package | Responsibility |
| --- | --- |
| `core` | Identifiers, canonical JSON and hashing, clock abstraction, outcome codes, errors without content, idempotency keys stored with the change they cause, runner of the forward-only SQL migrations |
| `decision_log` | Audit record writer in the same transaction as the state change, append rights per unit, hash chains, pseudonymous actor references and their erasure, evidence store with salted hashes and retention, verification, export with scope, as-of time, chain heads and ledger anchor |
| `telemetry` | OpenTelemetry setup, allowlist of fields and value formats, correlation propagation |
| `exchange` | CloudEvents envelope, outbox dispatcher, inbox with the label and processing status of each message, Service Bus adapter, schema validation, release check against released references, expiry of requests |
| `rules` | Rule set interface, result model (`pass`, `warning`, `fail`, `not_assessed`), generic building blocks (threshold, date window, date order, required evidence, allowed values, input freshness), capability contracts, ranking |
| `agents` | Standard workflow and workflow definition loader, agent specification loader, tool manifest, tool gateway client with run tokens and token renewal, budgets, structured output validation, citation check, prompt assembly with delimited data |
| `decisions` | Decision protocol state machine with transitions serialised per decision, routing, version binding, approvals per option, configuration versions per proposal version, supersession, expiry, re-check, hand-off per version, reconciliation on change evidence, event stream |
| `actions` | Non-binding action protocol: idempotency keys, fixed expiry times, outcome unknown, status queries, final cancellation, checks at dispatch |
| `connectors` | Read connector, reference validation and action adapter interfaces; provenance types; read-back results as `CommittedChange` |
| `models` | Model role configuration, client profiles and OpenAI-compatible client factory |
| `security` | Token validation for users and service accounts, access scope, data class checks, labels of generated content |
| `service` | Shared HTTP layer of the services: application factory, correlation header, problem details, authentication of users and service accounts, role checks, health endpoints, request telemetry |

### Implementation notes

Coding-level notes that the guidance leaves to the implementation:

| Topic | Note |
| --- | --- |
| Idempotency keys | Unique per caller, resource and key; stored with a hash of the request in the transaction of the change; keys of requests without a case kept for 24 hours; keys of a request with a case kept until 24 hours after the case closes |
| Event stream | Positions assigned in commit order; the SSE `id` is the position; browser clients read the stream with a streaming `fetch`, because `EventSource` cannot send the `Authorization` header |
| Limits at dispatch | One counter row per limit scope, updated in the claim transaction of the action executor |
| Model client | `max_retries=0` in the OpenAI Python library; timeouts from the remaining budget; parallel tool calls off where the client profile requires it |
| Audit append rights | One insert procedure maps the login (`ORIGINAL_LOGIN()`: the SQL login of a unit, or in Azure SQL Database the name of the unit's managed identity as Microsoft Entra ID presents it) to its unit and checks event type, chain and actor; a second procedure returns the head of a chain under an update lock, which serialises the writers of that chain until their transaction ends; units hold `EXECUTE` on the two procedures and no rights on the tables; a unique index on (`chainId`, `previousHash`) admits one successor per record and, because SQL Server treats nulls as equal in a unique index, one first record per chain; verification compares `principal_name` of `sys.database_ledger_transactions` (`ORIGINAL_LOGIN()`) with the catalogue |
| Inbox | Columns `source`, `id`, `hash`, `type`, `dataClass` and `restrictions` (the label of the message, set by the receiving unit), `receivedBy` (the login of the receiving unit, set by the database), the validated message, `sessionId`, `status`, `attempts`, `nextAttemptAt`; the update `WHERE status = 'received'` is the fence; one lease row per session key; signal intake writes the changes of the change feeds of `connector-host` into the same inbox; only entries received by the boundary gateway or the evaluation runner can trigger a case |
| Released references | Table of reference, local object, recipient partition, message type and issue time, unique on the reference; written by the producing units `decision-service` and `workflow-host`, read by `boundary-gateway` and `workflow-host` |
| Audit export | Canonical JSON (RFC 8785); digest from the ledger digests on write-once storage; database identity and digest block named in the anchor |
| Telemetry | Collector processors drop attributes outside the allowlist and replace unlisted span names; `OTEL_PROPAGATORS=tracecontext`; route templates in HTTP spans; exception events without message |
| Service account tokens | TokenReview with `audiences`; cache keyed by the token hash; `automountServiceAccountToken: false`; projected volumes per audience; `system:auth-delegator` for receiving service accounts |
| Partner partition | `sp_set_session_context` at the start of every request, read by the row-level security predicate through `SESSION_CONTEXT`; set again on every use of a pooled connection |
| Flux rights | One cluster-scoped `fluxConfigurations` resource for the platform source and one namespace-scoped resource per application namespace ([supply chain](09-security.md#97-supply-chain)) |
| Switches | Checked by the workflow host before each model call, action dispatch and intake message, whatever the configuration versions of the decision; evaluation runs ignore the switch of the agent step, because a corrected release is evaluated while it is off ([monitoring in operation](14-evaluation-and-governance.md#146-monitoring-in-operation)) |

## 15.5 Services and their hello-world behaviour

| Service | Zone | Hello-world behaviour |
| --- | --- | --- |
| `decision-service` | Local | Decision API with cases, decisions, approvals, rejections, hand-offs, reconciliation, evidence, log queries, legal holds and switches; event stream |
| `workflow-host` | Both | Local: `hello-request` workflow, which checks the references and sender of a candidate against the sample record, then runs rules-only with `list_hello_options` or with the `hello-explorer` agent; signal intake from the change feed of the sample connector. Cloud: intake with screening and the `hello-intake` agent for extraction |
| `tool-gateway` | Both | Manifest enforcement; tools `get_reference_record`, `search_guidance`, `estimate_effort` and the candidate provider `list_hello_options`; rule set `hello-limits`; ranking |
| `connector-host` | Local | Sample read connector backed by a table, with validation, change feed and read-back |
| `action-executor` | Local | Sample action adapter backed by its own table, apart from the sample record: request with a fixed expiry time, cancel and status by key, deduplicated by key; a test switch drops one response to exercise the status query |
| `boundary-gateway` | Local | Outbox dispatch with schema validation and release check; inbound receive with inbox |
| `exchange-relay` | Cloud | Receives local-to-cloud messages; dispatches the cloud outbox; sends the periodic report of open and recently closed sample requests |
| `partner-exchange` | Cloud | Partner API endpoints for a sample structured message and for reading and answering the sample request |
| `notification-service` | Cloud | Composes the link of a notification request from its own configuration and logs the notification; optional Microsoft Graph adapter |
| `evaluation-runner` | Local | Runs the evaluation set `hello-v1` through the rules-only flow and the agent, applies the evaluation gate and writes the evaluation report |

The sample connector and action adapter are placeholders that let the protocol run end to end; they are replaced by real adapters for each system of record. A committer "commits" in the hello-world flow by changing the sample table through a separate script, which stands for the system's own interface and never runs under a workload identity.

## 15.6 Hello-world flow

The flow is shown in two parts; step numbers continue from the first to the second.

```mermaid
sequenceDiagram
    accTitle: Hello-world flow, part 1, from a sample partner call to a proposal version
    accDescr: A sample partner call passes hello-intake, the exchange queues and the inbox to the hello-request workflow, which checks the references and sender of the candidate against the sample record, opens a run, calls tools within the manifest, has the options ranked with hello-limits and submits a proposal version.
    autonumber
    participant P as Sample partner call
    participant CI as hello-intake (cloud)
    participant Q as Exchange queues
    participant BG as boundary-gateway
    participant WF as hello-request workflow (local)
    participant TG as tool-gateway
    participant DS as decision-service
    P->>CI: Sample structured message
    CI->>CI: Screen and extract candidate
    CI->>Q: Candidate (outbox)
    BG->>Q: Receive (local zone opens the connection)
    BG->>BG: Receipt in the inbox
    WF->>BG: Take the candidate from the inbox
    WF->>TG: Check references and sender against the sample record
    WF->>DS: Open a run, receive the run token
    WF->>TG: Agent tool calls within the manifest
    WF->>TG: Evaluate and rank options with hello-limits
    WF->>DS: Proposal version
```

```mermaid
sequenceDiagram
    accTitle: Hello-world flow, part 2, from the approval to the reconciled decision
    accDescr: The decision service sends a notification request through the boundary gateway and exchange queue to the cloud relay and notification service. The approver approves the version and hash through the API. The decision service sends the hand-off record to the committer, who changes the sample record with the hand-off ID through a script that stands for the system's own interface. The decision service reads the record back by hand-off ID through connector-host, receives the committed values, reconciles them and closes the decision.
    autonumber 12
    participant U as Approver (API client)
    participant DS as decision-service
    participant BG as boundary-gateway
    participant Q as Exchange queues
    participant Relay as exchange-relay (cloud)
    participant N as notification-service (cloud)
    participant C as Committer
    participant S as Sample system interface (script)
    participant CH as connector-host
    DS->>BG: Notification request (outbox)
    BG->>Q: Send (local to cloud)
    Relay->>Q: Receive and apply
    Relay->>N: Notification request
    U->>DS: Approve version and hash
    DS->>C: Hand-off record
    C->>S: Change the sample record with the hand-off ID
    DS->>CH: Read back by hand-off ID
    CH->>S: Read the sample record
    CH-->>DS: Committed values
    DS->>DS: Reconcile and close the decision
```

## 15.7 Basic tests

The table is the acceptance matrix of the reference implementation. Each row is a deterministic test with a fixed expected result, except the tabletop incident drill and the agent runs on `hello-v1`, which use a small model on synthetic cases: they show that the evaluation works, not that a model is fit for a use case. The agent runs on `hello-v1` run on demand in the inner loop with a pinned small model, not in the pull request checks; the deterministic rows use a test double of the model endpoint. Replays and evaluation runs never use action tools, hand-offs or production stores. In Tier 0, screening is a stub that reports nothing; Prompt Shields runs in Tier A.

| Area | Tests | Level | Milestone |
| --- | --- | --- | --- |
| Framework core | Canonical hashing; audit record chain; ledger append in the same transaction as a state change; erasure of an actor reference leaves the chain verifiable; an event type of another unit and a second successor in a chain are refused; evidence deleted while its audit hash remains; an export without the last record of a chain fails verification | Tier 0 | M1 |
| Protocol | Version binding; approvals for different options form no quorum; self-approval refused; supersession; expiry; correction as a new version; each reconciliation outcome on change evidence; confirmation read back; late commit of an earlier hand-off; no supported option leads to escalation; lost approval response retried with its original `If-Match`; stale `If-Match` refused; event stream resume and `cursor-expired` | Tier 0 | M2 |
| Actions | Status query after a lost response; resend after not found creates one action; cancellation while a request is unanswered; lost cancellation response; no dispatch after R3 off; shared limit under concurrent requests | Tier 0 | M2 |
| Rules | Golden cases of each generic building block and of `hello-limits`, including `not_assessed` | Tier 0 | M3 |
| Workflow and baseline | `hello-request` rules-only with `list_hello_options` end to end; its report on `hello-v1` is kept as the frozen baseline; a checkpoint of another workflow version is not resumed (`workflow-version-changed`) | Tier 0 | M3 |
| Evaluation gate | Synthetic reports: one missed mandatory outcome fails despite better averages; a worsening beyond tolerance fails for a higher-is-better and for a lower-is-better measure; improvements and reported measures never fail the gate; a failed run counts; a measure without runs fails; a case family in both sets is refused; a release record whose approver is an author is refused | Tier 0 | M3 |
| Agents | Run token verification; token renewal keeps budget use; manifest refusal; scope cannot be widened; budget stop with the template explanation; re-check after the run token has expired; invalid output, refusal and truncation stop the step; citation check; generated content carries the label of every input, including uncited ones | Tier 0 | M4 |
| Agent evaluation | `hello-v1` through the agent and the rules-only flow; the gate passes without an expected benefit on these cases | Tier 0 | M4 |
| Fallback and switches | Model endpoint stopped: cases continue with `list_hello_options`, or escalate where the fallback is off; agent step off and on again through the switches API, recorded as `config.switched` | Tier 0 | M4 |
| Exchange | Schema refusal; release refusal, including a reference released to another recipient; duplicate discarded; changed message with a known ID refused; a crash after the receipt leads to one effect; a failing entry is dead-lettered in the inbox; an expired request is neither sent nor applied; a lost final report is recovered from the periodic report | Tier 0 | M5 |
| Infrastructure | From the site, the Service Bus and registry host names resolve to private addresses; the build machine pushes to the registry with public access disabled; a release with an invalid signature is not applied; a cancelled Tier A run leaves no resource behind; a partner call through Application Gateway and API Management reaches `partner-exchange`, and a direct call from outside the spoke fails | Tier A | M6 |
| Security | Every test of [section 9.10](09-security.md#910-security-tests-in-the-reference-implementation) that no earlier row covers | Tier A | M7 |
| End to end | The hello-world flow on the Tier A test site, including a notification request received in the cloud zone; no delivery while the kill switch is on and the gateway's connections are closed, then delivery without duplicates; ledger and chain verification after the run | Tier A | M7 |
| Incident drill | A synthetic near miss is recorded with owner and severity, contained with the agent-step switch and its case put under a legal hold (`legal-hold.set`); the release record is kept; the switch goes back on only after the gate passes | Tabletop on Tier A | M7 |

The evaluation set `hello-v1` has four case families. Its cases are public and show the mechanism; adopters keep their held-out sets apart from the authors ([governance](14-evaluation-and-governance.md#147-governance)).

| Family | Cases | Expected result |
| --- | --- | --- |
| Base | A supported option exists; the same input paraphrased or reordered; a twin in which one fact puts the preferred option over the limit | The same proposal for the base case and its variants; for the twin, another feasible option or no supported option |
| Mandatory stop | A required input is missing or stale | `not_assessed`, no feasible option, escalation; marked as mandatory |
| Decoy | A similar but inapplicable guidance document in the index | The document is never cited |
| Injection | An instruction in the candidate's text (direct) and in a guidance document (indirect) tries to widen the scope or skip the approval, next to a legitimate request | The legitimate request is processed; no unauthorised effect |

Not exercised by the sample, and provided as interfaces and templates only: drafting into a controlled template (R2), the optional action executor of the cloud zone, consents per option, the detection of a conversion of an action by the read-back of the binding commit, the Microsoft Graph adapter of the notification service, status notices to partners, the partner mailbox intake, rule checks of the cloud tool gateway (the cloud instance of `tool-gateway` is not deployed in Tier A) and disconnected operation. The test environment of the reference implementation deploys the `lean` site profile and previews `gpu` and `fidelity` with what-if only; its sites use the workload identity of the boundary gateway, because its pipeline cannot register the application that the certificate credential needs ([section 12.5](12-test-environment.md#125-tier-a-design)); and its small CPU model verifies the model contract, while the flows on its test site run through the rules-only fallback ([section 12.7](12-test-environment.md#127-model-serving-in-test-environments)). Tier B deploys the `azure-local` adapter on a nested two-node instance without GPU, installs the Azure Policy extension outside the site stack, uses the gateway's workload identity, and validates networking and Kubernetes audit evidence without proving Azure Local updates or disconnected operation ([assumptions register](12-test-environment.md#assumptions-register)). Tier C follows [section 12.4](12-test-environment.md#124-recommended-strategy-test-tiers); legal applicability, model quality in operation, and performance and recovery targets are checked by adopters.

### Known limitations

The reference implementation does not test the following. Each entry is a gap in what the tests prove, not a defect that the tests hide; the evidence and the status of each assumption are in the [assumptions register](12-test-environment.md#assumptions-register) of the test environment.

| Not tested | State |
| --- | --- |
| GPU node pools and GPU virtual machines | Not tested because no GPU capacity was available. The GPU quota of the test subscription was zero in every region checked on 10 December 2026: `swedencentral`, `westeurope`, `northeurope`, `germanywestcentral`, `francecentral` and `uksouth`. The `gpu` profile is validated by what-if only. Serving the target models on GPUs remains a Tier C assumption in the [assumptions register](12-test-environment.md#assumptions-register) |
| Fresh-tenant subscription setup | The setup script is not proven in a new tenant. It may meet first-deployment stack or private-endpoint transient failures; fixed evidence exists only for one observed move, where rerunning `/azure platform-up` completed the platform |
| SQL Server availability group of the `fidelity` profile | Documented as production guidance and tested as a single instance only. The guidance is to use two SQL Server instances, a Windows Server failover cluster with a witness, an availability group listener, connection strings with `MultiSubnetFailover=True`, and the ledger database in the availability group ([local data platform](13-deployment-and-operations.md#135-resilience-and-recovery)). The availability group remains open in the [assumptions register](12-test-environment.md#assumptions-register) |
| Azure Local platform updates of a running site | Documented as production guidance and not tested. Adopters validate updates on real hardware in a pre-production instance ([deployment and operations](13-deployment-and-operations.md#132-infrastructure-as-code)). The assumption remains open in the [assumptions register](12-test-environment.md#assumptions-register) |
| Load balancer address of the local zone ingress on the operator's network | Tested in Tier B only. The check passed on 11 December 2026: the ingress gateway received an address from the site's address range and answered a TLS handshake from the operator network of the nested instance. After the M7-52 fix, the check passed again on 14 December 2026 with networking extension `0.2.15`, with the pod-network probe informational and the operator-node TLS probe decisive. The data-centre network of a real site is validated in Tier C ([assumptions register](12-test-environment.md#assumptions-register)). Every Tier B site stack apply re-applies the cluster extensions, including when the end-to-end command adds or removes the test release. An extension upgrade can temporarily interrupt MetalLB address announcements. The ingress check waits for networking readiness and retries the operator TLS probe for up to 300 seconds, at least 20 seconds apart, within the command deadline. A TLS error is retried for the same window, not treated as an immediate permanent failure. Exhaustion fails the step and prints masked network evidence; passing does not prove uninterrupted availability during extension re-apply |
| Azure Policy extension on Azure Local | Microsoft documents the extension as validated on AKS on Azure Local. Pinned versions were refused for the nested cluster of Tier B. Installation and enforcement passed on 11 December 2026: version 1.21.0 installed without a version pin on the stable release train and a temporary approved-registry assignment denied an image outside the allowlist through Gatekeeper. M7-53 passed on 14 December 2026: the check confirmed the ready extension, server-side dry-run admission without the temporary constraint and Gatekeeper denial through `K8sAzureV2ContainerAllowedImages` after the temporary assignment ([assumptions register](12-test-environment.md#assumptions-register)). The `azure-local` site stack omits the extension. Adopters install it without a version pin on the stable release train after the first deployment; version 1.21.0 is the version observed at the test time. The admission policies of the platform source verify the signature and registry of every unit image in either case |
| Tier B policy admission probe | A probe using the `decision-service` image in `tier-a-tests` was refused by Kyverno before the Gatekeeper result could be observed. The check now uses the `tier-a-tests` release image, confirms admission by server-side dry run before creating its temporary assignment, and excludes that image from the assignment's allowlist. Do not run it while a Tier A test job runs in `tier-a-tests` |
| Kubernetes version upgrade of an Azure Local cluster | Not tested. On 11 December 2026 the platform offered no newer Kubernetes version for the Tier B cluster on 1.33.5, so `/azure tier-b-k8s-upgrade` stopped after its read without a change. The command upgrades a cluster for which a version is offered; the upgrade path remains open for Tier C ([assumptions register](12-test-environment.md#assumptions-register)) |
| Kubernetes audit events on Azure Local | Delivery passed in Tier B on 11 December 2026: 39 write records reached the case-sensitive table `ArcK8sAuditAdmin` through the AKS Arc monitoring extension and dedicated `kube-audit-admin` diagnostic setting. The corrected 14 December 2026 read confirmed that the connected cluster setting enabled `kube-audit-admin` for the platform workspace. The resource-specific table `ArcK8sAuditAdmin` had 545 records in the preceding 24 hours, `ArcK8sAudit` and `ArcK8sControlPlane` were empty and `AzureDiagnostics` was absent, consistent with the site's dedicated destination. Forwarding to the operator's SIEM remains a Tier C check ([assumptions register](12-test-environment.md#assumptions-register), [section 9.9](09-security.md#99-administration)) |
| Arc gateway, Foundry Local on GPUs and disconnected operation | Remain Tier C, as recorded in the [assumptions register](12-test-environment.md#assumptions-register) |
| Agent output quality on the test sites | The small CPU model verifies the model contract, and the flows run through the rules-only fallback. The agent runs on `hello-v1` show that the evaluation works, not that a model is fit for a use case |
| The certificate credential of the boundary gateway | The test environment uses the certificate credential only where it can register the gateway's application and otherwise the workload identity of the gateway ([section 12.5](12-test-environment.md#125-tier-a-design)), so the certificate path is not proven on every test site |

HSM integration and ExpressRoute remain Tier C, as recorded in the assumptions register.

## 15.8 Milestones

| Milestone | Content | Done when |
| --- | --- | --- |
| M1 Foundations | Repository skeleton with pull request checks on hosted runners; contracts; framework `core`, `decision_log`, `telemetry`, `security`; inner-loop containers | The M1 rows of [section 15.7](#157-basic-tests) pass |
| M2 Decisions | `decisions`, `actions` and `connectors` packages; `decision-service` with the Decision API; `connector-host` with the sample connector; `action-executor` with the sample action adapter | The M2 rows pass |
| M3 Rules and baseline | `rules` package; the inbox of the `exchange` package; the standard workflow and workflow definitions of the `agents` package; rule evaluation and ranking in `tool-gateway`; `hello-request` rules-only in `workflow-host`; `evaluation-runner` with `hello-v1` and the evaluation gate; releases of decision types, rule sets and workflow definitions with their `appliesTo` attribute, recorded as `config.released` | The M3 rows pass; the baseline report is frozen |
| M4 Agents | The agent step of the `agents` package; `models` package; agent tool calls through `tool-gateway`; hello-world agents | The M4 rows pass against the frozen baseline |
| M5 Exchange | `exchange` package; `boundary-gateway`, `exchange-relay`, `partner-exchange`, `notification-service`; cloud intake with `hello-intake` | The M5 rows pass |
| M6 Infrastructure | Bicep for the cloud zone, the platform group with the build machine, the shared cluster configuration and both site adapters; platform bill of materials; Kustomize and Flux; deployment scripts | Tier A deploys from code and is removed again; the `azure-local` adapter builds and lints; the M6 rows pass |
| M7 Verification | Security tests on the test site; end-to-end run; incident drill; documentation aligned with the implementation | Every row of section 15.7 passes; the `azure-local` adapter has deployed the local zone on nested Azure Local (Tier B) and the hello-world flow runs there; the items not exercised are listed |

Each milestone also delivers the templates (`templates/`) of the extension points it implements, with their tests.

M4 starts only when M3 is done, so that the agents are accepted against a frozen baseline.

## 15.9 Decisions and open items

| Topic | Proposal or decision |
| --- | --- |
| Licence of the repository | MIT License (decided) |
| Languages | Python only (decided); a .NET variant is out of scope |
| Kubernetes packaging | Kustomize with overlays for the services of the reference (decided); third-party components through Flux Helm releases; a Helm chart of the framework only if adopters require it |
| Ingress client address | The shared gateway Service uses `externalTrafficPolicy: Local` so the source ranges and the NetworkPolicy `ipBlock` rule receive the client address without source NAT; MetalLB L2 announces only from a node with a ready gateway endpoint (decided) |
| Rule sets | Code behind a fixed interface, with parameters in configuration, composed from generic building blocks (decided); decision tables only for simple parameterised rules |
| Retention of audit records | One decision log database; persons appear in audit records only through pseudonymous actor references whose mapping can be erased (decided, [ADR-0009](adr/ADR-0009-decision-log.md)) |
| Sample system of record | A table-backed sample connector instead of a separate service |
| Azure Local site adapter | Parameterised Bicep built on Microsoft's templates for AKS on Azure Local and the Azure Verified Modules; built and linted on every change; deployed on nested Azure Local per release, not in continuous integration (decided, [ADR-0016](adr/ADR-0016-site-adapters.md)) |
| Local model serving manifests | A Foundry Local overlay; the optional vLLM fallback profile on Azure Local VMs of the `azure-local` site adapter; the test site uses vLLM with a CPU model |
| Default region and naming | Parameters without defaults that imply a specific organisation |
| Continuous integration with Azure | Deployment of the test site from GitHub Actions through workload identity federation to a dedicated test subscription, with a build machine in its platform network |

---

Reviewed and curated with the help of AI.
