# Deployment manifests

Kubernetes manifests and GitOps configuration for the local zone. Planned for the implementation phase ([deployment and operations](../docs/13-deployment-and-operations.md)).

| Folder | Content |
| --- | --- |
| `platform/` | Platform source: namespaces, service accounts, roles, network policies (deny by default), resource quotas and certificate issuers |
| `base/` | Kustomize base of the deployment units, applied by namespace-scoped Flux configurations, one per deployment unit |
| `overlays/cloud/` | Cloud site for Tier A and for development: CPU model endpoint, sample connector |
| `overlays/pre-production/` | Pre-production on Azure Local: no action identity, replay mode |
| `overlays/production/` | Production on Azure Local: Foundry Local model endpoints, SQL Server on Azure Local VMs; the vLLM fallback profile where it is adopted |
| `flux/` | Flux sources and kustomizations that the local cluster pulls |

Overlays differ in configuration only; `platform/` and `base/` are the same in every environment. Site values (storage and ingress classes, SQL Server and model endpoints, `registry`, proxy) come from the site contract through Flux post-build substitution ([site adapters](../docs/13-deployment-and-operations.md#site-adapters-for-the-local-zone)).

## Platform source

The cluster-scoped platform source lives in `platform/`. Its
`infrastructure/` root installs cert-manager and its custom resource
definitions and establishes namespaces, service accounts, roles and quotas.
Apply the matching `policies/` root afterwards; it provides default-deny
network policies, the documented permitted flows and the site's `local-ca`
issuer. The cloud and Azure Local site overlays follow the same order. See
[`platform/README.md`](platform/README.md) for the namespace, identity, network
and certificate contract.

## Inner loop

`inner-loop/compose.yaml` runs SQL Server 2025 and the Service Bus emulator for
Tier 0. Both bind to localhost; the emulator uses the SQL Server container as
its backend. `servicebus-config.json` configures `l2c-inner-loop-check` for
basic checks, `l2c-partner-request` and `c2l-partner-report` with sessions for
ordered partner messages, and `l2c-notification-request` and
`c2l-candidate-event` without sessions. The four new queues use duplicate
detection, bounded delivery and lock settings, a one-hour time to live, and
dead-lettering for expired messages.

The emulator caps the duplicate-detection window at five minutes and the
default time to live at one hour, so the new queues use those limits. It also
has one namespace and no Microsoft Entra ID, so it cannot verify the per-queue
sender and receiver rights. Those rights are tested on the test site.

Run `bash scripts/inner-loop.sh up` to create the ignored `.env` file and wait
for both services. The generated SQL password is retained there between runs;
keep the file private. `bash scripts/inner-loop.sh down` removes the containers
and volumes, but retains `.env`. The emulator connection string is the static
development-only value from the [emulator guide](https://learn.microsoft.com/en-us/azure/service-bus-messaging/test-locally-with-service-bus-emulator).

---

Reviewed and curated with the help of AI.
