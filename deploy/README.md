# Deployment manifests

Kubernetes manifests and GitOps configuration for the local zone. Planned for the implementation phase ([deployment and operations](../docs/13-deployment-and-operations.md)).

| Folder | Content |
| --- | --- |
| `platform/` | Platform source: one namespace per deployment unit, service accounts, roles, network policies (deny by default), resource quotas, admission policies and their trust roots, the OpenTelemetry collector |
| `base/` | Kustomize base of the deployment units, applied by namespace-scoped Flux configurations, one per deployment unit |
| `overlays/cloud/` | Cloud site for Tier A and for development: CPU model endpoint, sample connector |
| `overlays/pre-production/` | Pre-production on Azure Local: no action identity, replay mode |
| `overlays/production/` | Production on Azure Local: Foundry Local model endpoints, SQL Server on Azure Local VMs; the vLLM fallback profile where it is adopted |
| `flux/` | Flux sources and kustomizations that the local cluster pulls |

Overlays differ in configuration only; `platform/` and `base/` are the same in every environment. Site values (storage and ingress classes, SQL Server and model endpoints, `registry`, proxy) come from the site contract through Flux post-build substitution ([site adapters](../docs/13-deployment-and-operations.md#site-adapters-for-the-local-zone)).

---

Reviewed and curated with the help of AI.
