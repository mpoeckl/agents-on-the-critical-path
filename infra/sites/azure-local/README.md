# Site adapter: Azure Local

Bicep that creates the infrastructure of a local-zone site on an existing Azure Local instance and fills the site contract ([site adapters](../../../docs/13-deployment-and-operations.md#site-adapters-for-the-local-zone)). Planned for the implementation phase:

- the AKS workload cluster on the instance's custom location and logical network, with system, application and GPU node pools, without workload identity (default);
- the Azure Local VM for SQL Server 2025, enabled by Azure Arc;
- optionally, Azure Local VMs with GPU passthrough for the vLLM fallback profile;
- references to the operator's proxy, DNS, the registry mirror and the Arc gateway of the instance;
- the site contract output for the shared cluster configuration in [`local-zone/`](../../local-zone/README.md).

The adapter builds on Microsoft's [Bicep templates for AKS on Azure Local](https://learn.microsoft.com/en-us/azure/aks-hybrid-edge/local/create-clusters-bicep) and the [Azure Verified Modules for Azure Local resources](https://github.com/Azure/bicep-registry-modules/blob/main/avm/res/azure-stack-hci/virtual-machine-instance/README.md), with the API and module versions pinned in the platform bill of materials. It is built and linted on every change and deployed on nested Azure Local per release (Tier B); it is not deployed in continuous integration ([ADR-0016](../../../docs/adr/ADR-0016-site-adapters.md)).

---

Reviewed and curated with the help of AI.
