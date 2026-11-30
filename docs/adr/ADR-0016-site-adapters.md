# ADR-0016: One deployment model with site adapters for the local zone

| Item | Value |
| --- | --- |
| Status | Proposed |
| Date | 30 November 2026 |
| Principles | P10, P11, P12 |

## Context

The local zone runs on Azure Local, which cannot run in Azure in a supported configuration ([test environment](../12-test-environment.md#121-can-azure-local-run-in-azure)). Continuous integration needs a local-zone site in Azure, and adopters often want to develop the local zone in Azure before Azure Local is available. If the cloud site and Azure Local are deployed by separate code, the two drift apart, and the code that deploys production is tested least.

## Decision

- The deployment of the local zone has four layers:

| Layer | Content | Same on every site |
| --- | --- | --- |
| Workloads | Kustomize base and overlays, pulled by Flux | Yes; site values come from the site contract |
| Cluster configuration | Arc cluster extensions, the Flux configurations and policy assignments | Yes; one module for every site, because AKS on Azure Local and K3s connected to Azure Arc are both Arc-connected clusters |
| Platform services | SQL Server 2025 and model serving | Same interfaces; set up per site |
| Infrastructure | Cluster, virtual machines and networks | No; one site adapter per site type |

- A **site contract** lists what every site provides to the upper layers: the Arc-connected cluster, node pool labels, storage, ingress and load-balancer classes, the SQL Server endpoint, the model endpoints, the registry for the release and images, egress and DNS settings, and the identity mode ([deployment and operations](../13-deployment-and-operations.md#site-adapters-for-the-local-zone)).
- Two **site adapters** produce the contract:
  - `azure-local`: AKS on Azure Local on a custom location with logical networks, and Azure Local VMs for SQL Server, built on Microsoft's Bicep templates for AKS on Azure Local and the Azure Verified Modules for Azure Local resources;
  - `cloud`: an isolated virtual network with K3s on Azure virtual machines connected to Azure Arc, with the profiles `lean`, `fidelity` and `gpu`. It serves the Tier A test site and adopters who develop in Azure.
- **Azure Local first.** The shared layers use only capabilities that are generally available on AKS on Azure Local. A capability that exists only in Azure, or is still in preview on Azure Local, stays in a site adapter behind a switch with a generally available fallback. The deployment guidance keeps a capability matrix, and a pipeline check refuses shared manifests that use a capability outside it.
- **Validation.** Every change builds and lints both adapters and deploys the `cloud` adapter (Tier A). The `azure-local` adapter is deployed on nested Azure Local per release, at least monthly (Tier B) and on validated hardware before production (Tier C). An assumptions register records what the cloud cannot prove, with its source and the tier that proves it.

## Consequences

- Workloads and cluster configuration are written once; a cloud site and Azure Local differ only in the site adapter and its parameter file.
- The `azure-local` adapter is not deployed on every change. Between Tier B runs, its correctness rests on Microsoft's templates, the API and module versions pinned in the platform bill of materials, and the assumptions register.
- Adopters can develop and test in Azure before Azure Local is available, with the same deployment code.
- Capabilities that Azure offers but AKS on Azure Local does not, for example managed add-ons of AKS, are not used by the shared layers.

## Alternatives considered

| Alternative | Reason not selected |
| --- | --- |
| AKS in Azure as the cloud cluster | Convenient, but a different resource type and add-on model, so the cluster configuration would fork; possible later as an additional adapter |
| Separate deployment code per environment | The tested code and the code that deploys Azure Local drift apart |
| Nested Azure Local for every change | Several hours per deployment, no GPU and no support; kept for periodic validation (Tier B) |

---

Reviewed and curated with the help of AI.
