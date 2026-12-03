# References

Microsoft documentation and other sources used by this guidance, checked in November 2026. Product documentation changes often; check the current version before adoption.

## Architecture guidance

| Source | Used for |
| --- | --- |
| [Azure Well-Architected Framework: AI workloads](https://learn.microsoft.com/en-us/azure/well-architected/ai/get-started) | Design principles for AI workloads |
| [Cloud Adoption Framework: Azure landing zone](https://learn.microsoft.com/en-us/azure/cloud-adoption-framework/ready/landing-zone/) | Landing zones and subscriptions |
| [AI agent orchestration patterns](https://learn.microsoft.com/en-us/azure/architecture/ai-ml/guide/ai-agent-design-patterns) | Sequential orchestration with human approval |
| [Baseline Microsoft Foundry chat reference architecture](https://learn.microsoft.com/en-us/azure/architecture/ai-ml/architecture/baseline-microsoft-foundry-chat) | Cloud-side network and security patterns |
| [Azure Local baseline reference architecture](https://learn.microsoft.com/en-us/azure/architecture/hybrid/azure-local-baseline) | Local platform patterns |
| [What is Zero Trust?](https://learn.microsoft.com/en-us/security/zero-trust/zero-trust-overview) | Security posture |
| [Microsoft Sovereign Cloud](https://learn.microsoft.com/en-us/azure/azure-sovereign-clouds/microsoft-sovereign-cloud) and [sovereign landing zone](https://learn.microsoft.com/en-us/azure/azure-sovereign-clouds/public/overview-sovereign-landing-zone) | Hosting options by data class |

## Local zone: Azure Local and Azure Arc

| Source | Used for |
| --- | --- |
| [What is Azure Local?](https://learn.microsoft.com/en-us/azure/azure-sovereign-clouds/private/azure-local/azure-local-overview) | Platform and connectivity requirements |
| [What's new in Azure Local](https://learn.microsoft.com/en-us/azure/azure-local/whats-new?view=azloc-2611) | Release 2611 |
| [AKS on Azure Local](https://learn.microsoft.com/en-us/azure/aks-hybrid-edge/local/aks-local-overview) and [connectivity modes](https://learn.microsoft.com/en-us/azure/aks-hybrid-edge/local/hyperconverged/connectivity-modes) | Runtime and semi-connected operation |
| [Workload identity on AKS on Azure Local](https://learn.microsoft.com/en-us/azure/aks-hybrid-edge/local/hyperconverged/workload-identity) | Preview status, enablement at creation |
| [Use GPUs in AKS on Azure Local](https://learn.microsoft.com/en-us/azure/aks-hybrid-edge/local/hyperconverged/deploy-gpu-node-pool) and [prepare GPUs for Azure Local](https://learn.microsoft.com/en-us/azure/azure-local/manage/gpu-preparation?view=azloc-2610) | GPU node pools and GPU passthrough |
| [Azure Local VM management](https://learn.microsoft.com/en-us/azure/azure-local/manage/azure-arc-vm-management-overview?view=azloc-2610) | Arc resource bridge and VM lifecycle |
| [Create AKS clusters on Azure Local with Bicep](https://learn.microsoft.com/en-us/azure/aks-hybrid-edge/local/create-clusters-bicep) and [Azure Verified Modules for Azure Local](https://github.com/Azure/bicep-registry-modules/blob/main/avm/res/azure-stack-hci/virtual-machine-instance/README.md) | Basis of the `azure-local` site adapter |
| [Arc gateway for Azure Local](https://learn.microsoft.com/en-us/azure/azure-local/deploy/deployment-azure-arc-gateway-overview?view=azloc-2611) and [private path](https://learn.microsoft.com/en-us/azure/azure-local/concepts/private-path-network-overview?view=azloc-2611) | Management connectivity |
| [Disconnected operations](https://learn.microsoft.com/en-us/azure/azure-local/manage/disconnected-operations-overview?view=azloc-2611), [identity](https://learn.microsoft.com/en-us/azure/azure-local/manage/disconnected-operations-identity?view=azloc-2611) and [policy](https://learn.microsoft.com/en-us/azure/azure-local/manage/disconnected-operations-policy?view=azloc-2611) | Disconnected operation |
| [Remote support for Azure Local](https://learn.microsoft.com/en-us/azure/azure-local/manage/get-remote-support?view=azloc-2610) | Consent-based support access |
| [Foundry Local on Azure Local](https://learn.microsoft.com/en-us/azure/azure-sovereign-clouds/private/foundry-local/overview), [inference API](https://learn.microsoft.com/en-us/azure/azure-sovereign-clouds/private/foundry-local/reference-inference-api-endpoints-payload), [authentication](https://learn.microsoft.com/en-us/azure/azure-sovereign-clouds/private/foundry-local/concept-authentication-authorization) and [Arc extension deployment](https://learn.microsoft.com/en-us/azure/azure-sovereign-clouds/private/foundry-local/deploy-foundry-local-arc-extension) | Local model serving |
| [Foundry Local requirements](https://learn.microsoft.com/en-us/azure/azure-sovereign-clouds/private/foundry-local/concept-requirements), [inference runtimes](https://learn.microsoft.com/en-us/azure/azure-sovereign-clouds/private/foundry-local/concept-inference-runtimes) and [own models](https://learn.microsoft.com/en-us/azure/azure-sovereign-clouds/private/foundry-local/concept-bring-your-own-models) | Model serving profiles and artefact formats |
| [Sovereign private cloud announcements, November 2026](https://techcommunity.microsoft.com/blog/azurearcblog/whats-new-with-sovereign-private-cloud-at-microsoft-ignite-2026/4573886) | Status of Foundry Local and related features |
| [SQL Server enabled by Azure Arc](https://learn.microsoft.com/en-us/sql/sql-server/azure-arc/overview?view=sql-server-ver17) and [SQL Server on Azure Local](https://www.microsoft.com/en-us/sql-server/blog/2026/09/28/sql-server-on-azure-local-is-now-generally-available/) | Local data platform |
| [Security overview of Azure Arc-enabled servers](https://learn.microsoft.com/en-us/azure/azure-arc/servers/security-overview) | Restrictions on remote operations |
| [Extensions for Arc-enabled Kubernetes](https://learn.microsoft.com/en-us/azure/azure-arc/kubernetes/extensions-release) | Flux, Policy, monitoring, Secret Store, retirements |
| [GitOps with Flux](https://learn.microsoft.com/en-us/azure/azure-arc/kubernetes/conceptual-gitops-flux2) | Pull-based delivery |
| [Flux configuration parameters](https://learn.microsoft.com/en-us/azure/azure-arc/kubernetes/gitops-flux2-parameters) | Release source verification; pending changes |
| [Monitor Kubernetes audit events on AKS on Azure Local](https://learn.microsoft.com/en-us/azure/aks-hybrid-edge/local/hyperconverged/kubernetes-monitor-audit-events) | Audit source for Kubernetes administration |
| [Workload identity for Arc-enabled Kubernetes](https://learn.microsoft.com/en-us/azure/azure-arc/kubernetes/workload-identity) and [Secret Store extension](https://learn.microsoft.com/en-us/azure/azure-arc/kubernetes/secret-store-extension) | Identity and secrets |
| [Arc gateway for Arc-enabled Kubernetes](https://learn.microsoft.com/en-us/azure/azure-arc/kubernetes/arc-gateway-simplify-networking), [quickstart with proxy settings](https://learn.microsoft.com/en-us/azure/azure-arc/kubernetes/quickstart-connect-cluster), [validation program](https://learn.microsoft.com/en-us/azure/azure-arc/kubernetes/validation-program) and [FAQ](https://learn.microsoft.com/en-us/azure/azure-arc/kubernetes/faq) | Test site and connectivity limits |

## Cloud zone services

| Source | Used for |
| --- | --- |
| [Container Apps networking](https://learn.microsoft.com/en-us/azure/container-apps/networking) and [reliability](https://learn.microsoft.com/en-us/azure/reliability/reliability-container-apps) | Cloud runtime |
| [Container Apps ingress](https://learn.microsoft.com/en-us/azure/container-apps/ingress-overview), [DNS of an internal environment](https://learn.microsoft.com/en-us/azure/container-apps/private-endpoints-with-dns), [Container Apps with Azure Firewall](https://learn.microsoft.com/en-us/azure/container-apps/use-azure-firewall) and [revisions](https://learn.microsoft.com/en-us/azure/container-apps/revisions) | Internal environment, app ingress, platform egress, worker revisions |
| [API Management virtual network concepts](https://learn.microsoft.com/en-us/azure/api-management/virtual-network-concepts), [v2 tiers](https://learn.microsoft.com/en-us/azure/api-management/v2-service-tiers-overview) and [integration with Application Gateway](https://learn.microsoft.com/en-us/azure/api-management/api-management-howto-integrate-internal-vnet-appgateway) | Partner edge |
| [Application Gateway infrastructure](https://learn.microsoft.com/en-us/azure/application-gateway/configuration-infrastructure), [network isolation](https://learn.microsoft.com/en-us/azure/application-gateway/application-gateway-private-deployment), [API Management outbound integration](https://learn.microsoft.com/en-us/azure/api-management/integrate-vnet-outbound) and [private endpoint](https://learn.microsoft.com/en-us/azure/api-management/private-endpoint) | Default routes per subnet; API Management Standard v2 networking |
| [WAF policy for Application Gateway](https://learn.microsoft.com/en-us/azure/web-application-firewall/ag/upgrade-ag-waf-policy) | Web application firewall |
| [Rewrite HTTP headers with Application Gateway](https://learn.microsoft.com/en-us/azure/application-gateway/rewrite-http-headers-url) | Mutual authentication server variables for forwarding the verified client certificate |
| [Teams activity feed notifications](https://learn.microsoft.com/en-us/graph/teams-send-activityfeednotifications) | Notifications with a link only |
| [Deployment types for Foundry Models](https://learn.microsoft.com/en-us/azure/foundry/foundry-models/concepts/deployment-types), [data privacy for Azure OpenAI](https://learn.microsoft.com/en-us/azure/foundry/responsible-ai/openai/data-privacy), [abuse monitoring](https://learn.microsoft.com/en-us/azure/foundry/openai/concepts/abuse-monitoring), [model retirement schedule](https://learn.microsoft.com/en-us/azure/foundry/openai/concepts/model-retirement-schedule) and [model version upgrade policy](https://learn.microsoft.com/en-us/azure/foundry/openai/how-to/working-with-models) | Cloud models; version pinning |
| [Foundry Models endpoints](https://learn.microsoft.com/en-us/azure/foundry/foundry-models/concepts/endpoints) | OpenAI-compatible endpoints |
| [Prompt Shields](https://learn.microsoft.com/en-us/azure/ai-services/content-safety/concepts/jailbreak-detection) and [Content Safety overview](https://learn.microsoft.com/en-us/azure/ai-services/content-safety/overview) | Screening; container retirement |
| [Service Bus private endpoints](https://learn.microsoft.com/en-us/azure/service-bus-messaging/private-link-service), [duplicate detection](https://learn.microsoft.com/en-us/azure/service-bus-messaging/duplicate-detection), [dead-letter queues](https://learn.microsoft.com/en-us/azure/service-bus-messaging/service-bus-dead-letter-queues) and [emulator](https://learn.microsoft.com/en-us/azure/service-bus-messaging/overview-emulator) | Zone exchange |
| [Private endpoints](https://learn.microsoft.com/en-us/azure/private-link/private-endpoint-overview), [default outbound access](https://learn.microsoft.com/en-us/azure/virtual-network/ip-services/default-outbound-access) and [Azure Firewall explicit proxy](https://learn.microsoft.com/en-us/azure/firewall/explicit-proxy) | Network |
| [Private endpoint DNS integration](https://learn.microsoft.com/en-us/azure/private-link/private-endpoint-dns-integration) and [Container Registry private endpoints](https://learn.microsoft.com/en-us/azure/container-registry/container-registry-private-endpoints) | Forwarding of public service zones; registry login and data endpoints; build machines |
| [Network security groups](https://learn.microsoft.com/en-us/azure/virtual-network/network-security-groups-overview) | Rule changes and established connections |
| [Azure SQL Database business continuity](https://learn.microsoft.com/en-us/azure/azure-sql/database/business-continuity-high-availability-disaster-recover-hadr-overview?view=azuresql) | Geo-restore conditions |
| [Azure Monitor private link](https://learn.microsoft.com/en-us/azure/azure-monitor/fundamentals/private-link-security) and [filtering OpenTelemetry](https://learn.microsoft.com/en-us/azure/azure-monitor/app/opentelemetry-filter) | Telemetry |
| [Azure Key Vault](https://learn.microsoft.com/en-us/azure/key-vault/general/overview) | Keys and certificates |
| [Role-based access control for applications in Exchange Online](https://learn.microsoft.com/en-us/exchange/permissions-exo/application-rbac) | Partner mailbox access |

## Data

| Source | Used for |
| --- | --- |
| [Ledger overview](https://learn.microsoft.com/en-us/sql/relational-databases/security/ledger/ledger-overview?view=sql-server-ver17) and [ledger limitations](https://learn.microsoft.com/en-us/sql/relational-databases/security/ledger/ledger-limits?view=sql-server-ver17) | Decision log |
| [Vector functions](https://learn.microsoft.com/en-us/sql/t-sql/functions/vector-functions-transact-sql), [VECTOR_SEARCH](https://learn.microsoft.com/en-us/sql/t-sql/functions/vector-search-transact-sql?view=sql-server-ver17) and [full-text search](https://learn.microsoft.com/en-us/sql/relational-databases/search/full-text-search?view=sql-server-ver17) | Retrieval; VECTOR_SEARCH is a preview function and is not used |
| [Vector data type](https://learn.microsoft.com/en-us/sql/t-sql/data-types/vector-data-type?view=sql-server-ver17), [editions of SQL Server 2025](https://learn.microsoft.com/en-us/sql/sql-server/editions-and-components-of-sql-server-2025?view=sql-server-ver17) and [full-text search on Linux](https://learn.microsoft.com/en-us/sql/linux/install-upgrade/setup-full-text-search?view=sql-server-ver17) | Dimension limit; developer editions; test site database |
| [Features of SQL Managed Instance enabled by Azure Arc](https://learn.microsoft.com/en-us/azure/azure-arc/data/managed-instance-features) | Alternative not selected |
| [Availability group failover modes](https://learn.microsoft.com/en-us/sql/database-engine/availability-groups/windows/failover-and-failover-modes-always-on-availability-groups?view=sql-server-ver17) | Conditions for failover without data loss |
| [Extensible key management](https://learn.microsoft.com/en-us/sql/relational-databases/security/encryption/extensible-key-management-ekm?view=sql-server-ver17) | Keys in the operator's HSM |
| [Editions and supported features of SQL Server 2025 on Linux](https://learn.microsoft.com/en-us/sql/linux/sql-server-linux-editions-and-components-2025?view=sql-server-ver17) | Extensible key management on Linux only with Azure Key Vault; the operating system of the local data platform |
| [SQL Server 2025 release notes](https://learn.microsoft.com/en-us/sql/sql-server/sql-server-2025-release-notes?view=sql-server-ver17) | Feature status |

## Agents and models

| Source | Used for |
| --- | --- |
| [Microsoft Agent Framework: self-hosting](https://learn.microsoft.com/en-us/agent-framework/hosting/self-hosting/) and [version 1.0](https://devblogs.microsoft.com/agent-framework/microsoft-agent-framework-version-1-0/) | Agent and workflow runtime |
| [vLLM](https://github.com/vllm-project/vllm), [online serving](https://docs.vllm.ai/en/latest/serving/online_serving/) and [CPU installation](https://docs.vllm.ai/en/latest/getting_started/installation/cpu/) | Fallback and test model serving |
| [Ollama OpenAI compatibility](https://docs.ollama.com/api/openai-compatibility) | Inner-loop model serving |
| [OpenTelemetry semantic conventions for generative AI](https://github.com/open-telemetry/semantic-conventions-genai) | Telemetry of model calls; content capture is opt-in |

## Security and operations

| Source | Used for |
| --- | --- |
| [Conditional Access](https://learn.microsoft.com/en-us/entra/identity/conditional-access/overview) and [Privileged Identity Management](https://learn.microsoft.com/en-us/entra/id-governance/privileged-identity-management/pim-getting-started) | Identity |
| [Defender for Containers support matrix](https://learn.microsoft.com/en-us/azure/defender-for-cloud/support-matrix-defender-for-containers) | Container security on Arc-enabled clusters |
| [Microsoft Sentinel](https://learn.microsoft.com/en-us/azure/sentinel/overview) and [move to the Defender portal](https://learn.microsoft.com/en-us/azure/sentinel/move-to-defender) | SIEM |
| [Azure Policy](https://learn.microsoft.com/en-us/azure/governance/policy/overview) | Guardrails |
| [Bicep](https://learn.microsoft.com/en-us/azure/azure-resource-manager/bicep/overview) and [deployment stacks](https://learn.microsoft.com/en-us/azure/azure-resource-manager/bicep/deployment-stacks) | Infrastructure as code; deny settings for shared resources |
| [Service account administration in Kubernetes](https://kubernetes.io/docs/reference/access-authn-authz/service-accounts-admin/) | Validation of service account tokens through TokenReview |

## Test environment

| Source | Used for |
| --- | --- |
| [Deploy a virtual Azure Local system](https://learn.microsoft.com/en-us/azure/azure-local/deploy/deployment-virtual?view=azloc-2611) and [nested virtualisation](https://learn.microsoft.com/en-us/azure/azure-local/manage/enable-nested-virtualization?view=azloc-2607) | Support position of virtual deployments |
| [Jumpstart FAQ](https://jumpstart.azure.com/faq), [LocalBox](https://jumpstart.azure.com/azure_jumpstart_localbox/getting_started) and [ArcBox DevOps](https://jumpstart.azure.com/azure_jumpstart_arcbox/DevOps) | Nested Azure Local and Arc-enabled K3s patterns |
| [LocalBox image hosting issue](https://github.com/microsoft/azure_arc/issues/3580) | Availability risk of Tier B |
| [MSLab](https://github.com/microsoft/MSLab) | Alternative virtual lab |
| [Validated distributions for Arc-enabled Kubernetes](https://learn.microsoft.com/en-us/azure/azure-arc/kubernetes/validation-program) and [Arc-enabled servers on an Azure VM](https://learn.microsoft.com/en-us/azure/azure-arc/servers/plan-evaluate-on-azure-virtual-machine) | Support boundaries of the cloud site |
| [Agents and tools with Foundry Local on Arc-connected AKS](https://learn.microsoft.com/en-us/azure/azure-arc/agents-tools-foundry-local/quickstart-edge-rag) | Cloud evaluation path for Foundry Local |
| [NC A100 v4 series](https://learn.microsoft.com/en-us/azure/virtual-machines/sizes/gpu-accelerated/nca100v4-series) | No nested virtualisation on GPU sizes |
| [AKS Edge Essentials requirements](https://learn.microsoft.com/en-us/azure/aks-hybrid-edge/edge-essentials/aks-edge-system-requirements) | Alternative test runtime |
| [SQL Server container images](https://mcr.microsoft.com/en-us/artifact/mar/mssql/server/about) | Test site database |
| [Azure pricing calculator](https://azure.microsoft.com/en-us/pricing/calculator/), [Service Bus pricing](https://azure.microsoft.com/en-us/pricing/details/service-bus/), [Azure Firewall pricing](https://azure.microsoft.com/en-us/pricing/details/azure-firewall/), [NAT gateway pricing](https://azure.microsoft.com/en-us/pricing/details/azure-nat-gateway/), [VPN gateway pricing](https://azure.microsoft.com/en-us/pricing/details/vpn-gateway/) | Indicative costs |

## Standards and regulation

| Source | Used for |
| --- | --- |
| [OWASP Top 10 for LLM applications](https://genai.owasp.org/llm-top-10/) | AI-specific threats |
| [EU AI Act, Article 14 (human oversight)](https://ai-act-service-desk.ec.europa.eu/en/ai-act/article-14) and [Article 26 (obligations of deployers)](https://ai-act-service-desk.ec.europa.eu/en/ai-act/article-26) | Oversight and log retention |
| [NIS2 Directive](https://eur-lex.europa.eu/eli/dir/2022/2555/oj) | Security risk management and incident reporting |
| [CloudEvents specification](https://github.com/cloudevents/spec) | Message envelope |
| [RFC 9457 Problem Details for HTTP APIs](https://www.rfc-editor.org/rfc/rfc9457.html) | API error model |
| [RFC 8785 JSON Canonicalization Scheme](https://www.rfc-editor.org/rfc/rfc8785) | Canonical form for evidence hashes |

---

Reviewed and curated with the help of AI.
