# Local zone infrastructure

`main.bicep` is the shared cluster configuration for every local-zone site. It
targets the resource group that contains the existing Arc-connected cluster and
creates the Flux, Azure Policy and Azure Monitor extensions, signed Flux
configurations, the approved-registry policy assignment, and the Container
Insights data collection rule. It creates no cluster and performs no
deployment by itself. The site adapters deploy it as a module.

## Site contract

`contract.bicep` exports the types `nodeLabel`, `egressSettings`,
`artefactReference` and `siteContract`, plus `siteVariables`. Every string is
non-empty unless the contract explicitly allows an empty value. The site
adapter supplies the contract values; manifests receive them only through
Flux post-build substitution. Flux substitutes the YAML text that Kustomize
renders, and Kustomize does not keep quotes around a value, so a value that
YAML reads as a boolean, a number or empty would change its type. Manifests
therefore write such values with the `SITE_QUOTE` variable, a double quote, on
both sides, for example
`${SITE_NODE_POOL_LABELS_APP_KEY}: ${SITE_QUOTE}${SITE_NODE_POOL_LABELS_APP_VALUE}${SITE_QUOTE}`,
as the [Flux documentation](https://fluxcd.io/flux/components/kustomize/kustomizations/#post-build-variable-substitution)
describes. This applies to the node pool label values and to the proxy URL and
bypass list, which are empty without a proxy; the other values always read as
strings, and the proxy port of the egress network policies must stay a number.
Shared overlays contain no site details.

| Contract field | Meaning | Flux variable |
| --- | --- | --- |
| `clusterResourceId` | Resource ID of the existing `Microsoft.Kubernetes/connectedClusters` resource. | None. No manifest needs the Azure resource ID. |
| `nodePoolLabels.system`, `.app`, `.gpu` | Each has a non-empty `key` and `value`. A node may carry more than one label, including the single node in the `lean` profile. | Each key and value maps to `SITE_NODE_POOL_LABELS_<POOL>_KEY` and `SITE_NODE_POOL_LABELS_<POOL>_VALUE`. |
| `storageClass` | Kubernetes storage class. | `SITE_STORAGE_CLASS` |
| `gatewayClass` | Kubernetes Gateway API class. | `SITE_GATEWAY_CLASS` |
| `loadBalancerClass` | Load-balancer class, or empty to use the cluster default. | `SITE_LOAD_BALANCER_CLASS` |
| `sqlEndpoint` | SQL Server endpoint in ODBC `Server` form, `<host>,<port>`. | `SITE_SQL_ENDPOINT` |
| `sqlServerPrefix` | CIDR range of SQL Server instances reached outside the cluster. | `SITE_SQL_SERVER_PREFIX` |
| `sqlAuthentication` | `sql-login`, the dedicated login per deployment unit. | `SITE_SQL_AUTHENTICATION` |
| `modelServingNamespace` | Namespace of the in-cluster model service. | `SITE_MODEL_SERVING_NAMESPACE` |
| `modelEndpoints` | HTTPS OpenAI-compatible endpoints keyed by model role. The current roles are `reasoning` and `embedding`. | `SITE_MODEL_ENDPOINTS_REASONING` and `SITE_MODEL_ENDPOINTS_EMBEDDING`. |
| `registry` | Registry host, optionally with port, without a scheme. | `SITE_REGISTRY` |
| `egress.mode`, `.proxy`, `.proxyAddressPrefix`, `.noProxy` | `mode` is `direct` or `proxy`; `proxy` and the proxy address CIDR are required in proxy mode and empty in direct mode. The URL includes an explicit port. `noProxy` lists the cluster, service and site ranges, `.svc`, `.cluster.local`, private endpoint names and SQL Server endpoint. | `SITE_EGRESS_MODE`, `SITE_EGRESS_PROXY`, `SITE_EGRESS_PROXY_PREFIX`, `SITE_EGRESS_PROXY_PORT` and comma-joined `SITE_EGRESS_NO_PROXY`. |
| `dnsServers` | IPv4 addresses of the site's DNS servers. | Comma-joined `SITE_DNS_SERVERS`. |
| `privateEndpointPrefix`, `apiServerPrefix`, `operatorNetworkPrefix` | CIDR ranges for private endpoints reached by the site, the Kubernetes API server, and the operator network allowed to reach the Decision API through the ingress gateway. | `SITE_PRIVATE_ENDPOINT_PREFIX`, `SITE_API_SERVER_PREFIX` and `SITE_OPERATOR_NETWORK_PREFIX`. |
| `exchangeNamespace` | Fully qualified host name of the Service Bus namespace of the zone exchange, which the boundary gateway reaches through its private endpoint. | `SITE_EXCHANGE_NAMESPACE` |
| `identityMode` | Boundary gateway credential mode: `certificate` or `workload-identity`, the values of the boundary gateway's setting `EXCHANGE_CREDENTIAL`, so that the base manifests pass the variable through unchanged. Azure Local uses the certificate baseline; the cloud adapter can switch to workload identity for Tier A. | `SITE_IDENTITY_MODE` |
| `gatewayTenantId`, `gatewayClientId` | Deployment values for the gateway identity, which is an application in certificate mode or the run's user-assigned managed identity in workload identity mode. | `SITE_GATEWAY_TENANT_ID` and `SITE_GATEWAY_CLIENT_ID`. |

`nodeLabel` is a Kubernetes label key and value. `egressSettings` contains the
proxy mode, URL, address range and bypass list. `artefactReference` contains a non-empty tag
and an optional `sha256:` digest with 64 hexadecimal characters. When a digest
is present it takes precedence over the tag. `siteVariables` maps the site
contract to the 29 current substitution names listed above, plus `SITE_QUOTE`. The
`clusterResourceId` is intentionally omitted.

## Cluster module

The site adapter invokes `main.bicep` at resource-group scope. All parameters
are required except `dataCollectionEndpointId`, which defaults to empty,
`releasesSuspended`, which defaults to `false`, and `policyExcludedNamespaces`,
whose default is `kube-system`, `gatekeeper-system`, `azure-arc`,
`azure-extensions-usage-system` and `flux-system`.

| Parameter | Purpose |
| --- | --- |
| `site` | The site contract described above. |
| `platformRepository`, `releaseRepository` | OCI repositories in the form `oci://<registry>/releases/platform` and `oci://<registry>/releases/local-zone`. |
| `platformArtefact`, `releaseArtefact` | Signed artefact tag and optional digest. |
| `platformPublicKey`, `releasePublicKey` | Public cosign PEM keys. Each is used only for its corresponding artefact. |
| `releasesSuspended` | Defaults to `false`. When `true`, suspends reconciliation of every namespace-scoped release configuration. It never suspends the cluster-scoped `platform` configuration. |
| `applicationNamespaces` | Must include `decision-service`, `workflow-host`, `tool-gateway`, `connector-host`, `action-executor`, `boundary-gateway` and `evaluation-runner`. The cloud site also includes `model-serving`, `local-data` and `release-check`. |
| `extraNamespaceVariables` | Optional post-build variables keyed by on-demand namespace releases. The cloud site supplies `tier-a-tests` only while `/azure tier-a-test` runs; the default is empty. |
| `containerLogNamespaces` | Namespaces whose `ContainerLogV2` records are collected. An empty list collects no container logs. |
| `logAnalyticsWorkspaceId` | Resource ID of the Log Analytics workspace. |
| `dataCollectionEndpointId` | Optional resource ID of the data collection endpoint used by the cluster monitoring agent to retrieve its configuration over private link. Defaults to empty for Azure Local sites. |
| `fluxExtensionVersion`, `policyExtensionVersion`, `monitorExtensionVersion` | Pinned extension versions from the bill of materials. Minor auto-upgrade is disabled. The Azure Policy extension needs a version that the extension service supports for the cluster's distribution and Kubernetes version. An empty `policyExtensionVersion` omits the extension and the approved-registry assignment, which the extension enforces; use it only where the service supports no version, as for the Tier B test cluster, and keep the admission policies of the platform source, which still verify image signatures and the registry of every unit image. An empty `monitorExtensionVersion` lets the Azure Monitor extension follow the stable release train with minor upgrades until a site reports the published version to pin with `/azure extension-versions <run>`. |
| `tags` | Tags passed to resources that support tags. |
| `policyExcludedNamespaces` | Optional exclusions for the approved-registry assignment. |

Each extension has a system-assigned identity. On an Arc-enabled cluster, the
extension agents reach Azure only with this identity, for example the Flux
configuration agent and the Azure Policy and Azure Monitor agents. The Azure CLI
adds it by default; the template declares it.

The Azure Monitor extension authenticates its agents with this identity
(`amalogs.useAADAuth`). Its Container insights chart nevertheless creates the
agents only when the workspace ID and a key value are set. With managed identity
authentication the key is not used, so the template passes the workspace ID and
the placeholder `<not_used>` as protected settings, as the Azure CLI does when it
installs the extension; no workspace key reaches the cluster. Without these
settings the extension reports success, but no agent runs and the workspace
receives no Container insights records.

The outputs are only the names of the extensions and Flux configurations.
Public keys in `example.bicepparam` are test-only placeholders; no matching
private keys are stored in the repository.

## Flux authority and signature verification

The cluster-scoped `platform` configuration in `flux-system` applies the
platform OCI source with its own cosign public key. Its `infrastructure`
kustomization applies `./infrastructure`; `policies` applies `./policies`
after `infrastructure`. Namespace-scoped `release-<namespace>` configurations
apply `./<namespace>` with the separate workload release key. All
kustomizations prune and wait, and receive the same site substitution values.
Each kustomization retries a failed reconciliation after one minute instead of
its ten-minute sync interval, so a site becomes compliant soon after its
workloads are ready.

Each site provides the `registry-pull` secret in `flux-system`, in the
platform namespaces `cert-manager`, `kyverno`, `istio-system` and
`istio-ingress`, and in every application namespace. The module does not create or contain pull credentials.
Flux refuses to apply an artefact when its signature does not verify against
the public key assigned to that source. The configuration reports the
verification failure and keeps the last applied revision.
The configured static cosign public keys verify signatures locally and do not
require a transparency log. Flux documents this static-key behaviour in its
[OCIRepository verification reference](https://fluxcd.io/flux/components/source/ocirepositories/#verification).
The Flux extension keeps each key of `verificationConfig` in a Kubernetes
secret and expects it base64-encoded. The module takes the keys in PEM form
and encodes them. A key read back from a configuration is not in the form that
was deployed, and written back it cannot be read by Flux, which then refuses
every release of that source. The site commands that deploy the site stack
again therefore take the keys from the release of the stack's last deployment,
which comes from the build's release summary, and decode the keys of the
configurations only when the stack holds none.

For a first deployment, the operator pipeline first deploys this module with
`releasesSuspended` set to `true`. It waits until the `platform` configuration
is `Compliant`, then updates the module with `releasesSuspended` set to
`false` and waits until every configuration is `Compliant`. This prevents
workload objects from being applied before the platform has created the
namespaces, network policies, quotas and admission policies that constrain
them. Microsoft's [Flux configuration resource reference](https://learn.microsoft.com/en-us/azure/templates/microsoft.kubernetesconfiguration/fluxconfigurations)
defines `suspend` as suspending reconciliation of the configuration's sources
and kustomizations. A suspended release therefore does not reconcile its
source or apply its workload objects.

This separation preserves the release authority boundary in
[section 9.7](../../docs/09-security.md#97-supply-chain). Only the platform
pipeline publishes the platform source, which defines namespaces, service
accounts, roles, network policies, quotas and admission trust roots. A workload
release is reconciled by a namespace-scoped configuration, subject to Flux
multi-tenancy enforcement, and cannot change the cluster-scoped platform
source or weaken the policies that verify it.

## Policy and monitoring

The cluster-scoped assignment uses the built-in Azure Policy definition
**Kubernetes cluster containers should only use allowed images**
(`febd0533-8e55-448f-b837-bd0e06f16469`). Its effect is `Deny`, and its
allowed image pattern is `^<escaped site.registry>/.+$`, with dots escaped so
that only the literal registry hostname matches. The excluded namespaces are
the module parameter described above. A site that omits the Azure Policy
extension omits this assignment too.

The Container Insights data collection rule sends cluster events, pod, node
and persistent-volume inventory, and `InsightsMetrics` to the supplied
workspace. It is named `container-insights-<cluster name>`, so that sites in one
resource group keep separate rules: a shared rule would carry one site's data
collection endpoint to the other site's agent and would be deleted with the
stack of the first site that is removed. A DCR transformation filters only the `ContainerLogV2` stream to
the namespaces in `containerLogNamespaces`. When the list is empty, the rule
omits the `ContainerLogV2` stream entirely. The namespace filter is not applied
to inventory or metrics.
When `dataCollectionEndpointId` is set, the rule uses that endpoint and a
`configurationAccessEndpoint` association lets the cluster monitoring agent
retrieve its configuration through the Azure Monitor private link scope. The
empty default leaves Azure Local site templates unchanged.
For Tier A, the cloud site creates a namespace-scoped release for
`tier-a-tests` only during `/azure tier-a-test`. The job writes only
content-free result lines.

## Capability matrix and check

[`../capabilities.yaml`](../capabilities.yaml) records each capability's
status and reference for `cloud` and `azure-local`, along with the Kubernetes
manifest feature that uses it. Shared layers must use capabilities that are
`ga` on every site type. A site overlay may use only capabilities that are
`ga` for that site. The offline check in
[`tests/infra/test_capabilities.py`](../../tests/infra/test_capabilities.py)
renders `deploy/platform/infrastructure`, `deploy/platform/policies`, and
available base and site overlay roots with Kustomize. It reports the layer,
object kind and name, and unsupported capability. It skips rendering when
Kustomize is unavailable unless `INFRA_TOOLS_REQUIRED=1`.

The baseline site contract does not promise `ReadWriteMany`, so shared layers
must not assume RWX storage. Workload identity and Key Vault CSI are unavailable
on the Azure Local baseline until the cluster capability is generally
available there.

## Site adapters

The cloud adapter in [`infra/sites/cloud`](../sites/cloud/README.md) deploys
this module with each Tier A run and supplies the run's site contract,
namespaces, extension versions, workspace, repositories, public keys and tags.
It uses the same module as Azure Local. The Azure Local adapter in
[`infra/sites/azure-local`](../sites/azure-local/README.md) builds against this
module and supplies its own contract and deployment parameters. Neither adapter changes the shared
workload or platform manifests.

See [deployment and operations](../../docs/13-deployment-and-operations.md#site-adapters-for-the-local-zone),
[Azure Local architecture](../../docs/08-azure-architecture.md#84-local-zone-on-azure-local)
and [Tier A design](../../docs/12-test-environment.md#125-tier-a-design).

---

Reviewed and curated with the help of AI.
