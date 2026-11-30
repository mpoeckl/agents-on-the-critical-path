# ADR-0013: Workload authentication in the local zone

| Item | Value |
| --- | --- |
| Status | Proposed |
| Date | 30 November 2026 |
| Principles | P09, P13 |

## Context

Workloads in the local zone call each other, the local model endpoints, the database and, through the boundary gateway, Azure Service Bus. If every call depended on Microsoft Entra ID or the Azure management plane, a loss of connectivity would stop the local zone even though its data and models are local.

## Decision

- **Calls inside the local zone** use Kubernetes service account tokens with a specific audience, validated by the receiving service. Foundry Local supports service account token authentication for its endpoints.
- **Database access** uses a dedicated login per deployment unit with least privilege; credentials and certificates come from the operator's PKI and secret store, not from Azure.
- **The boundary gateway** is the only local workload that authenticates to Azure. Its baseline credential is a Microsoft Entra application with a certificate from the operator's PKI. Workload identity federation for AKS enabled by Azure Arc replaces the certificate once it is generally available on Azure Local; at the time of writing it is preview and must be enabled when a cluster is created.
- Secrets that protect cloud resources may be held in Azure Key Vault and synchronised by the Azure Key Vault Secret Store extension. Keys that protect local data stay in the operator's hardware security modules.
- Each deployment unit has its own identity. No identity has commit rights on a system of record.

## Consequences

- The local zone keeps running when Azure or Entra ID cannot be reached; only the zone exchange pauses when the gateway's token expires.
- Certificate rotation for the gateway identity is an operational task until workload identity federation can be used.
- Cluster creation must decide whether to enable workload identity, because it cannot be enabled later on AKS enabled by Azure Arc.

## Alternatives considered

| Alternative | Reason not selected |
| --- | --- |
| Entra ID tokens for every local call | Creates a runtime dependency on Azure for local processing |
| API keys for model endpoints | A key grants access to every endpoint and must be distributed and rotated |
| Key Vault Secrets Provider extension | Retiring in October 2027 |

---

Reviewed and curated with the help of AI.
