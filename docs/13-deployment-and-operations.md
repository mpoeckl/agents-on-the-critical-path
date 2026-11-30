# 13. Deployment and operations

This document describes how the solution is delivered to both zones, which gates a release passes, how configuration is managed, how the solution behaves when dependencies fail, and which operational procedures it needs.

## 13.1 Delivery model

```mermaid
flowchart LR
    A["Pull request"] --> B["Checks: lint, types, unit, contract,<br/>golden rules, security, telemetry allowlist"]
    B --> C["Build images once"]
    C --> D["Scan, SBOM, sign"]
    D --> E["Container Registry"]
    E --> F["Cloud zone: Bicep and<br/>Container Apps revisions"]
    E --> G["Signed release artifact:<br/>manifests, digests, configuration"]
    G --> H["Local zone: Flux pulls"]
    H --> I["Admission verifies signatures"]
    F --> J["Smoke tests and health"]
    I --> J
    J --> K{"Model, prompt or<br/>rule change?"}
    K -- "Yes" --> L["Evaluation gate"]
    K -- "No" --> M["Promote to the next environment"]
    L --> M
```

- **Build once.** Each service image is built once per commit, scanned, accompanied by a software bill of materials, signed and pushed to Azure Container Registry. Environments differ only by configuration.
- **Cloud zone.** The pipeline deploys infrastructure with Bicep and new Container Apps revisions, authenticating to Azure with workload identity federation (no stored secrets).
- **Local zone.** The pipeline does not reach into the local zone. It publishes the release (rendered manifests with image digests and configuration) as a signed OCI artifact to Azure Container Registry, or to a Git release repository in the operator network. Flux in the local cluster pulls the release, and admission control verifies the signatures ([ADR-0014](adr/ADR-0014-gitops-signed-images.md)).
- **Promotion** from development to test, pre-production and production uses the same digests.

## 13.2 Infrastructure as code

| Scope | Tooling |
| --- | --- |
| Cloud zone and the Azure side of the local zone | Bicep with Azure Verified Modules where available; deployment stacks with deny settings to protect deployed resources; parameter files per environment without secrets; what-if output in every pull request |
| Azure Local resources (AKS clusters, logical networks, VMs) | Bicep against the Azure Local resource providers, or the operator's existing tooling for Azure Local |
| Kubernetes workloads in the local zone | Kustomize base with overlays per environment (`test-site`, `pre-production`, `production`), rendered into the signed release artifact |
| Test site for the local zone | Bicep and scripts for the Tier A environment ([test environment](12-test-environment.md)) |

## 13.3 Release gates

| Change | Gates |
| --- | --- |
| Any code change | Lint, type checks, unit and contract tests, golden tests of rule sets, security tests, telemetry allowlist test, dependency audit, secret scanning |
| Infrastructure | Bicep build and lint; what-if review; policy compliance check |
| Rule set | Golden tests; approval of the owning business function |
| Prompt, agent specification or model role | Evaluation on the agent's evaluation set against the thresholds and the rules-only flow; approval of the design authority |
| Release contract or message schema | Release refusal tests; approval of the data owner |
| Decision type | Protocol tests (routing, segregation of duties, expiry, reconciliation); approval of the use-case owner |
| Production deployment | Change record; deployment in a maintenance window agreed with the business owners of the solution; rollback plan |

Changes that affect safety-relevant functions also pass the operator's own modification process.

## 13.4 Configuration management

- Configuration artefacts (agent specifications, prompts, tool manifests, rule sets and parameters, decision types, model roles, message schemas, release contracts, evaluation sets) are versioned in source control and released through the pipeline.
- Each zone holds a runtime copy of the released configuration. Services read only released versions.
- Every audit record names the versions that applied, so that a decision can be traced to the exact configuration.
- Switches per decision type are part of the configuration. For an emergency stop, the use-case owner or security operations change them through the Decision API (`PUT /decision-types/{id}/switches`); the change takes effect at once, is recorded as `config.switched` and is reflected in the configuration repository afterwards:

| Switch | Effect |
| --- | --- |
| Agent step off | The workflow uses the rules-only flow |
| R3 off | No non-binding actions are requested; open actions are cancelled or expire |
| Intake paused | Partner messages wait in the cloud zone until their time to live expires |
| Decision type suspended | No new proposals; open decisions can still be decided or expire |

## 13.5 Resilience and recovery

| Component | High availability | Recovery | Data loss |
| --- | --- | --- | --- |
| Services in the local zone | Several replicas; node failures tolerated | Warm standby cluster in a second data centre, kept in sync by GitOps | None (stateless) |
| SQL Server in the local zone | Availability group with a replica in a second data centre | Point-in-time restore from native backups held in both data centres | None after failover with synchronous commit; bounded by the log backup interval after a restore |
| Model serving | One replica per GPU, several replicas per model | Fallback profile; deterministic functions continue without models | None |
| Container Apps | Zone redundant, two or more replicas | Redeployment from code | None (stateless) |
| Azure SQL Database | Zone redundant | Point-in-time restore; geo-restore | Per service objective |
| Service Bus Premium | Zone redundant | Messages re-sent from the outbox of their source | In-flight messages, recovered from the outbox |
| Cloud region | n/a | Partner exchange falls back to the existing channels (e-mail, telephone); the local zone continues | Messages in flight, recovered from the outbox |

A restore test belongs to the acceptance of every deployment: the database is restored into an isolated environment, the decision log is verified against its ledger digests, and only then is the restore declared successful.

## 13.6 Degraded modes

The behaviour under failures follows from explicit dependencies:

| Dependency lost | Running work | New decisions | Manual continuation |
| --- | --- | --- | --- |
| Azure management plane (connected operation) | Continues; local workloads do not depend on Azure at runtime | Not affected | Not needed; no scaling, new VMs or cluster changes until reconnection |
| Microsoft Entra ID | Signed-in users continue until their tokens expire; local workloads continue; the zone exchange pauses when the gateway's token expires | Not possible once a user's session has expired | Existing procedures; decisions recorded afterwards |
| Link to the cloud zone | The local zone continues; outbound messages wait in the outbox; partner-facing functions pause | Possible for local decisions | Existing partner channels |
| Local model serving | No new agent steps; the rules-only flow can take over where enabled; decision queue and log continue | Possible for existing proposals | People work with rules-only proposals or existing procedures |
| A calculation engine | Affected options are not assessed | Wait for the engine | Existing procedures |
| The cloud zone or its region | No partner intake through the solution; queued messages resume later | Possible for local decisions | Existing partner channels |
| The solution as a whole | No assistance | n/a | Existing procedures and the systems of record, which always hold the authoritative state |

## 13.7 Operational procedures

| Procedure | Trigger | Owner |
| --- | --- | --- |
| Dead-letter handling | Message in a dead-letter queue | Platform operations (technical); use-case owner (business reconciliation) |
| Outbox backlog | Outbox age above threshold | Platform operations |
| Ledger verification failure | Verification job fails | Security operations; incident |
| Model endpoint failure | Health check or error rate | Platform operations; switch to fallback profile or rules-only flow |
| Model retirement | Retirement date announced | Design authority; evaluation and replacement before the date |
| Certificate rotation of the gateway identity | Expiry approaching | Platform operations |
| Key rotation | Key policy | Security operations |
| GitOps drift | Flux reports drift or failed reconciliation | Platform operations |
| Restore and failover tests | Schedule | Platform operations |
| Retention job and legal holds | Schedule; request of the records manager | Records manager |
| Emergency stop | Security incident or misbehaviour | Use-case owner or security operations, through the Decision API: agent step off, R3 off or intake paused per decision type |

## 13.8 Cost management

| Driver | Control |
| --- | --- |
| GPU capacity in the local zone (fixed cost) | Smaller models for extraction and drafting; deterministic computation of all numbers; batch work outside peak hours |
| Tokens of cloud models | Budgets per run; cost per case as a metric; model choice per role |
| Always-on platform services (Service Bus Premium, firewall, gateways) | Shared platform resources across non-production environments |
| Non-production compute | Scale to zero where possible; ephemeral test sites ([test environment](12-test-environment.md)) |
| Log ingestion | Telemetry without content is small by design; sampling for traces; retention per table |

---

Reviewed and curated with the help of AI.
