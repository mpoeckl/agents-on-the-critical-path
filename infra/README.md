# Infrastructure

Infrastructure as code for both zones. The local zone has one deployment model with a site adapter per site type ([ADR-0016](../docs/adr/ADR-0016-site-adapters.md)). Bicep with Azure Verified Modules where available. Planned for the implementation phase.

| Folder | Content | Guidance |
| --- | --- | --- |
| [`cloud-zone/`](cloud-zone/README.md) | Spoke network, Container Apps, SQL Database, Blob Storage, Service Bus, Key Vault, Container Registry, Azure OpenAI, Content Safety, API Management, Application Gateway, monitoring | [Azure architecture](../docs/08-azure-architecture.md#83-cloud-zone) |
| [`platform/`](platform/README.md) | Shared platform resources for cloud sites: Service Bus, Container Registry and build runner, Key Vault for test credentials, private DNS and resolver, optional firewall and VPN | [Test environment](../docs/12-test-environment.md#125-tier-a-design) |
| [`local-zone/`](local-zone/README.md) | Shared cluster configuration for every local-zone site and the site contract | [Site adapters](../docs/13-deployment-and-operations.md#site-adapters-for-the-local-zone) |
| [`sites/azure-local/`](sites/azure-local/README.md) | Site adapter for AKS on an existing Azure Local instance | [Azure architecture](../docs/08-azure-architecture.md#84-local-zone-on-azure-local) |
| [`sites/cloud/`](sites/cloud/README.md) | Site adapter for the cloud site: K3s on Azure VMs connected to Azure Arc, for Tier A and for development | [Test environment](../docs/12-test-environment.md#125-tier-a-design) |

`bom.yaml` is the platform bill of materials ([site adapters](../docs/13-deployment-and-operations.md#site-adapters-for-the-local-zone)): the Azure Local release with the vendor's solution extension, the Kubernetes versions of AKS on Azure Local and K3s, Arc agents and extensions, third-party components (network policy engine, Gateway API implementation, cert-manager, admission controller, vLLM), GPU drivers, SQL Server with cumulative update, compatibility level and collation, Agent Framework and SDK packages, and the API and module versions of the templates. Each entry names its support end, owner and validating tier.

Parameters carry no secrets and no defaults that imply a specific organisation, region or tenant.

---

Reviewed and curated with the help of AI.
