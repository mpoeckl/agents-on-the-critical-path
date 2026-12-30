# 13. Deployment and operations

This document describes how the solution is delivered to both zones, which gates a release passes, how configuration is managed, how the solution behaves when dependencies fail, and which operational procedures it needs.

## 13.1 Delivery model

```mermaid
flowchart TD
    accTitle: Delivery model for both zones
    accDescr: A pull request passes the checks, and images are built once, scanned, signed and stored in Container Registry. The cloud zone receives Bicep deployments and Container Apps revisions, and the local zone pulls a signed release artefact with Flux. After smoke tests, a change that can alter agent behaviour passes the evaluation gate before promotion.
    A["Pull request"] --> B["Checks: lint, types, unit, contract,<br/>golden rules, security, telemetry allowlist"]
    B --> C["Build images once"]
    C --> D["Scan, SBOM, sign"]
    D --> E["Container Registry"]
    E --> F["Cloud zone: Bicep and<br/>Container Apps revisions"]
    E --> G["Signed release artefact: manifests,<br/>digests, configuration, migration version"]
    G --> H["Local zone: Flux pulls"]
    H --> I["Admission verifies signatures"]
    F --> J["Smoke tests and health"]
    I --> J
    J --> K{"Change that can alter<br/>agent behaviour?"}
    K -- "Yes" --> L["Evaluation gate"]
    K -- "No" --> M["Promote to the next environment"]
    L --> M
```

- **Build once.** Each service image is built once per commit, scanned, accompanied by a software bill of materials, signed and pushed to Azure Container Registry. Environments differ only by configuration.
- **Cloud zone.** Deployment automation deploys infrastructure with Bicep and new Container Apps revisions, authenticating to Azure with workload identity federation (no stored secrets).
- **Build machine.** Image push and signing, release publication and smoke tests run on a build machine with a network path to the registry's private endpoint (default): a virtual machine in the platform network managed through Azure Resource Manager (for example Run Command), without inbound connections; one build at a time. The registry is never opened to public access, not even for the first deployment.
- **Local zone.** Deployment automation does not reach into the local zone. It publishes the release (rendered manifests with image digests, configuration and the migration version) as a signed OCI artifact to Azure Container Registry, or as a signed commit to a Git release repository in the operator network; the registry mirror of each data centre pulls it with the images. Flux verifies the release signature before applying it, and admission control verifies the image signatures ([ADR-0014](adr/ADR-0014-gitops-signed-images.md)). The platform source follows the same path from its own release process ([supply chain](09-security.md#97-supply-chain)).
- **Independent releases.** The zones take releases at different times, also while the local zone is disconnected; message type versions keep them compatible ([schema evolution](07-zone-exchange.md#711-schema-evolution)). Database migrations are forward only and compatible with the previous release, so that a rollback runs the previous images against the migrated database; ledger tables are only extended.
- **Workers.** Container Apps run in single revision mode, since a revision without traffic still consumes queues. Runs resume only under the workflow version that wrote their checkpoint ([workflow definition](11-extending-the-framework.md#workflow-definition)).
- **Promotion** from development to test, pre-production and production uses the same digests.

## 13.2 Infrastructure as code

| Scope | Tooling |
| --- | --- |
| Cloud zone and the Azure side of the local zone | Bicep with Azure Verified Modules where available; deployment stacks with deny settings to protect deployed resources (the deploying identity needs the Azure Deployment Stack Owner role); operations that test runs perform on persistent resources, such as peerings and role assignments, are excluded actions of the deny settings; parameter files per environment without secrets; Bicep build and lint in every pull request; what-if output before every infrastructure change is applied |
| Infrastructure of a local-zone site | A site adapter per site type: `azure-local` (AKS clusters, logical networks and VMs through the Azure Local resource providers) and `cloud` (the Tier A environment, [test environment](12-test-environment.md)) |
| Cluster configuration of the local zone | One Bicep module for the Arc cluster extensions, the Flux configurations and policy assignments, the same for every site |
| Kubernetes workloads in the local zone | Kustomize base with overlays per environment (`cloud`, `pre-production`, `production`), rendered into the signed release artefact |

### Site adapters for the local zone

Workloads and cluster configuration are deployed by the same code on every site; only the infrastructure differs ([ADR-0016](adr/ADR-0016-site-adapters.md)). Each site adapter produces the site contract below; its values reach the manifests through Flux post-build substitution, so that the overlays contain no site details.

| Contract item | `azure-local` | `cloud` |
| --- | --- | --- |
| Arc-connected cluster | AKS on Azure Local on a custom location and logical network | K3s on Azure VMs, connected to Azure Arc |
| Node pool labels `system`, `app`, `gpu` | AKS node pools; GPU pool on GPU machines | Virtual machine groups; a GPU node in the `gpu` profile |
| Storage, ingress and load-balancer classes | Storage class of AKS on Azure Local; MetalLB; the selected Gateway API implementation | K3s local storage; the K3s service load balancer; the same Gateway API implementation |
| SQL Server endpoint and authentication mode | SQL Server 2025 on a Windows Server 2025 VM on Azure Local, enabled by Azure Arc | SQL Server 2025 container (`lean`) or Azure VM (`fidelity`) |
| Model endpoints per model role | Foundry Local; the vLLM fallback where adopted | vLLM on CPU; vLLM on a GPU node in the `gpu` profile |
| Registry for the release and images (`registry`) | Registry mirror of the data centre | Container Registry in the platform group, through its private endpoint |
| Egress, proxy and DNS | Operator proxy, firewall and DNS | NAT gateway, or Azure Firewall with explicit proxy (`fidelity`); DNS Private Resolver |
| Zone exchange namespace (`exchangeNamespace`) | Service Bus namespace of the environment, reached through its private endpoint over the operator network | Service Bus namespace in the platform group, through its private endpoint |
| Identity mode | Certificate credential; workload identity only on clusters created after its general availability | The same as Azure Local where the test environment can register the gateway's application; otherwise workload identity for the gateway through a switch of the adapter ([test environment](12-test-environment.md#125-tier-a-design)) |

The shared layers use only capabilities that are generally available on AKS on Azure Local. The capability matrix records the status per site; release validation refuses shared manifests that use a capability outside it.

| Capability | AKS on Azure Local | K3s connected to Arc | Shared layers |
| --- | --- | --- | --- |
| Flux, Azure Policy and Azure Monitor extensions | Generally available | Generally available | Used |
| Workload identity and Secret Store extension | Preview; enabled only at creation, not reversible | Generally available | Not used and not enabled at creation (default); later adoption needs new clusters |
| Arc gateway for cluster traffic | Preview | Generally available | Not used; operator proxy |
| Foundry Local | Inference generally available; agent features and portal integration in preview | Not a target | Model-serving overlay only; preview features not used |
| GPU node pools | Generally available for Linux; some GPU models in preview | GPU node in the `gpu` profile | Model-serving overlay only; a GPU model in preview needs the vLLM fallback |

At the first deployment of a site, both adapters create the workload release configurations suspended, wait until the platform configuration is compliant and only then resume them, so that no workload runs before the admission policies and network policies of its namespace exist ([supply chain](09-security.md#97-supply-chain)). Every storage claim of a release has a [consumer at deployment](../deploy/README.md#storage-claim-binding).

Both adapters are validated as decided in [ADR-0016](adr/ADR-0016-site-adapters.md), at the cadences of [section 12.4](12-test-environment.md#124-recommended-strategy-test-tiers).

**Platform bill of materials.** A versioned file, `infra/bom.yaml`, lists every platform component and version that a release is validated with, each with its support end, owner and validating tier ([infrastructure](../infra/README.md)). Upgrades follow a fixed order (Azure Local, AKS, extensions and third-party components, workloads), each step after Tier B; preview capabilities appear only in the capability matrix.

For Azure Local platform updates, validate the sequence on real hardware in a pre-production instance before production. Check cluster, node and workload health before the update; update Azure Local first, then AKS, extensions and third-party components, and workloads. Drain nodes one at a time and confirm that remaining nodes have capacity for rescheduled workloads. Workloads with sufficient replicas and capacity continue on the available nodes; workloads without that capacity can be interrupted while their node is drained. After each layer, check node readiness, extension health, Flux compliance, workload readiness and service health before continuing.

What the cloud cannot prove is tracked in the [assumptions register](12-test-environment.md#assumptions-register).

## 13.3 Release gates

| Change | Gates |
| --- | --- |
| Any code change | Lint, type checks, unit and contract tests, golden tests of rule sets, security tests, telemetry allowlist test, dependency audit, secret scanning |
| Infrastructure | Bicep build and lint; what-if review before the change is applied; policy compliance check |
| Rule set | Golden tests; the evaluation gate of the flows that use it; approval of the owning business function |
| Change that can alter agent behaviour, for example a model, prompt, tool or fallback profile ([section 14.5](14-evaluation-and-governance.md#145-release-gate)) | The evaluation gate on the agent's evaluation set against the targets and the rules-only flow; approval of the design authority; exceptions as in [section 14.7](14-evaluation-and-governance.md#147-governance) |
| Release contract or message schema | Release refusal tests; approval of the data owner |
| Decision type | Protocol tests (routing, segregation of duties, expiry, reconciliation); approval of the use-case owner |
| Production deployment | Change record that names steps that cannot be reversed; deployment in a maintenance window agreed with the business owners of the solution; rollback plan |

Changes that affect safety-relevant functions also pass the operator's own modification process.

## 13.4 Configuration management

- Configuration artefacts (agent specifications, prompts, tool manifests, rule sets and parameters, decision types, workflow definitions, model roles, message schemas, release contracts) are versioned in source control and included in each release. Evaluation sets are versioned apart from them; held-out sets are kept apart from the authors ([governance](14-evaluation-and-governance.md#147-governance)).
- Each zone holds a runtime copy of the released configuration. Services read only released versions.
- Every audit record names the versions that applied, so that a decision can be traced to the exact configuration.
- A release of a decision type, rule set or workflow definition (with its ranking objective) applies to `new-proposals` (default) or also to `open-decisions`, whose current versions it then supersedes ([protocol](05-decision-and-action-protocol.md#52-decision-lifecycle)); the approving owner decides. The decision service records each release once, with a hash of its content, when it starts; a release with `open-decisions` takes effect when it is recorded. During a rolling deployment, a version that a workflow host replica still running the earlier configuration submits after such a release is superseded at once and recalculated. A rule set version stays in the configuration while an open decision records it, and the decision service does not become ready otherwise.
- Switches per decision type are part of the configuration. For an emergency stop, the use-case owner or security operations change them through the Decision API (`PUT /decision-types/{id}/switches`). A change applies to every decision from its commit on, is recorded as `config.switched` and is reflected in the configuration repository afterwards:

| Switch | Effect |
| --- | --- |
| Agent step off | The workflow uses the rules-only flow where the decision type enables it; otherwise runs submit a proposal version without options, which is escalated as having no supported option |
| R3 off | No action request is sent after the change; open actions are cancelled. A request sent before the change can still be accepted and is then cancelled or expires |
| Intake paused | Candidate events wait in the inbox of the local zone and are processed after intake resumes; the cloud zone does not know the switch and keeps screening partner messages and sending their candidate events |
| Decision type suspended | No new proposals; open decisions can still be decided or expire |

## 13.5 Resilience and recovery

| Component | High availability | Recovery | Data loss |
| --- | --- | --- | --- |
| Services in the local zone | Several replicas; node failures tolerated | Warm standby cluster in a second data centre, kept in sync by GitOps, with every deployment unit at zero replicas until promotion | None (stateless) |
| SQL Server in the local zone | Availability group with a synchronous-commit replica in a second data centre and a quorum witness in a third location | Point-in-time restore from native backups held in both data centres | None after a failover to a synchronised replica; a forced failover can lose transactions. Bounded by the log backup interval after a restore |
| Model serving | One replica per GPU, several replicas per model | Fallback profile where adopted; the rules-only flow where enabled; deterministic functions continue without models | None |
| Container Apps | Zone redundant, two or more replicas | Redeployment from code | None (stateless) |
| Azure SQL Database | Zone redundant | Point-in-time restore; geo-restore only with geo-redundant backup storage in a region that the data boundary permits | Per service objective |
| Service Bus Premium | Zone redundant | Messages re-sent from the outbox of their source | In-flight messages, recovered from the outbox |
| Cloud region | n/a | Manual continuity (default), below | Messages in the region's queues and cloud outbox are unavailable until the region recovers |

For the local data platform, use two SQL Server instances in a Windows Server failover cluster with a witness in a third location. Configure an availability group listener and use connection strings with `MultiSubnetFailover=True`. Include the ledger database in the availability group so that its audit records fail over with the operational store. Validate failover and recovery on the production topology before relying on it.

**Site failover.** Only one production cluster runs the deployment units at a time. Promotion of the standby site is a manual decision under the operator's incident process (default): platform operations fence the active site, fail over the availability group (forced only with explicit acceptance of possible data loss), scale up the standby units and move the ingress DNS name; failback repeats these steps after resynchronisation. The standby site keeps its own HSM key access, SQL Server logins and jobs, certificates, registry mirror, configuration and secrets. Each adopting organisation sets its recovery objectives and measures them in Tier C.

**Loss of the cloud region.** Continuity is manual (default): partners use the existing channels while the region is down; a secondary region is an adopter extension. Past the maximum tolerable outage that the adopting organisation sets, the cloud zone is redeployed from code in a region that the data boundary permits, including API Management, whose v2 tiers have no backup and restore; the exchange store comes from geo-restore where geo-redundant backups exist. A configuration release gives the local zone the new endpoints. Messages held in the failed region are then lost: the local outbox replays its sent entries within the replay window, and partners resend.

A restore test belongs to the acceptance of every deployment: the database is restored into an isolated environment, the decision log is verified against its ledger digests, and only then is the restore declared successful. Before a restored database is used, the restore rule of [evidence content](06-decision-log-and-observability.md#65-evidence-content) applies.

## 13.6 Degraded modes

The behaviour under failures follows from explicit dependencies:

| Dependency lost | Running work | New decisions | Manual continuation |
| --- | --- | --- | --- |
| Azure management plane (connected operation) | Continues within the limits of [section 8.6](08-azure-architecture.md#86-connected-and-disconnected-operation); past them, clusters can need repair or redeployment | Not affected within the limits | No scaling, new VMs or cluster changes through Azure; reconnection before the limits |
| Microsoft Entra ID | Signed-in users continue until their tokens expire; local workloads continue; the zone exchange pauses when the gateway's token expires | Not possible once a user's session has expired | Existing procedures; decisions recorded afterwards |
| Link to the cloud zone | The local zone continues; outbound messages wait in the outbox; partner-facing functions pause | Possible for local decisions | Existing partner channels |
| Local model serving | No new agent steps; the rules-only flow can take over where enabled; decision queue and log continue | Possible for existing proposals | People work with rules-only proposals or existing procedures |
| Screening in the cloud zone | Partner messages wait in intake (default); no model reads an unscreened message | Possible for local decisions | Existing partner channels |
| A calculation engine | Affected options are not assessed | Wait for the engine | Existing procedures |
| The cloud zone or its region | No partner intake through the solution; queued messages resume when the region recovers, or are lost after a redeployment in another region ([section 13.5](#135-resilience-and-recovery)) | Possible for local decisions | Existing partner channels |
| The solution as a whole | No assistance | n/a | Existing procedures and the systems of record, which always hold the authoritative state |

## 13.7 Operational procedures

For the reference implementation, use `./deploy.sh up [--tier-b]` to deploy the test environment, `./deploy.sh verify <run> [--tier-b]` to run its verification checks and `./deploy.sh down --all` to remove the runs and deployed stacks. The [getting started guide](16-getting-started.md) gives the full operator sequence and individual commands. These reference commands supplement, and do not replace, the production procedures below.

| Procedure | Trigger | Owner |
| --- | --- | --- |
| Dead-letter handling | Message in a dead-letter queue, or an inbox entry dead-lettered after failed processing | Platform operations (technical; each closed within the dead-letter close period); use-case owner (business reconciliation) |
| Outbox backlog | Outbox age above threshold | Platform operations |
| Connectivity to Azure | No synchronisation of an instance or connection of a cluster for longer than a threshold well below the limits (for example 7 days) | Platform operations: reconnect before the limits, then check that certificates were renewed |
| Ledger verification failure | Verification job fails | Security operations; incident |
| Model endpoint failure | Health check or error rate | Platform operations; switch to a qualified fallback profile where adopted, or to the rules-only flow where enabled |
| Model retirement | Retirement date announced | Design authority; evaluation and replacement before the date |
| AI-quality incident | Breached monitoring threshold, near miss or wrong proposal reported | Use-case owner with the design authority ([AI-quality incidents](14-evaluation-and-governance.md#ai-quality-incidents)) |
| Certificate rotation of the gateway identity | Expiry approaching | Platform operations |
| Key rotation | Key policy | Security operations |
| GitOps drift | Flux reports drift or failed reconciliation | Platform operations |
| Unit not ready | Readiness probe fails | Platform operations: the unit's console log names the failing checks (`Readiness failed:`) and, for configuration, the loading step and the error class (`Configuration load failed:`); correct the setting or configuration and deploy it with a new release |
| Restore and failover tests | Schedule | Platform operations |
| Retention job and legal holds | Schedule; request of the records manager; every database restore | Records manager |
| Emergency stop | Security incident or AI-quality incident | Use-case owner or security operations, through the Decision API: agent step off, R3 off, intake paused or decision type suspended |

## 13.8 Cost management

| Driver | Control |
| --- | --- |
| GPU capacity in the local zone (fixed cost) | Smaller models for extraction and drafting; deterministic computation of all numbers; batch work outside peak hours |
| Tokens of cloud models | Budgets per run; cost per case as a metric; model choice per role |
| Always-on platform services (Service Bus Premium, DNS resolver endpoints, Container Registry Premium, build machines, firewall, gateways) | Shared platform resources across non-production environments; a dated monthly estimate |
| Non-production compute | Scale to zero where possible; ephemeral test sites ([test environment](12-test-environment.md)) |
| Log ingestion | Telemetry without content is small by design; sampling for traces; retention per table |

---

Reviewed and curated with the help of AI.
