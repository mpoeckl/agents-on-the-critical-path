# Infrastructure

Infrastructure as code for both zones and for the cloud-only test environment of the local zone. Bicep with Azure Verified Modules where available. Planned for the implementation phase.

| Folder | Content | Guidance |
| --- | --- | --- |
| [`cloud-zone/`](cloud-zone/README.md) | Spoke network, Container Apps, SQL Database, Service Bus, Key Vault, Container Registry, Azure OpenAI, Content Safety, API Management, Application Gateway, monitoring | [Azure architecture](../docs/08-azure-architecture.md#83-cloud-zone) |
| [`platform/`](platform/README.md) | Shared platform resources for test environments: Service Bus, Key Vault, private DNS, Arc gateway, optional firewall and VPN | [Test environment](../docs/12-test-environment.md#125-tier-a-design) |
| [`local-zone/`](local-zone/README.md) | Templates for AKS enabled by Azure Arc and its extensions on an existing Azure Local instance | [Azure architecture](../docs/08-azure-architecture.md#84-local-zone-on-azure-local) |
| [`test-site/`](test-site/README.md) | Site network, K3s virtual machines, Arc connection and extensions for the Tier A test site | [Test environment](../docs/12-test-environment.md) |

Parameters carry no secrets and no defaults that imply a specific organisation, region or tenant.

---

Reviewed and curated with the help of AI.

