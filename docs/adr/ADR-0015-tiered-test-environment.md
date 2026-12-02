# ADR-0015: Tiered test environment for the local zone

| Item | Value |
| --- | --- |
| Status | Proposed |
| Date | 30 November 2026 |
| Principles | P10, P11 |

## Context

The local zone runs on Azure Local, which requires validated physical hardware. Microsoft documents virtual (nested) deployments of Azure Local for educational and demonstration purposes only, without support, and nested deployments in Azure have no GPU. Teams still need a test environment for the local zone that can be created from code, run on demand and used in continuous integration.

## Decision

A tiered approach, described in the [test environment](../12-test-environment.md) guidance:

- **Tier 0, inner loop:** containers on a developer machine for application logic.
- **Tier A, default cloud-only test site,** deployed by the `cloud` site adapter ([ADR-0016](ADR-0016-site-adapters.md)):
  - K3s on Azure virtual machines in an isolated site virtual network, connected to Azure Arc with the same extensions and credentials as production (Flux, Azure Policy, Azure Monitor; the gateway's certificate credential where the test environment can register the gateway's application, otherwise the workload identity switch of the `cloud` adapter, with the certificate path verified only where an application is registered);
  - a SQL Server 2025 container with full-text search;
  - a small CPU model behind the same OpenAI-compatible interface, token audience and client;
  - outbound-only connectivity and private endpoints to the cloud zone.
- **Tier A+, on demand:** GPU nodes for the model-serving path.
- **Tier B, periodic:** nested Azure Local (for example Azure Arc Jumpstart LocalBox) on which the `azure-local` site adapter deploys the local zone, to validate the AKS enabled by Azure Arc lifecycle, the adapter and the platform integration.
- **Tier C, pilot:** validated Azure Local hardware for performance, GPU, availability and disconnected operation.

## Consequences

- Continuous integration tests the workload contract (Kubernetes, Arc extensions, OpenAI-compatible endpoint, SQL, Service Bus over private endpoints, outbound-only networking) at low cost.
- Platform-specific behaviour of Azure Local is validated less often and outside continuous integration.
- Deployment manifests use one base with overlays; overlays may differ only in configuration, and site values come from the site contract.

## Alternatives considered

| Alternative | Reason not selected |
| --- | --- |
| Azure Container Apps as the local-zone stand-in | No Kubernetes API and no Arc extension contract; low fidelity |
| Nested Azure Local as the only test environment | Several hours to deploy, no GPU, unsupported and not suitable for continuous integration |
| Physical Azure Local only | No on-demand environments for every change |

---

Reviewed and curated with the help of AI.
