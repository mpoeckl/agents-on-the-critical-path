# ADR-0013: Workload authentication in the local zone

| Item | Value |
| --- | --- |
| Status | Proposed |
| Date | 30 November 2026 |
| Principles | P09, P13 |

## Context

Workloads in the local zone call each other, the local model endpoints, the database and, through the boundary gateway, Azure Service Bus. If every call depended on Microsoft Entra ID or the Azure management plane, a loss of connectivity would stop the local zone even though its data and models are local.

## Decision

- **Calls inside the local zone** use Kubernetes service account tokens with a specific audience. By default, the receiving service validates them through the TokenReview API of its cluster and allows each service account only the operations of the permission matrix. Foundry Local validates its tokens itself once inference authentication is enabled, which the reference requires.
- **Database access** uses a dedicated login per deployment unit with least privilege; credentials and certificates come from the operator's PKI and secret store, not from Azure.
- **The boundary gateway** is the only application workload of the local zone that authenticates to Azure. Its baseline credential is a Microsoft Entra application with a certificate from the operator's PKI. Workload identity federation for AKS enabled by Azure Arc is preview at the time of writing and can be enabled only when a cluster is created. By default, it is therefore not enabled at cluster creation on AKS on Azure Local, and the gateway keeps the certificate credential; new clusters adopt workload identity once it is generally available.
- **Platform components** reach Azure with their own identities: the Arc agents and cluster extensions, Flux with a read-only credential for the release and platform sources, and image pulls with a pull credential scoped to the release repositories. Application workloads cannot use them.
- **Secrets** of the local zone (the gateway certificate, pull credentials) are issued from the operator's PKI and secret management and mounted as Kubernetes secrets, encrypted at rest. The Azure Key Vault Secret Store extension authenticates through workload identity and is therefore not used in the local zone until workload identity is generally available there. Keys that protect local data stay in the operator's hardware security modules.
- Each deployment unit has its own identity. No identity has commit rights on a system of record.

## Consequences

- Local workloads keep running when Azure or Entra ID cannot be reached. People cannot sign in to client applications once their sessions expire, and the zone exchange pauses when the gateway's token expires. Organisations that need decisions during a longer Entra ID outage add a local identity provider that the Decision API also trusts.
- Certificate rotation for the gateway identity is an operational task until workload identity federation can be used.
- Adopting workload identity federation means new clusters, because it cannot be enabled on an existing cluster of AKS enabled by Azure Arc.
- Calls between services depend on the Kubernetes API of the local cluster for token validation, not on Azure.

## Alternatives considered

| Alternative | Reason not selected |
| --- | --- |
| Entra ID tokens for every local call | Creates a runtime dependency on Azure for local processing |
| API keys for model endpoints | A key grants access to every endpoint and must be distributed and rotated |
| Key Vault Secrets Provider extension | Retiring in October 2027 |

---

Reviewed and curated with the help of AI.
