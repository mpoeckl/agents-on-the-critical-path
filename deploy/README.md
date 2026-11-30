# Deployment manifests

Kubernetes manifests and GitOps configuration for the local zone. Planned for the implementation phase ([deployment and operations](../docs/13-deployment-and-operations.md)).

| Folder | Content |
| --- | --- |
| `base/` | Kustomize base: one namespace per deployment unit, service accounts, network policies (deny by default), resource quotas, the OpenTelemetry collector |
| `overlays/test-site/` | Configuration of the Tier A test site: CPU model endpoint, SQL Server container, sample connector |
| `overlays/pre-production/` | Pre-production on Azure Local: no action identity, replay mode |
| `overlays/production/` | Production on Azure Local: Foundry Local or vLLM model endpoints, SQL Server on Azure Local VMs |
| `flux/` | Flux sources and kustomizations that the local cluster pulls |

Overlays differ in configuration only; the base is the same in every environment.

---

Reviewed and curated with the help of AI.

