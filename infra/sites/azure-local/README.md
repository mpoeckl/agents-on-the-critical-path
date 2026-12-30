# Site adapter: Azure Local

This resource-group-scoped adapter creates a logical network, an AKS cluster
enabled by Azure Arc, system and application node pools and, when its count is
greater than zero, a GPU pool. It configures the MetalLB Arc extension and a
load-balancer address pool, creates an Azure Local Windows Server 2025 VM for
SQL Server and its Arc SQL Server extension, and passes the site contract to the shared
[cluster configuration](../../local-zone/README.md).

## Prerequisites

The operator provides an existing Azure Local instance, its custom location,
VM switch and a gallery image with SQL Server 2025 on Windows Server 2025.
The image must support Azure Local guest management. The operator also provides
the registry mirror, operator PKI, secret store, DNS, a proxy for Azure Arc and
management traffic, and a private connection to the Service Bus private
endpoint. Register the SQL host name in DNS for the static SQL IP address; the
SQL Server certificate must name that host. Supply an SSH public key for the
AKS Linux nodes and an Azure RBAC administrator group. Store the SQL VM
administrator password in the operator's secret store and pass it as a Key
Vault reference, as in the example parameter file.

SQL Server runs on Windows because
[SQL Server on Linux](https://learn.microsoft.com/en-us/sql/linux/sql-server-linux-editions-and-components-2025?view=sql-server-ver17#unsupported-features-and-services)
supports extensible key management (EKM) only with Azure Key Vault. The operator
configures the HSM vendor's EKM provider and SQL Server encryption, including
TDE with an HSM-backed key, and provisions the databases and least-privilege
SQL logins before any workload uses them. Where a second site exists, the
operator configures the Windows Server failover cluster for the availability
group, with its quorum witness in a third location outside both data centres
([resilience and recovery](../../../docs/13-deployment-and-operations.md#135-resilience-and-recovery)).
Platform operations apply updates replica by replica.

Before workload releases are resumed, the operator also configures the SQL VM
login, authentication mode, TCP/IP, firewall access and server certificate.
Tier B emulates this setup through Run command on Azure Arc-enabled servers,
which is in preview.

The `egress` contract configures workloads, not the Arc agents. Its
`proxyAddressPrefix` is the operator's proxy CIDR in proxy mode and is empty
in direct mode; the proxy URL includes its port. On a
multi-rack instance using the
[customer HTTPS proxy](https://learn.microsoft.com/en-us/azure/aks-hybrid-edge/local/multi-rack/aks-customer-proxy),
provide the `https-proxy` cluster tag in `tags` as an IPv4 address and port.
Configure management connectivity for the instance and SQL VM separately
according to the operator's proxy setup.

The logical network IP pool, control plane IP, SQL IP and MetalLB address
range must not overlap. The MetalLB addresses must be reachable on the site
network. The runtime application object ID is a tenant-specific deployment
value, not an application client ID. Microsoft's
[MetalLB instructions for AKS on Azure Local](https://learn.microsoft.com/en-us/azure/aks-hybrid-edge/local/hyperconverged/deploy-load-balancer-cli)
describe the modes `ARP` and `BGP`. The example uses `ARP`; `BGP` also needs
BGP peers, which platform operations create separately (the adapter creates
none). Specify extension versions available at the site. The example uses
Kubernetes 1.34.4, listed in Microsoft's
[Azure Local 2610 release notes](https://learn.microsoft.com/en-us/azure/aks-hybrid-edge/local/aks-whats-new-local)
and within the Kubernetes versions that the pinned Istio release supports
([Istio supported releases](https://istio.io/latest/docs/releases/supported-releases/));
the operator selects a version that both the site's Azure Local release and
the pinned platform components support. The example's address values are
placeholders, not a validated deployment configuration.

Platform operations provide Foundry Local, or the vLLM fallback, separately.
The adapter supplies their HTTPS endpoints but does not deploy model serving:
the operator selects and provisions the models and GPUs for the site.
The GPU node size is a parameter and can be a general-purpose size for tests.
The default `identityMode` is `certificate`. Set it to `workload-identity`
when the environment cannot register an application. This enables the OIDC
issuer and workload identity at cluster creation. Workload identity for AKS
enabled by Azure Arc is a preview feature and cannot be enabled on an existing
cluster ([ADR-0013](../../../docs/adr/ADR-0013-local-workload-identity.md)).

## Parameters

| Parameter | Default | Purpose |
| --- | --- | --- |
| `identityMode` | `certificate` | Gateway credential mode. `workload-identity` enables the cluster OIDC issuer and workload identity at creation. |
| `configureCluster` | `true` | Creates the shared cluster configuration module. Set to `false` to stage infrastructure before operator secrets are installed. |
| `kubernetesAuditEvents` | `true` | Collects Kubernetes API write operations through the AKS Arc monitoring extension. |
| `auditExtensionVersion` | `''` | Pins the AKS Arc monitoring extension; empty follows the stable release train with minor upgrades. |
| `modelServingReleasePath` | `./model-serving` | Release path passed to the shared cluster configuration. |
| `localDataReleasePath` | `./local-data` | Release path passed to the shared cluster configuration. |

When cluster configuration and `kubernetesAuditEvents` are enabled, the AKS Arc
monitoring extension and a diagnostic setting collect `kube-audit-admin` events
for write operations in the `ArcK8sAuditAdmin` table. Log Analytics table
names are case-sensitive: the table is `ArcK8sAuditAdmin`, while the article
on audit events writes `ArcK8SAuditAdmin`, and a query on that spelling returns
nothing. The first records can take up to an hour. Set `kubernetesAuditEvents` to `false` to leave the audit
source to the operator's own tooling.

## Site contract

| Item | Source |
| --- | --- |
| `clusterResourceId` | Connected cluster `aks-<namePrefix>`. |
| `nodePoolLabels` | Parameter, also applied to the three node pools. |
| `storageClass` | Parameter for the site's AKS storage class. |
| `gatewayClass` | Fixed to `istio`. |
| `loadBalancerClass` | Parameter; empty selects the default. |
| `sqlEndpoint` | Parameter `sqlHostName` with port `1433`. |
| `sqlServerPrefix` | Parameter `sqlIpAddress` with `/32`; used by the Azure Local site's egress policies. |
| `sqlAuthentication` | Fixed to `sql-login`. |
| `modelServingNamespace` | Required parameter naming the namespace installed by platform operations for Foundry Local; the example uses `foundry-local`. |
| `modelEndpoints` | Parameter supplied by platform operations. |
| `registry` | Parameter naming the data-centre registry mirror. |
| `egress` | Parameter for the operator's proxy URL, proxy address range and bypass list. |
| `dnsServers` | Parameter used by the logical network. |
| `privateEndpointPrefix` | Parameter for private endpoints in Azure. |
| `apiServerPrefix` | Logical network address prefix: pods reach the API server through the `kubernetes` Service at the control plane node addresses from the IP pool, and network policies match these translated addresses, not the control plane IP. The policies allow only port 6443. |
| `operatorNetworkPrefix` | Parameter for the operator network. |
| `exchangeNamespace` | Parameter for the Service Bus host name. |
| `identityMode` | Parameter `identityMode`. |
| `gatewayTenantId`, `gatewayClientId` | Parameters for the gateway application. |

The shared module also receives the signed platform and release repositories,
artefact references, cosign public keys, namespaces, workspace and extension
versions as parameters. `platformPath` defaults to `./azure-local`, selecting
the production Azure Local layout in the signed platform artefact. The shared
configuration also accepts `.` and `./azure-local-test`; the latter is for
Tier B, not production sites. Before applying the new default to an existing
site, build and select a release whose platform artefact contains the Azure
Local layout. Earlier platform artefacts contain only the cloud layout.
`extraNamespaceVariables`, empty by default, adds post-build variables for
namespace releases that are added on demand; Tier B uses it for its test
release during the end-to-end check.

## Secrets

The operator creates and rotates these Kubernetes Secrets from its own secret
store, not from this template:

| Secret | Namespace and use |
| --- | --- |
| `registry-pull` | `flux-system`, the platform namespaces `cert-manager`, `kyverno`, `istio-system` and `istio-ingress`, and each application namespace; release, chart and image pulls. The cluster nodes hold no registry credentials. |
| `database` | Each deployment-unit namespace; the key `connection-string` holds that unit's SQL login, `<unit>-login` (for example `decision-service-login`), which the provisioning job creates. |
| `sql-admin` | `local-data`; `connection-string` is used by the provisioning job. |
| `unit-logins` | `local-data`; one SQL login password for each deployment unit. |
| `sql-tls` | `local-data`; key `ca.crt` is the operator-PKI authority certificate that signed the SQL Server VM certificate. Unit `database` connection strings must trust the same certificate chain, as units trust system authorities and the `local-ca` issuer. |
| `run-token-signing` | `decision-service`. |
| `run-token-verification` | `tool-gateway`. |
| `exchange-certificate` | `boundary-gateway`. |
| `operator-ca` | cert-manager's cluster resource namespace; the `local-ca` issuer's CA key and certificate. |

## Modules and versions

The adapter follows the [AKS on Azure Local Bicep quickstart](https://learn.microsoft.com/en-us/azure/aks-hybrid-edge/local/create-clusters-bicep).
The following pins are published versions in the
[Azure Verified Modules index](https://azure.github.io/Azure-Verified-Modules/indexes/bicep/bicep-resource-modules/);
the linked module changelogs identify each version:

| Module | Version and source |
| --- | --- |
| Logical network | [0.3.1](https://github.com/Azure/bicep-registry-modules/blob/avm/res/azure-stack-hci/logical-network/0.3.1/avm/res/azure-stack-hci/logical-network/CHANGELOG.md) |
| Network interface | [0.2.0](https://github.com/Azure/bicep-registry-modules/blob/avm/res/azure-stack-hci/network-interface/0.2.0/avm/res/azure-stack-hci/network-interface/CHANGELOG.md) |
| Arc machine extension | [0.2.0](https://github.com/Azure/bicep-registry-modules/blob/avm/res/hybrid-compute/machine/extension/0.2.0/avm/res/hybrid-compute/machine/extension/CHANGELOG.md) |

The SQL Server extension publisher `Microsoft.AzureData`, type
`WindowsAgent.SqlServer` and settings `SqlManagement.IsEnabled` and
`LicenseType` follow the
[SQL Server enabled by Azure Arc instructions](https://learn.microsoft.com/en-us/sql/sql-server/azure-arc/connect-already-enabled?view=sql-server-ver17).
The VM instance and Arc machine use raw resources for explicit control of the
parent machine and the VM instance, including its secure password parameter
and trusted-launch settings.
The connected cluster and its provisioned cluster instance also use raw
resources, as in the quickstart: the provisioned cluster instance module 0.2.1
creates the SSH key in a deployment script and keeps it in a key vault, and its
template fails validation on Azure without one, while this adapter takes the
operator's SSH public key.
The MetalLB extension also uses a raw resource to set
`autoUpgradeMinorVersion` explicitly; the extension module derives that
setting from its version parameter rather than exposing it. The resource also
names the release train `stable`: the service resolves the pinned version on
the release train, compares the name with case and rejects the default
`Stable` for this extension type.

## Deployment and validation

The operator's pipeline reviews a what-if and deploys a parameter file for its
own site, for example:

```sh
az stack group create --name local-site --resource-group "$AZURE_RESOURCE_GROUP" \
  --template-file infra/sites/azure-local/main.bicep \
  --parameters infra/sites/azure-local/example.bicepparam \
  --deny-settings-mode denyDelete --action-on-unmanage detachAll
```

Replace the example file before deploying. It uses documentation addresses,
placeholder keys and IDs and is for build validation only. The repository builds
and lints the adapter on each pull request. Nested Azure Local validates its
deployment in Tier B; no Azure Local deployment runs in pull request checks
([ADR-0016](../../../docs/adr/ADR-0016-site-adapters.md)).

The recommended first deployment is staged. First deploy with
`configureCluster` set to `false` to create the logical network, cluster, load
balancer and SQL VM. Install the operator-provided Kubernetes secrets, then
deploy with `configureCluster` set to `true` and `releasesSuspended` set to
`true`. Wait until the `platform` Flux configuration is `Compliant`, then
apply the workload releases. This gate ensures that platform namespaces,
network policies, quotas and admission policies exist before any workload
release can apply objects. After `platform` is `Compliant`, deploy the same
parameter file again with `releasesSuspended` set to `false`, then wait until
every Flux configuration is `Compliant`.

Tier B uses the same staged first two deployments, then configures the SQL
Server VM before resuming the workload releases. It creates a short-lived
`Certificate` in `local-data` from the site's `local-ca` ClusterIssuer, reads
the `sql-admin` password and certificate data through the connected cluster,
and sends the SQL configuration script through the Azure Arc Run Command API.
Passwords, the PFX and the CA certificate are protected run command
parameters. The command removes the temporary Certificate and Secret after
the SQL configuration attempt, then resumes the same site stack with
`releasesSuspended` set to `false` and waits for every Flux configuration to
become `Compliant`. It uses `./model-serving` for CPU model serving and
`./local-data-external` for the provisioning job against the SQL Server VM.
These release paths are built from the `cloud` overlays and are passed to the
shared cluster configuration module. Tier B selects `./azure-local-test` for
the platform, which adds the test namespace and CPU model serving
prerequisites to the Azure Local configuration.

The Tier B end-to-end command checks each ingress load balancer service through
cluster connect, waiting up to five minutes for an address in the range from
the site template. The SQL Server VM on the operator network checks the ingress
TLS handshake through Azure Arc Run Command. A short-lived job in `tier-a-tests`
checks that the pod network is refused by the source ranges and checks the
boundary gateway readiness path where applicable. The result reports only the
address and content-free outcomes; the run command and probe job are removed.

For a Tier B site, `./deploy.sh tier-b-policy-check <run>` tries the Azure Policy
extension on the stable train without a version pin, outside the site stack.
It tests a temporary deny assignment limited to `tier-a-tests`, removes that
assignment afterwards and retains the extension only if it becomes ready.
It reads the built-in definition first and creates and removes the assignment
through Azure Resource Manager, as the site template does.
The test excludes the release's decision-service probe image from its
digest-pinned allowlist and starts the build machine to read the release if
needed, deallocating it afterwards. A Kyverno-only denial does not prove
Gatekeeper enforcement.
`./deploy.sh tier-b-site-down <run>` removes the extension before the stack.

The Tier B SQL VM uses a single-address entry in the logical network IP pool.
The SQL network interface is created before the AKS cluster, reserving that
address before the cluster can allocate its node addresses. The node address
range is the first pool entry and the SQL entry the second, both of type `vm`:
with the SQL entry first, the AKS validation reported too few free node
addresses.

---

Reviewed and curated with the help of AI.
