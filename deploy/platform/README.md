# Platform source

The platform source is the cluster-scoped authority for local-zone namespaces,
service accounts, roles, network policies, quotas and certificate issuers. The
cluster configuration applies the two roots in order:

1. `infrastructure/` creates the shared namespaces and identities and installs
   cert-manager with its custom resource definitions.
2. `policies/` applies network policies and the site-provided `local-ca`
   `ClusterIssuer`. It depends on the cert-manager custom resource definitions.

The `sites/cloud/` and `sites/azure-local/` overlays each provide an
`infrastructure/` and a `policies/` root. Apply the matching infrastructure
overlay before its policies overlay. The shared roots are identical at every
site.

## Namespaces and identities

The shared namespaces are `decision-service`, `workflow-host`, `tool-gateway`,
`connector-host`, `action-executor`, `boundary-gateway` and
`evaluation-runner`. Each has matching `critical-path/unit` and
`app.kubernetes.io/part-of: critical-path` labels, restricted pod security
admission, a same-named service account with automatic token mounting disabled,
a resource quota, and default-deny network policies. The `cert-manager`
namespace uses baseline pod security admission.

The cloud overlay adds `local-data`, `model-serving`, `tier-a-tests` and
`release-check`, each with restricted pod security admission, the same labels,
a quota and default-deny network policies. It adds service accounts
`provisioning`, `model-proxy` and `tier-a-tests` in their corresponding
namespaces. Only `decision-service`, `tool-gateway` and `connector-host`
receive the `system:auth-delegator` ClusterRoleBinding in the shared source;
the cloud model proxy receives its own binding.

The cloud `model-serving` Role `model-caller` allows `get` on
`services/proxy` only for `model-reasoning` and `model-embedding`. It is bound
to `workflow-host`, `tool-gateway`, `evaluation-runner` and `tier-a-tests`.
Service pods do not mount the Kubernetes API token by default. Workload
manifests project only the audience-bound tokens of services they call, as
required by [section 9.2](../../docs/09-security.md#92-identities).

## Network flows

Every application namespace denies ingress and egress by default and allows
DNS to `kube-dns` on UDP and TCP 53. Service traffic uses TCP 8443; database
traffic uses TCP 1433. Every listed flow has matching egress and ingress
rules.

| Source | Destination | Port | Permission matrix row |
| --- | --- | --- | --- |
| `workflow-host` | `tool-gateway`, `decision-service`, `connector-host`, `model-serving` | 8443 | `workflow-host` |
| `tool-gateway` | `connector-host`, `decision-service`, `model-serving` | 8443 | `tool-gateway` |
| `decision-service` | `connector-host`, `tool-gateway` | 8443 | `decision-service` |
| `evaluation-runner` | `tool-gateway`, `decision-service`, `model-serving` | 8443 | `evaluation-runner` |
| Each of the seven shared units with a database login | `local-data` (cloud site) | 1433 | Respective unit |
| `tier-a-tests` | All seven shared unit namespaces and `model-serving` (cloud site) | 8443 | Tier A checks |
| `tier-a-tests` | `local-data` (cloud site) | 1433 | Tier A checks |
| `local-data` | `local-data` (cloud site) | 1433 | SQL Server provisioning job |
| `boundary-gateway` | `${SITE_PRIVATE_ENDPOINT_PREFIX}` | 5671, 443 | `boundary-gateway` |
| `boundary-gateway` | Public addresses outside private IPv4 ranges | 443 | `boundary-gateway` |
| `decision-service`, `tool-gateway`, `connector-host`, and cloud `model-serving` | `${SITE_API_SERVER_PREFIX}` | 6443 | TokenReview, section 9.2 |

`decision-service` also accepts TCP 8443 ingress from `istio-ingress`, installed
by the following platform package. The boundary gateway's public HTTPS rule
supports the Microsoft Entra ID token endpoint. The open-source network policy
engine does not support FQDN rules; the site firewall and egress path remain
responsible for restricting destinations, as described in
[section 9.4](../../docs/09-security.md#94-network-security).

The site that provides model serving adds its namespace and matching ingress
policy; in this source that is the cloud overlay. The cloud overlay also
supplies the `local-data` and Tier A flows, including TCP 1433 from the
provisioning job in `local-data` to SQL Server in the same namespace. Azure
Local's database and model endpoints are outside Kubernetes and are handled by
the site network. The permission matrix is in
[section 9.3](../../docs/09-security.md#93-permission-matrix).

The cloud `local-data` quota is 1 CPU request, 4Gi memory requests, 6Gi memory
limits and 10 pods. The `model-serving` quota is 6 CPU requests, 16Gi memory
requests, 16Gi memory limits and 10 pods.

## Site contract and certificates

Flux post-build substitution supplies only `${SITE_REGISTRY}`,
`${SITE_PRIVATE_ENDPOINT_PREFIX}`, `${SITE_API_SERVER_PREFIX}` and
`${SITE_OPERATOR_NETWORK_PREFIX}`. The
private endpoint and API server values are CIDR prefixes. No site-specific
values are committed in the manifests.

Every site provides the `registry-pull` credential in `flux-system` and a
`local-ca` ClusterIssuer. The cert-manager chart is pulled from the site's
registry mirror and pinned by OCI digest; its controller, cainjector, webhook,
startup API check and ACME solver images are also mirrored and digest-pinned.
Prometheus objects are disabled and its pods use restricted security contexts.

The cloud overlay creates an ECDSA P-256 self-signed root certificate in
`cert-manager` and a CA `local-ca` issuer backed by that root. The
`azure-local` overlay expects the operator's PKI to provide the `operator-ca`
secret for its CA `local-ca` issuer.

---

Reviewed and curated with the help of AI.
