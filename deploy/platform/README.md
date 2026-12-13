# Platform source

The platform source is the cluster-scoped authority for local-zone namespaces,
service accounts, roles, network policies, quotas and certificate issuers. The
cluster configuration applies the three roots in order:

1. `infrastructure/` creates the shared namespaces and identities and installs
   cert-manager, Kyverno, Gateway API and Istio with their custom resource
   definitions.
2. `policies/` applies network policies, admission policies, ingress resources
   and the site-provided `local-ca` `ClusterIssuer`. It depends on the custom
   resource definitions from `infrastructure/`.
3. `egress/` selects `egress/proxy` or `egress/direct` from the site contract
   after `policies/`. The direct root is empty; the proxy root permits the
   relevant workloads to reach the site's proxy address range and port.

The `sites/cloud/`, `sites/azure-local/` and `sites/azure-local-test/`
overlays each provide infrastructure, policies and direct and proxy egress
roots. They use the shared bases with site-specific additions. The signed
platform artefact contains all three rendered layouts:

| Site | Artefact prefix | Purpose |
| --- | --- | --- |
| Cloud | `.` | Cloud site and Tier A |
| Azure Local | `./azure-local` | Production Azure Local sites |
| Azure Local test | `./azure-local-test` | Tier B only |

Under each prefix, the paths are `infrastructure`, `policies`, `egress/direct`
and `egress/proxy`. The cluster configuration applies them in that order,
selecting the egress path from the site contract. The direct path is an empty
Kustomization. The `components/tier-a-tests/` components supply the test
namespace, service account, quota, image annotation and test network rules
to the cloud and Azure Local test overlays, not to production Azure Local.
The Azure Local test overlay also supplies the namespace, identity, quota,
permissions and network policies for the CPU model release used by Tier B.
It does not install the GPU device plugin.

## Namespaces and identities

The shared namespaces are `decision-service`, `workflow-host`, `tool-gateway`,
`connector-host`, `action-executor`, `boundary-gateway` and
`evaluation-runner`. The `telemetry-collector` namespace is shared by the
units and approves only `thirdparty/opentelemetry-collector-contrib` through
its `critical-path/images` annotation. Application namespaces have matching
`critical-path/unit` and
`app.kubernetes.io/part-of: critical-path` labels, restricted pod security
admission, a same-named service account with automatic token mounting disabled,
a resource quota, and default-deny network policies. The `cert-manager`
namespace uses baseline pod security admission. The platform namespaces
`kyverno`, `istio-system` and `istio-ingress` use baseline pod security
admission and do not carry the `critical-path/unit` label, so application
admission policies do not match them.

The cloud overlay adds `local-data`, `model-serving`, `tier-a-tests` and
`release-check`, each with restricted pod security admission, the same labels,
a quota and default-deny network policies. It adds service accounts
`provisioning`, `model-proxy` and `tier-a-tests` in their corresponding
namespaces. Only `decision-service`, `tool-gateway` and `connector-host`
receive the `system:auth-delegator` ClusterRoleBinding in the shared source;
the cloud model proxy receives its own binding.
The Azure Local test overlay reuses the cloud model proxy binding and the
`model-caller` Role and RoleBinding, and admits only the CPU model and proxy
images in its model-serving namespace.

The cloud `model-serving` Role `model-caller` allows `get` and `create` on
`services/proxy` only for `model-reasoning` and `model-embedding`: the
authenticating proxy of the model services derives the verb from the HTTP
method (`GET` is `get`, `POST` is `create`), and model calls use `POST`. It is
bound to `workflow-host`, `tool-gateway`, `evaluation-runner` and `tier-a-tests`.
Service pods do not mount the Kubernetes API token by default. Workload
manifests project only the audience-bound tokens of services they call, as
required by [section 9.2](../../docs/09-security.md#92-identities). Model
clients use the common `foundry-local` audience on every site; the cloud
proxies accept only that audience.

## Network flows

Every application namespace denies ingress and egress by default and allows
DNS to `kube-dns` on UDP and TCP 53. Service traffic uses TCP 8443; database
traffic uses TCP 1433. Intra-cluster service flows have matching egress and
ingress rules.

| Source | Destination | Port | Permission matrix row |
| --- | --- | --- | --- |
| `workflow-host` | `tool-gateway`, `decision-service`, `connector-host`, `model-serving` | 8443 | `workflow-host` |
| `tool-gateway` | `connector-host`, `decision-service`, `model-serving` | 8443 | `tool-gateway` |
| `decision-service` | `connector-host`, `tool-gateway` | 8443 | `decision-service` |
| `evaluation-runner` | `tool-gateway`, `decision-service`, `model-serving` | 8443 | `evaluation-runner` |
| Six HTTP service units | `telemetry-collector` | 4318 | OpenTelemetry export |
| Critical Path application namespaces | `telemetry-collector` | 4318 | OTLP receiver ingress |
| `telemetry-collector` | `${SITE_PRIVATE_ENDPOINT_PREFIX}` and public addresses outside private IPv4 ranges | 443 | Azure Monitor and Microsoft Entra ID |
| Each of the seven shared units with a database login | `local-data` (cloud site) | 1433 | Respective unit |
| `tier-a-tests` | All seven shared unit namespaces and test `model-serving` | 8443 | Test checks |
| `tier-a-tests` | `local-data` (cloud site) | 1433 | Tier A checks |
| `tier-a-tests` | `${SITE_SQL_SERVER_PREFIX}` | 1433 | Test checks against external SQL Server |
| Test committer provisioning job in `local-data` (Azure Local test layout) | `${SITE_SQL_SERVER_PREFIX}` | 1433 | Test committer login |
| `local-data` | `local-data` (cloud site) | 1433 | SQL Server provisioning job |
| Cloud units, provisioning job and `tier-a-tests` | `${SITE_SQL_SERVER_PREFIX}` | 1433 | External SQL Server |
| `boundary-gateway` | `${SITE_PRIVATE_ENDPOINT_PREFIX}` | 5671, 443 | `boundary-gateway` |
| `boundary-gateway` | Public addresses outside private IPv4 ranges | 443 | `boundary-gateway` |
| Cloud `model-fetch` job | Public addresses outside private, shared, and link-local ranges | 443 | Fetch pinned model files |
| `boundary-gateway` and cloud `model-fetch` | `${SITE_EGRESS_PROXY_PREFIX}` | `${SITE_EGRESS_PROXY_PORT}` | Explicit proxy in proxy mode |
| `telemetry-collector` | `${SITE_EGRESS_PROXY_PREFIX}` | `${SITE_EGRESS_PROXY_PORT}` | Azure Monitor through the explicit proxy in proxy mode |
| `decision-service`, `tool-gateway`, `connector-host`, and cloud `model-serving` | `${SITE_API_SERVER_PREFIX}` | 6443 | TokenReview, section 9.2 |
| Each of the seven application units | `${SITE_SQL_SERVER_PREFIX}` (Azure Local site) | 1433 | Respective unit |
| Azure Local provisioning job in `local-data` | `${SITE_SQL_SERVER_PREFIX}` | 1433 | SQL Server provisioning |
| Azure Local `workflow-host`, `tool-gateway` and `evaluation-runner` | `${SITE_MODEL_SERVING_NAMESPACE}` | 443 | Model inference |

`decision-service` also accepts TCP 8443 ingress from `istio-ingress`, installed
by the following platform package. The boundary gateway's public HTTPS rule
supports the Microsoft Entra ID token endpoint. The open-source network policy
engine does not support FQDN rules; the site firewall and egress path remain
responsible for restricting destinations, as described in
[section 9.4](../../docs/09-security.md#94-network-security).

The cloud overlay supplies the `local-data` and test flows, including TCP
1433 from the provisioning job to SQL Server in the same namespace or the
site SQL range. Azure Local's site policies instead target its SQL Server VM
prefix and the operator-installed model-serving namespace. Those additions
allow only TCP 1433 to the SQL prefix and TCP 443 to the model namespace; the
optional vLLM fallback requires an adopter-specific address-range rule. The
Azure Local test overlay also permits test traffic and the test committer
provisioning job to reach the SQL prefix, and uses the in-cluster CPU model on
TCP 8443. The permission matrix is in
[section 9.3](../../docs/09-security.md#93-permission-matrix).

The cloud and Azure Local test model-serving namespaces grant the `model-fetch`
job TCP 443 egress to public addresses and, in proxy mode, TCP to the proxy
range and port.
The public policy excludes private IPv4, shared address, link-local and Azure
platform addresses. The two vLLM pods retain only DNS and
Kubernetes API egress for TokenReview and SubjectAccessReview.

The cloud `local-data` quota is 1 CPU request, 4Gi memory requests, 6Gi memory
limits and 10 pods. The `model-serving` quota is 6 CPU requests, 16Gi memory
requests, 18Gi memory limits and 10 pods, which hold the model servers, their
proxies and the fetch job at the same time.

## Site contract and certificates

Flux post-build substitution supplies `${SITE_REGISTRY}`,
`${SITE_PRIVATE_ENDPOINT_PREFIX}`, `${SITE_API_SERVER_PREFIX}`,
`${SITE_GATEWAY_CLASS}`, `${SITE_LOAD_BALANCER_CLASS}` and
`${SITE_OPERATOR_NETWORK_PREFIX}`, `${SITE_SQL_SERVER_PREFIX}` and
`${SITE_MODEL_SERVING_NAMESPACE}`. The private endpoint, API server, operator
network and SQL Server values are CIDR prefixes or namespace names as
appropriate. The API server prefix must contain the addresses that the
`kubernetes` Service translates to, because network policies match the
translated address: the node subnet on the cloud site and the logical network
on Azure Local, whose control plane nodes take their addresses from the IP
pool rather than the control plane IP. No site-specific values are committed
in the shared manifests.

Every site provides the `registry-pull` credential in `flux-system`, in the
platform namespaces `cert-manager`, `kyverno`, `istio-system` and
`istio-ingress`, and in each application namespace, and a `local-ca`
ClusterIssuer. The cert-manager, Kyverno and Istio Helm releases reference the
credential for their images, as the workloads do, so that no site depends on
registry credentials configured on its nodes; AKS on Azure Local does not
configure any. The cert-manager and istiod charts attach their pull secret value
to service accounts only, which pods created before the secret existed never
receive, so their releases also add the secret to the Deployment pod templates
with a post-renderer patch. The Kyverno signature check also reads the signatures from the
site registry with it. The cert-manager chart is pulled from the site's
registry mirror and pinned by OCI digest; its controller, cainjector, webhook,
startup API check and ACME solver images are also mirrored and digest-pinned.
Prometheus objects are disabled and its pods use restricted security contexts.

The cloud overlay creates an ECDSA P-256 self-signed root certificate in
`cert-manager` and a CA `local-ca` issuer backed by that root. The
`azure-local` overlay expects the operator's PKI to provide the `operator-ca`
secret for its CA `local-ca` issuer.

## Admission

The four Kyverno CEL policies implement section 9.7 of the security
architecture. The `ImageValidatingPolicy` `verify-release-images` requires a
cosign signature and digest for images in the site registry. The
`ValidatingPolicy` `restrict-unit-images` also requires
each image repository to match the namespace's `critical-path/unit` label or
the comma-separated `critical-path/images` annotation. The cloud `local-data`
and `model-serving` namespaces declare their approved SQL Server and model
server repositories in that annotation, mirrored like every third-party image
under `thirdparty/`; `local-data` also admits the `decision-service` image,
which runs its database provisioning job (every service image carries the
migrations). The `ValidatingPolicy` `restrict-pod-privileges` requires
`automountServiceAccountToken: false` and refuses privileged containers, host
namespaces and `hostPath` volumes. The `ValidatingPolicy`
`protect-platform-objects` refuses changes
to roles, role bindings, network policies, quotas and limit ranges by workload
identities.

The `release-trust-root` ConfigMap is generated without a name suffix from
`policies/admission/release-public-key.pem`, and kustomize renders its key into
the image policy. The checked-in key is a test placeholder with no matching
release signing key. The platform artefact build replaces it with the
environment's release public key before rendering, so the trust root is
included in the signed platform source without a runtime read. The image
policy uses the `registry-pull` Secret in the `kyverno` namespace. Cloud first
boot creates it; on Azure Local the operator must provide it there.
Policy webhook failures are set to `Fail` for application namespaces. The
image verification webhook timeout is 30 seconds to allow two registry reads
for an image and its signature.

The three pod policies also generate rules for the pod templates of
Deployments, DaemonSets, ReplicaSets, StatefulSets, Jobs and CronJobs. The
pod policies also match updates to the ephemeral containers subresource.
The protected-object policy applies only to its listed resources, not pod
controllers.

The release image policy verifies signatures made with a static public key.
Its `ctlog.insecureIgnoreTlog` and `ctlog.insecureIgnoreSCT` settings allow signatures that
were not uploaded to public transparency logs. These Kyverno settings are
documented in its
[ImageValidatingPolicy reference](https://kyverno.io/docs/policy-types/image-validating-policy/).
The static-key Flux verification of the platform and workload OCI sources does
not use Rekor or CT logs; see the
[Flux OCIRepository verification reference](https://fluxcd.io/flux/components/source/ocirepositories/#verification).

With Flux multi-tenancy enforcement enabled, the Flux extension applies each
Kustomization by impersonating the `flux-applier` service account in the Flux
configuration's namespace, as described in [Microsoft's Flux multi-tenancy
documentation](https://learn.microsoft.com/en-us/azure/azure-arc/kubernetes/conceptual-gitops-flux2).
The cluster-scoped `platform` configuration is in `flux-system`, so
`protect-platform-objects` allows
`system:serviceaccount:flux-system:flux-applier` to manage protected objects.
Workload releases use the `flux-applier` service account in their own
namespace. The policy also permits the other service accounts in
`flux-system`, where the controllers of the Flux extension create the
`flux-applier` service account and its role binding in the namespace of each
namespace-scoped configuration when that configuration is created, and the
service accounts in `kube-system`, which run the Kubernetes system
controllers. A workload release never applies under these identities. Platform
components with broader permissions stay in platform namespaces, which are
excluded from the application policies.

The same enforcement refuses a reference to a source in another namespace.
The Helm releases of cert-manager, Kyverno, the Gateway API and Istio are
therefore in `flux-system`, next to their chart sources, and install into
their own namespaces through `targetNamespace`, with the release record in
that namespace (`storageNamespace`) and a fixed `releaseName`. Each chart
source selects the Helm chart layer of its OCI artefact (`layerSelector` with
`operation: copy`), as the
[Flux chart reference](https://fluxcd.io/flux/components/helm/helmreleases/#chart-reference)
describes.

Each release waits up to ten minutes for its resources (`timeout`) and retries a
failed install or upgrade three times (`remediation.retries`); Flux removes a
failed install and rolls back a failed upgrade before each new attempt. With
positive retries, Flux also rolls back the last failed upgrade, but does not
remove the last failed install unless `install.remediation.remediateLastFailure`
is set to `true`, as the
[Flux remediation documentation](https://fluxcd.io/flux/components/helm/helmreleases/#install-remediation)
describes. Without retries, a release whose components start too slowly once,
for example while an edge site pulls their images or while a release that it
depends on restarts, stays failed until its specification changes, and every
Kustomization that checks its health stops with it.

## Ingress

Istio implements the Gateway API. The shared `decision-api` Gateway has one
HTTPS listener on port 8443, using a certificate issued by the site-provided
`local-ca` issuer. Its only HTTPRoute forwards the Decision API paths to the
`decision-service` Service on port 8443. A `ReferenceGrant` in
`decision-service` permits this cross-namespace backend reference. The
`DestinationRule` in `istio-ingress` originates TLS to the backend and trusts
the CA certificate in the `decision-api-tls` Secret. It is used instead of
`BackendTLSPolicy` because Istio 1.32.1 gates its Gateway API support behind an
alpha feature flag.

The shared manifests use `${SITE_OPERATOR_NETWORK_PREFIX}` from the site
contract for the load balancer source range and the ingress NetworkPolicy.
The gateway Service uses `externalTrafficPolicy: Local` to preserve the client
address required by `loadBalancerSourceRanges` and the NetworkPolicy's `ipBlock`
rule. With `Cluster`, a node without the gateway pod can forward the connection
with source NAT, so the pod sees another source address and the policy drops it.
With `Local`, MetalLB in L2 mode announces the address only from a node with a
ready gateway endpoint.
The Azure Local infrastructure overlay sets `${SITE_LOAD_BALANCER_CLASS}`;
the cloud site uses its default load balancer.
The ingress NetworkPolicy permits DNS, Decision API traffic on 8443 and Istio
xDS traffic to `istio-system` on 15012. The xDS flow is required for Istio to
configure the gateway and is the only control-plane egress exception.

---

Reviewed and curated with the help of AI.
