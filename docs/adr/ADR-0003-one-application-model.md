# ADR-0003: One application model in both zones

| Item | Value |
| --- | --- |
| Status | Proposed |
| Date | 30 November 2026 |
| Principles | P10, P11 |

## Context

Building blocks such as the workflow host, the rules service and the intake can run in either zone, depending on the data they process. Data classifications change over time. Rebuilding a component for another platform is expensive and error-prone.

## Decision

- All services are Linux containers built once and used in both zones.
- The **local zone** runs them on **AKS enabled by Azure Arc** on Azure Local, deployed by GitOps (Flux).
- The **cloud zone** runs them on **Azure Container Apps** in an internal workload profiles environment without a public endpoint, with zone redundancy. Apps called by API Management accept calls from the virtual network; other apps accept calls only from the environment, or none ([Azure architecture](../08-azure-architecture.md#83-cloud-zone)).
- Configuration (endpoints, identities, model roles, feature switches) differs between the zones; code does not.
- Services depend only on portable interfaces: HTTP, AMQP, SQL, OpenTelemetry and an OpenAI-compatible model API.

## Consequences

- A building block can move between the zones by configuration and deployment, without redesign.
- Platform-specific concerns (ingress, scaling, identity binding, secrets) are handled in deployment manifests, not in code.
- Two deployment toolchains exist: Bicep and Container Apps revisions in the cloud zone; Kubernetes manifests with Flux in the local zone.

## Alternatives considered

| Alternative | Reason not selected |
| --- | --- |
| AKS in Azure for the cloud zone | Same platform in both zones, but higher operational effort for a small, partner-facing workload; remains a valid option for organisations with an AKS platform team |
| Azure Container Apps on Azure Arc in the local zone | Not supported on every Kubernetes distribution; no managed identities in connected environments; would add a second platform layer |
| Virtual machines in the local zone | No common deployment model with the cloud zone; more patching and configuration drift |

---

Reviewed and curated with the help of AI.
