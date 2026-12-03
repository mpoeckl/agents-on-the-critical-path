# 8. Azure architecture

This document realises the logical architecture with Azure services: the local zone on Azure Local, the cloud zone in an Azure region, and the shared management plane. It also describes the planes between the local zone and Azure, connected and disconnected operation, landing zones and the status of the services used.

## 8.1 Overview

![Azure service mapping](images/azure-service-mapping.svg)

- The **local zone** runs on Azure Local in the operator's data centres: AKS enabled by Azure Arc for all services, Foundry Local for model serving with an optional vLLM fallback, and SQL Server 2025 for the operational store, retrieval and the decision log.
- The **cloud zone** uses managed services in an Azure region: Application Gateway, API Management, Azure Container Apps, Azure OpenAI in Microsoft Foundry, Azure AI Content Safety, Azure SQL Database, Service Bus Premium, Key Vault, Blob Storage and Container Registry. They are reachable only privately, through private endpoints or, for Container Apps, an internal environment; the Application Gateway listener is the only public endpoint. Microsoft Graph, used for the partner mailbox and notifications, is a Microsoft 365 service outside the region that the cloud zone reaches outbound through Azure Firewall.
- The **management plane** (Microsoft Entra ID, Azure Arc, Azure Monitor, Microsoft Defender for Cloud, Microsoft Sentinel, Azure Policy) serves both zones. For the local zone it is an administrative channel and a destination for telemetry without content.

## 8.2 Building blocks and Azure services

| Building block | Cloud zone | Local zone |
| --- | --- | --- |
| Decision API and events | n/a | `decision-service` on AKS enabled by Azure Arc; Kubernetes Gateway API ingress |
| Notification service | `notification-service` on Container Apps; Microsoft Graph for Teams activity feed notifications and e-mail | n/a |
| Decision service | n/a | `decision-service` on AKS; SQL Server 2025 |
| Workflow host and bounded agents | `workflow-host` on Container Apps with Microsoft Agent Framework | `workflow-host` on AKS with Microsoft Agent Framework |
| Signal intake | Partner exchange and intake workflows; Azure AI Content Safety Prompt Shields | Validation in `workflow-host`; change feeds through `connector-host` |
| Retrieval and evidence | n/a | `tool-gateway` with SQL Server 2025: vector data type, exact vector search after filtering, full-text search |
| Model endpoints | Azure OpenAI in Microsoft Foundry, with a deployment type that meets the data boundary | Foundry Local on Azure Local; optional fallback: vLLM on Azure Local VMs with GPU passthrough ([model serving profiles](#model-serving-profiles)) |
| Tool gateway, rules service, calculation adapters | `tool-gateway` on Container Apps (rules for cloud-side checks) | `tool-gateway` on AKS |
| Operational store | n/a | SQL Server 2025 on Azure Local VMs, enabled by Azure Arc |
| Decision log | Exchange records forwarded to the local zone | SQL Server 2025 ledger tables (audit records) and ordinary tables (evidence content) |
| Exchange store | Azure SQL Database with row-level security per partner; Blob Storage for the message archive | n/a |
| Configuration | Source control and pipelines; runtime copy as files mounted into each app from the release (for example Container Apps secret volumes), or in Azure SQL Database or App Configuration | Flux GitOps; runtime copy in SQL Server |
| System-of-record connectors | n/a | `connector-host` on AKS |
| Action executor | Optional `action-executor` on Container Apps for partner-side actions | `action-executor` on AKS |
| Boundary gateway and exchange | Service Bus Premium queues; `exchange-relay` on Container Apps | `boundary-gateway` on AKS |
| Partner exchange | Application Gateway WAF_v2, API Management, `partner-exchange` on Container Apps, Microsoft Entra B2B for portal users | n/a |
| Guardrails and evaluation | Prompt Shields; cloud-side agents evaluated with synthetic data ([model serving in test environments](12-test-environment.md#127-model-serving-in-test-environments)) | `evaluation-runner` on AKS |
| Identity and access | Entra ID app roles, managed identities, API Management policies | Kubernetes service accounts, network policies, Entra ID app roles for users |
| Observability | OpenTelemetry collector on Container Apps (default); Application Insights and Log Analytics through a private link scope; console output of Container Apps not collected | OpenTelemetry collector; Container insights with metrics and inventory only; Azure Monitor for Azure Local |
| Security monitoring | Defender for Cloud, Microsoft Sentinel | Defender for Cloud for servers and SQL; Defender for Containers; Sentinel |

## 8.3 Cloud zone

### Services and configuration

| Service | Configuration |
| --- | --- |
| Azure Container Apps | Workload profiles environment in the spoke with internal accessibility: a static private IP in the Container Apps subnet and no public endpoint. Ingress per app as below. Zone redundant, at least two replicas per app, scale rules on queue length, managed identity per app |
| Application Gateway WAF_v2 | The only public listener; WAF policy with managed rule sets; mutual TLS in strict mode on the listener for partner systems; zone redundant |
| API Management Standard v2 | One product per partner. The Application Gateway terminates mutual TLS and forwards the verified client certificate (or its thumbprint) in a header set by a rewrite rule; API Management validates issuer, audience and app role of every token and checks that the token's client application matches the forwarded certificate. Request validation against the API schema; rate limits and quotas; logging without payloads. An inbound private endpoint, which covers the gateway only (management goes through Azure Resource Manager, and the developer portal is not used), and outbound virtual network integration into its subnet. Premium v2 with virtual network injection is the alternative where an organisation requires injection. Check regional availability |
| Azure OpenAI in Microsoft Foundry | Deployment type chosen for the required processing boundary, for example a Data Zone deployment in the EU. Calls are stateless; no stored responses, threads, files or vector stores. Abuse monitoring may store flagged prompts and outputs for human review in the geography of the resource; apply for modified abuse monitoring where the data class requires it. Content filters on. Each deployment pinned to a model version with the upgrade policy `NoAutoUpgrade` (default), so that a missed replacement stops the deployment instead of changing the model; versions replaced through the evaluation gate before their retirement date |
| Azure AI Content Safety | Prompt Shields on every partner message before any model reads it |
| Azure SQL Database | Exchange store with outbox and inbox; row-level security per partner; zone redundant; customer-managed keys where required; private endpoint only |
| Azure Service Bus Premium | Exchange queues ([zone exchange](07-zone-exchange.md)); private endpoint; shared access keys disabled; customer-managed keys where required |
| Azure Blob Storage | Archive of original partner messages with a retention policy; private endpoint |
| Azure Key Vault | Keys and certificates of the cloud zone; purge protection in production and pre-production; test environments may turn it off so that a final cleanup can purge the vault; private endpoint |
| Azure Container Registry | Premium tier, which private endpoints require. Signed images and release artefacts for both zones; public network access disabled; a private endpoint for the login server and the data endpoint of each registry region, reachable from the local zone over ExpressRoute |
| Microsoft Graph | Partner mailbox access limited to that mailbox by role-based access control for applications in Exchange Online. E-mail notifications are sent from one mailbox, with send rights scoped the same way. Teams notifications go to the activity feed of a Teams app installed for each recipient, with the application permission for activity feed notifications or resource-specific consent per user. Notifications carry a link only |
| Azure Monitor | Application Insights and Log Analytics through an Azure Monitor private link scope |

**Container Apps ingress.** API Management runs outside the internal environment, so an app that it calls needs ingress that accepts calls from the virtual network; it reaches the app by its host name in the environment's default domain (name resolution below).

| Apps | Ingress | Reachable from |
| --- | --- | --- |
| Called by API Management (`partner-exchange`) | Enabled, `external: true`, HTTPS only | The virtual network, through the environment's internal load balancer; not from the internet, because the environment has no public endpoint |
| Called only by apps of the environment (`tool-gateway`, the OpenTelemetry collector) | Enabled, `external: false` | Apps of the same environment |
| Queue and table workers (`workflow-host`, `exchange-relay`, `notification-service`, `action-executor`) | Disabled | No caller |

### Network

![Cloud zone network](images/cloud-zone-network.svg)

| Subnet | Content | Inbound | Outbound |
| --- | --- | --- | --- |
| Application Gateway | Application Gateway WAF_v2 | Internet, HTTPS 443 | API Management private endpoint |
| API Management | Outbound integration of API Management | n/a | Container Apps environment |
| Container Apps | Workload profiles environment | From the API Management subnet only, to apps with `external: true` | Private endpoints; through the firewall, the platform dependencies of Container Apps, Microsoft Entra ID and Microsoft Graph |
| Build machine | Build machines of the pipeline ([delivery model](13-deployment-and-operations.md#131-delivery-model)) | n/a | Private endpoints of the registry and of the services that smoke tests call; the source control service through the firewall |
| Private endpoints | Service Bus, SQL Database, Blob Storage, Key Vault, Container Registry, Azure OpenAI, Content Safety, API Management inbound, Azure Monitor | From the spoke; Service Bus and Container Registry also from the local zone over ExpressRoute | n/a |

Default routes differ per subnet; there is no default outbound access. Hub routing, including gateway route propagation, follows the organisation's landing zone.

| Subnet | Default route | Allowed through the firewall |
| --- | --- | --- |
| Application Gateway | Internet; Application Gateway v2 supports a route through a firewall only with network isolation, the alternative where policy requires it | n/a |
| API Management | Azure Firewall | The outbound dependencies that API Management documents |
| Container Apps | Azure Firewall | The platform dependencies that Container Apps documents (for example Microsoft Container Registry), Microsoft Entra ID, Microsoft Graph |
| Build machine | Azure Firewall | The source control service and the package sources of the build |

Name resolution:

- Private DNS zones are linked to the hub and the spoke. Private endpoints register their records through DNS zone groups.
- The operator's DNS forwards the public zone of each service that the local zone uses, not only its private link zone, to the inbound endpoint of the DNS Private Resolver. The resolver's outbound rules forward only the operator's own domains, so that no forwarding loop arises.

| Name | Forwarded by the operator's DNS | Private DNS zone in Azure |
| --- | --- | --- |
| `<namespace>.servicebus.windows.net` | `servicebus.windows.net` | `privatelink.servicebus.windows.net` |
| `<registry>.azurecr.io`, and `<registry>.<region>.data.azurecr.io` for each registry region | `azurecr.io` | `privatelink.azurecr.io` |
| `<app>.<default domain>` of the Container Apps environment, used by API Management | Not forwarded | The environment's default domain, with a wildcard record to the environment's static IP |

Azure Policy denies public network access on every service; the Application Gateway listener is the only public endpoint.

## 8.4 Local zone on Azure Local

![Local zone on Azure Local](images/local-zone-deployment.svg)

| Element | Configuration |
| --- | --- |
| Azure Local instances | Validated machines with GPUs where local models serve production load. One instance per data centre where the recovery objectives require a second site; the second instance runs as warm standby |
| AKS enabled by Azure Arc | One workload cluster per instance with a system node pool (platform extensions), an application node pool (deployment units) and a GPU node pool (model serving). Namespaces per deployment unit, network policies, pod security admission and resource quotas. Workload identity is not enabled (default), because the preview can be enabled only at creation and cannot be disabled ([status](#88-service-selection-and-status)); adopting it after general availability means new clusters from the site adapter |
| Ingress | Istio as the Gateway API implementation, because Foundry Local requires it; it serves the Decision API, reachable only from the operator network |
| Certificates | cert-manager with an issuer of the operator's PKI; no local key material in Azure |
| GitOps | Flux extension: a cluster-scoped Flux configuration applies the platform source, and namespace-scoped ones apply the workload releases (default) ([deployment and operations](13-deployment-and-operations.md#131-delivery-model)) |
| Policy and admission | Azure Policy extension for admission rules: approved registries, no privileged containers, required labels. Image signatures are verified by an open-source admission controller, Kyverno in the reference implementation (Ratify needs a Gatekeeper of its own beside the one of the Azure Policy extension), because Azure Policy alone does not verify signatures on Arc-enabled clusters. In each application namespace, admission allows only the images of its deployment unit, and refuses host mounts, automatically mounted API tokens and changes to roles or network policies from workload releases ([supply chain](09-security.md#97-supply-chain)) |
| Model serving | Foundry Local as the baseline, with an optional vLLM fallback ([model serving profiles](#model-serving-profiles)) |
| SQL Server 2025 | On Windows Server 2025 VMs on Azure Local, enabled by Azure Arc for inventory and Defender. Operational store and decision log in one database (separate schemas): an ordinary database whose audit record tables are ledger tables ([ADR-0010](adr/ADR-0010-one-sql-engine.md)); retrieval index in the same instance. Availability group with synchronous commit across the instances where a second site exists, with a quorum witness in a third location outside both data centres ([resilience and recovery](13-deployment-and-operations.md#135-resilience-and-recovery)). Platform operations apply cumulative updates replica by replica. Transparent data encryption with keys in the operator's HSM through extensible key management; this requires SQL Server on Windows, since [SQL Server on Linux](https://learn.microsoft.com/en-us/sql/linux/sql-server-linux-editions-and-components-2025?view=sql-server-ver17#unsupported-features-and-services) supports extensible key management only with Azure Key Vault. Native backups to backup servers in each data centre |
| Arc resource bridge | Lifecycle of Azure Local VMs and AKS clusters requested through Azure Resource Manager |
| Management connectivity | Arc gateway for the Azure Local infrastructure and Azure Local VMs. AKS clusters reach their required endpoints through the operator's proxy, because the Arc gateway for AKS on Azure Local is in preview |
| Registry mirror | An OCI registry in each data centre (for example Harbor or a CNCF Distribution registry). It pulls from Azure Container Registry the signed release artefact, the images with their signatures and the model packages of the current and the previous release. The release refers to images in this registry through the site contract item `registry`, and Flux pulls the release from it, so that restarts, failover and rollback do not depend on the registry in Azure. Arc extensions and node images still come from Microsoft registries, so recovery that needs new nodes or a new cluster waits for connectivity to Azure |

### Model serving profiles

| Profile | Runs on | Status | Model artefact | Token check | Operated by |
| --- | --- | --- | --- | --- | --- |
| Foundry Local (baseline) | GPU node pool, as an Azure Arc extension | Inference generally available | From the Foundry catalogue or an own model, in the format of the selected runtime | Built-in service account token authentication for callers in the same cluster (audience `foundry-local`), switched on explicitly | Platform operations (Microsoft extension) |
| vLLM on Azure Local VMs (optional fallback) | Azure Local VMs with GPU passthrough | Platform generally available; vLLM is open source | The same model and revision in the format vLLM loads; Foundry catalogue artefacts, for example ONNX, are not interchangeable with it | An authenticating proxy that validates the callers' service account tokens through the cluster's TokenReview API by the rules of [identities](09-security.md#92-identities); it depends on the cluster's Kubernetes API | Platform operations |
| vLLM on CPU (tests) | The `cloud` site | Open source | A small open-weight model | The same authenticating proxy: TokenReview with the audience of the model service and SubjectAccessReview against the units that the [permission matrix](09-security.md#93-permission-matrix) allows | Reference implementation |

- Every profile receives the same token audience, path and request format from the same client. The model register records per profile the model, revision, format, quantisation and chat template; a profile serves a model role only after the evaluation gate on that profile.
- The fallback is optional (default) and required only where the selected GPU is in preview for GPU node pools of AKS on Azure Local; elsewhere, the rules-only flow, where enabled, is the degradation path. It needs GPUs outside the node pool, reserved or released in a planned procedure, and its artefacts in the registry mirror of each data centre; its activation time is measured on validated hardware (Tier C).

### Sizing guidance

The reference architecture does not prescribe a size. The main drivers are:

- **GPU capacity** for the peak hour of model calls, with headroom for the loss of one node and for upgrades of the GPU node pool, which need a free GPU. Deterministic computation of all numbers and smaller models for extraction and drafting reduce the need.
- **Database** size and throughput for the decision log, which grows with every transition, and for evidence content within its retention.
- **Separation of pre-production** from production, either by a separate cluster on the standby instance or by separate hardware, with its own identities and without an action identity.

A load test of the machine path (from a validated event to a proposal) and a restore test of the database belong to the acceptance of every deployment ([deployment and operations](13-deployment-and-operations.md)).

## 8.5 Planes between the local zone and Azure

![Planes between the local zone and Azure](images/planes.svg)

In connected operation, customer data stays in the local zone, while Azure Resource Manager and Azure Arc act as an administrative channel that can change configuration and run privileged operations. Three planes are kept apart, and software is pulled separately. Every connection is opened from the local zone; administrative commands arrive over the connections that the Arc agents establish.

| Plane | Direction of content | Content | Controls |
| --- | --- | --- | --- |
| 1 Application data | Both directions | Released message types ([zone exchange](07-zone-exchange.md)) | Boundary gateway with schema validation and release check; Service Bus with a private endpoint over ExpressRoute |
| 2 Administration | Azure to the local zone | Lifecycle of VMs and clusters, node pools and upgrades, extensions, GitOps configuration, policy assignments, updates, remote support sessions | Permitted operations below; Activity Log of every Azure Resource Manager operation to the SIEM; the other administrative paths in [administration](09-security.md#99-administration) |
| 3 Telemetry | Local zone to Azure | Resource metadata, metrics, health, security alerts, inventory, update and backup status; identifiers only | Content-free logging; collector filter |
| Software supply | Pulled by the local zone | Images, model packages, platform updates | Signed and scanned; admission of signed images only |

### Permitted administrative operations

| Operation | Path | Who | Control |
| --- | --- | --- | --- |
| Lifecycle of VMs and clusters | Azure Resource Manager and the Arc resource bridge | Platform operators | Eligible roles activated through Privileged Identity Management with approval and a change record |
| Extensions on clusters and machines | Azure Resource Manager | Release pipeline only | Approved extension types; on Arc-enabled machines a local extension allowlist and disabled remote connections |
| Run command, custom scripts, SSH through Arc | Not permitted | No one | Custom roles exclude these permissions; disabled locally on the machines |
| Workload releases and model deployments | Flux, through namespace-scoped configurations, each limited to the namespace of its deployment unit | Release pipeline | Signed releases approved by the design authority |
| Admission policies, trust roots, namespaces, roles and network policies | Flux from the platform source, through a cluster-scoped configuration | Platform pipeline | Own signing key; approval of security; the release pipeline cannot publish to this source |
| Policy assignments and updates | Azure Policy, Azure Update Manager | Platform operators | Maintenance windows agreed with the business owners of the solution |
| Remote support by Microsoft | Remote support for Azure Local after a support request | Microsoft support with the operator's consent | Consent per incident with access level and duration; revocable; diagnostics level by default; any session that could show protected data needs the data owner's approval |
| Kubernetes API | Privileged access workstations on the management network | Platform operators | No Kubernetes API access through Azure (cluster connect is not used) |

The connected mode leaves residual trust in the provider of the management plane and in every identity with write access to the local zone's resources in Azure. The controls limit and record this access; they cannot remove it. Each adopting organisation decides whether the residual trust is acceptable for its data classes, or whether the local zone must run in disconnected operation.

## 8.6 Connected and disconnected operation

| Aspect | Connected operation | Disconnected operation |
| --- | --- | --- |
| Control plane | Azure Resource Manager and Azure Arc in Azure | Local control plane of Azure Local disconnected operations on a dedicated management cluster |
| Identity for administration | Microsoft Entra ID with Privileged Identity Management | Active Directory with AD FS, which disconnected operations require, and local role-based access control |
| User sign-in to the Decision API | Microsoft Entra ID | Microsoft Entra ID while reachable, or a local identity provider that the Decision API also trusts; configured independently of the identity for administration |
| Policy | Azure Policy | The policy subset supported by disconnected operations |
| Security monitoring | Defender for Cloud and Microsoft Sentinel | Local security tooling and SIEM |
| Telemetry | Azure Monitor | Local monitoring stack |
| Software supply | Container Registry in Azure through a private endpoint | Local registry and local release repository |
| Zone exchange | The boundary gateway opens the connection to the cloud zone and authenticates with Microsoft Entra ID | Unchanged, if the organisation keeps a cloud zone. The exchange still depends on Microsoft Entra ID, so the local zone is not air-gapped |

Connectivity limits apply in connected operation and should be part of the operational design:

- Azure Local requires each instance to synchronise with Azure at least once every 30 consecutive days.
- AKS on Azure Local can run semi-connected for up to 30 days; during that time clusters cannot be created, updated or deleted, and Container insights is not available.
- Arc-enabled Kubernetes clusters renew their managed identity certificate during days 46 to 90 of its 90-day validity; a cluster that stays disconnected past the validity has to be onboarded again. The limit matters for the `cloud` site; for AKS on Azure Local the 30-day limit applies first.

Past these limits, cluster certificates can expire, and recovery can require repair or redeployment of the cluster. Operations track the time since the last synchronisation of each instance and the last connection of each cluster ([operational procedures](13-deployment-and-operations.md#137-operational-procedures)). Changes to the cluster configuration made in Azure while a cluster is disconnected wait until it reconnects; a pending change with protected settings has a limited lifetime and may have to be repeated.

Disconnected operation is a separately qualified variant, not a mode that a connected deployment switches to during an outage. It has its own prerequisites (eligibility and a support agreement, supported hardware, a dedicated management cluster, Active Directory with AD FS) and its own bill of materials (the AKS versions, extensions and policy subset that disconnected operations support, a local registry and release repository, and procedures to import platform updates, images and models). Moving an existing instance between the modes is not part of the reference architecture. The variant can be tested only on such hardware ([test environment](12-test-environment.md)).

## 8.7 Landing zones and environments

| Scope | Placement | Content |
| --- | --- | --- |
| Platform subscriptions (existing) | Platform management group | Identity, management (Log Analytics, Sentinel), connectivity (hub, ExpressRoute, firewall, DNS) |
| Cloud zone, production | Application landing zone (Corp or Online, depending on the organisation's rules for internet-facing workloads) | Cloud zone resources of production |
| Cloud zone, non-production | Application landing zone | Development, test and pre-production of the cloud zone |
| Local zone resources | Dedicated management group for private cloud resources | Azure Local instances, AKS clusters, Arc-enabled servers and SQL Server; resource metadata only |

| Environment | Cloud zone | Local zone | Data |
| --- | --- | --- | --- |
| Development | Non-production subscription | Test site in Azure ([test environment](12-test-environment.md)) | Synthetic data only |
| Test | Non-production subscription | Test site in Azure, periodically nested Azure Local | Synthetic data only |
| Pre-production | Non-production subscription | Pre-production cluster on Azure Local | Copies of production data only in the local zone; no action identity; replays without action tools |
| Production | Production subscription | Production cluster on Azure Local | Production |

## 8.8 Service selection and status

Services are selected by the following rules:

- Generally available services offered in the chosen region or on Azure Local are the default.
- A preview feature is used only where no generally available alternative meets the requirement, and only with a generally available fallback.
- Services that are retired, retiring or announced for deprecation are not used.
- Third-party components are open source, can run on Azure Local and in Azure, and are used only where Azure has a gap.

| Service or feature | Status as of November 2026 | Use in the reference architecture |
| --- | --- | --- |
| Azure Local (release 2611) | Generally available | Local zone platform |
| AKS enabled by Azure Arc on Azure Local | Generally available | Local zone runtime |
| Foundry Local on Azure Local | Inference generally available since November 2026; agent service, guardrails, portal integration and the transition from connected to disconnected operation in preview | Baseline for local model serving, inference only. The portal integration is not used, because it needs an endpoint that Azure reaches under a public name |
| GPU node pools of AKS on Azure Local | Generally available for Linux node pools; some GPU models in preview | Check the selected GPU model; where it is in preview, the vLLM fallback on VMs is the generally available path |
| GPU passthrough for Azure Local VMs | Generally available | Optional fallback model serving |
| SQL Server 2025 on Azure Local | Generally available; single-precision vector data type generally available, up to 1,998 dimensions; half-precision vectors and the approximate vector index in preview | Local data platform; exact vector search only; preview features off |
| Flux GitOps, Azure Policy and Container insights extensions | Generally available | Delivery, admission and monitoring |
| Azure Key Vault Secret Store extension | Generally available; authenticates through workload identity | Not used in the local zone until workload identity is generally available on AKS enabled by Azure Arc |
| Workload identity on AKS enabled by Azure Arc | Preview; can be enabled only at cluster creation, cannot be disabled, and changes token signing | Not enabled (default); certificate credential for the boundary gateway; new clusters after general availability |
| Image signature verification on Arc-enabled clusters | Open-source admission controllers (for example Ratify or Kyverno) | Admission of signed images in the local zone; Kyverno in the reference implementation |
| Arc gateway | Generally available for the Azure Local infrastructure, Azure Local VMs and Arc-enabled Kubernetes; [preview for AKS on Azure Local](https://learn.microsoft.com/en-us/azure/azure-local/deploy/deployment-azure-arc-gateway-overview?view=azloc-2611) | Azure Local infrastructure; operator proxy for AKS clusters until generally available |
| KAITO on AKS enabled by Azure Arc | Preview | Not used |
| Defender for Containers on Arc-enabled clusters | Plan generally available; runtime threat detection for Arc clusters in preview | Posture and admission; runtime threat detection is not relied on until it is generally available |
| Key Vault Secrets Provider extension for Arc-enabled Kubernetes | Retiring on 9 October 2027 | Not used |
| Microsoft Agent Framework 1.x | Core packages generally available (.NET and Python); some packages prerelease | Agent and workflow runtime in both zones; prerelease packages are not used |
| Azure Container Apps, Service Bus Premium, Azure SQL Database, Application Gateway WAF_v2, API Management v2 tiers | Generally available (regional availability varies) | Cloud zone |
| Azure OpenAI in Microsoft Foundry; Azure AI Content Safety Prompt Shields | Generally available | Cloud models and screening |
| Azure AI Content Safety containers | Retiring on 30 April 2027 | Not used; architectural controls in the local zone |
| Microsoft Sentinel in the Azure portal | Experience ends after 31 March 2027 | Sentinel in the Defender portal |

Check the status of each item against current Microsoft documentation before adoption; the [references](references.md) list the sources.

---

Reviewed and curated with the help of AI.
