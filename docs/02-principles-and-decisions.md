# 2. Principles and decisions

The principles translate the two conditions of regulated operations (an accountable person commits every binding change, and sensitive data stays under the operator's control) into design rules. The key decisions realise them. Each decision has an architecture decision record (ADR) with its context, alternatives and consequences.

## 2.1 Architecture principles

| ID | Principle | Design rule | Rationale |
| --- | --- | --- | --- |
| P01 | Agents propose, people commit | No component holds credentials that can commit a binding change. Approved changes are handed off to the accountable person, who commits them in the system of record's own interface. The solution reads the result back; only a commit that matches the approval closes a decision without a person's further input. | Accountability assigned by law, licence, contract or policy stays with a person. A compromised or mistaken agent cannot write a record: a wrong proposal still needs a person's approval and commit, and the read-back exposes deviations. |
| P02 | Data stays where its class allows | A building block runs in the cloud zone only if every data item it processes is released for the cloud. Otherwise it runs in the local zone. | Data classes restrict where data may be processed, stored and logged. |
| P03 | The local zone initiates | The local zone opens every connection to the cloud zone. Only allowlisted message types cross the boundary, and messages from the local zone carry only released values. | No inbound path into the local zone; connections are opened from the zone with the higher security level. |
| P04 | Rules are computed | Deterministic services calculate dates, quantities, limits, costs, rule results and rankings. Models read, search, nominate candidates and draft explanations. | Numbers and feasibility must be reproducible, testable and owned by a business function. |
| P05 | Agents run inside workflows | A workflow fixes the order of the steps. Within a step, an agent chooses tools and arguments from a closed manifest, within fixed budgets. Agents do not converse with each other. | The workflow keeps the sequence predictable; the agent adds flexibility only within a step. |
| P06 | Rights are enforced by the platform | Decision rights are enforced through identities, permissions and tool manifests at call time, never through instructions to a model. | A model can ignore instructions; it cannot bypass permissions that the platform enforces. |
| P07 | Evidence by design | Every proposal carries its sources and their versions. Every transition is logged append-only. Content stays in the stores of the zone that processed it; telemetry carries identifiers only. | Decisions stay verifiable after sources change; telemetry is filtered and tested so that it carries no content. |
| P08 | Beat the rules-only baseline | The rules-only flow is built first and kept as comparator and fallback. Agents are credited only with the outcome they add on the same cases. | The business case of the AI part must hold against the simplest alternative. |
| P09 | Safe degradation | The loss of a model, of the cloud zone or of the solution as a whole does not stop the work. Deterministic functions, the decision queue and existing procedures remain available. | Critical operations cannot depend on an optional assistant. |
| P10 | One application model | The same container images, interfaces and model APIs run in both zones. Configuration, not code, differs between the zones. | A building block can move between zones without redesign, for example when a data classification changes. |
| P11 | Everything as code | Infrastructure, policies, rule sets, prompts, model roles, message schemas, release contracts and evaluation sets are versioned and released through pipelines. | Every change is reviewable, testable and reversible. |
| P12 | Generally available first | Generally available services by default. A preview feature only with a generally available fallback. No retiring services. Model versions are replaced before their retirement date. | Supportability of a critical solution. |
| P13 | Zero Trust | Every request is verified explicitly, access is least privilege, and the design assumes breach. | Standard security posture for regulated workloads. |

## 2.2 Key decisions

| ADR | Decision | Main reason |
| --- | --- | --- |
| [ADR-0001](adr/ADR-0001-two-hosting-zones.md) | Two hosting zones by data class: a local zone on Azure Local and a cloud zone in an Azure region | Sensitive data and the models that read it stay in the operator's data centres; partner exchange uses managed cloud services |
| [ADR-0002](adr/ADR-0002-local-zone-initiates.md) | The local zone opens every connection; the zones exchange queued messages through Azure Service Bus | No inbound path into the local zone; asynchronous, idempotent delivery tolerates link failures |
| [ADR-0003](adr/ADR-0003-one-application-model.md) | Same container images on AKS enabled by Azure Arc in the local zone and on Azure Container Apps in the cloud zone | Portability between the zones with low operational effort in the cloud |
| [ADR-0004](adr/ADR-0004-agents-inside-workflows.md) | Bounded agents run inside deterministic workflows built with Microsoft Agent Framework; the workflow executes every tool call | Fixed sequence, enforced tool manifests and complete logging of every call |
| [ADR-0005](adr/ADR-0005-deterministic-core-first.md) | Deterministic services compute numbers, rule results and rankings; the rules-only flow is built first | Reproducible results; comparator and fallback for every agent |
| [ADR-0006](adr/ADR-0006-people-commit.md) | No commit credentials; approved changes are handed off and reconciled after a read-back | Accountability stays with a named person; the result is verified, not assumed |
| [ADR-0007](adr/ADR-0007-non-binding-actions.md) | Non-binding actions only, through a separate action executor with idempotency keys | Bounded autonomy without binding effect; no duplicate actions after failures |
| [ADR-0008](adr/ADR-0008-version-bound-approvals.md) | Approvals are bound to a proposal version and its hash; supersession, expiry and a re-check before the hand-off | An approval applies only to the version and content hash it names |
| [ADR-0009](adr/ADR-0009-decision-log.md) | Append-only audit records apart from evidence content with its own retention; persons only through pseudonymous actor references; telemetry without content | Verifiable history, deletable content and person references, no content in monitoring |
| [ADR-0010](adr/ADR-0010-one-sql-engine.md) | One SQL engine family for operational data, retrieval and the decision log: SQL Server 2025 locally, Azure SQL Database in the cloud | One generally available engine family: ledger tables in both zones; vector and full-text search where retrieval runs, in the local zone |
| [ADR-0011](adr/ADR-0011-openai-compatible-models.md) | Models behind OpenAI-compatible endpoints; open-weight models served in the local zone | A model or its host changes by configuration; models that read protected data run only in the local zone |
| [ADR-0012](adr/ADR-0012-release-contract.md) | Schema validation and a release check as two separate controls at the zone boundary | A message can be well-formed and still not be released |
| [ADR-0013](adr/ADR-0013-local-workload-identity.md) | Workloads in the local zone authenticate without a runtime dependency on Azure | Local workloads keep running when the management plane or Entra ID cannot be reached |
| [ADR-0014](adr/ADR-0014-gitops-signed-images.md) | Signed images, delivered to the local zone by GitOps pull | The local zone pulls its software; nothing is pushed into it |
| [ADR-0015](adr/ADR-0015-tiered-test-environment.md) | Tiered test environment for the local zone, with an Arc-enabled Kubernetes test site in Azure as the default | Azure Local requires validated physical hardware; nested deployments serve evaluation only |
| [ADR-0016](adr/ADR-0016-site-adapters.md) | One deployment model for the local zone: identical workloads and cluster configuration, and one site adapter each for Azure Local and for a cloud site | The code that deploys production is the code that is tested; adopters can develop in Azure first |

## 2.3 Trade-offs accepted

The principles carry costs that each adopting organisation should accept explicitly:

- **Manual entry time.** People commit binding changes in the system of record's own interface. The hand-off provides the approved values, but the entry takes minutes. Time is expected to be lost mainly before the decision; the hand-off time measure ([evaluation](14-evaluation-and-governance.md#144-measures)) shows whether the trade-off is small.
- **Fixed cost of local inference.** GPU capacity in the local zone is paid for whether it is used or not. Smaller models, deterministic computation of all numbers and batch work outside peak hours reduce the required capacity.
- **Two operating models.** The cloud zone runs on managed services; the local zone runs on Azure Local with AKS enabled by Azure Arc. One application model and GitOps limit the difference to the platform layer.
- **Residual trust in the management plane.** In connected operation, Azure Resource Manager and Azure Arc can change configuration in the local zone. The reference architecture restricts and audits that plane; disconnected operation of Azure Local removes it at the cost of a local control plane ([Azure architecture](08-azure-architecture.md)).

---

Reviewed and curated with the help of AI.
