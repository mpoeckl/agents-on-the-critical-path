# Platform layer

The persistent platform stack provides the shared network, private name resolution, build machine, Service Bus Premium, Container Registry Premium, Key Vault, Log Analytics workspace and Azure Monitor ingestion resources described in [test environment sections 12.5 and 12.6](../../docs/12-test-environment.md#125-tier-a-design). Its optional `fidelity` edge adds an Azure Firewall with an explicit proxy and the platform side of a VNet-to-VNet VPN.

## Modules and parameters

`main.bicep` is scoped to the platform resource group. Its parameters are:

| Parameter | Purpose |
| --- | --- |
| `location` | Azure region |
| `namePrefix` | Resource name prefix |
| `generation` | `g` followed by six lowercase hexadecimal characters |
| `addressSpace` | Platform virtual network address space |
| `privateEndpointSubnetPrefix` | Private endpoint subnet prefix |
| `buildSubnetPrefix` | Build subnet prefix |
| `resolverInboundSubnetPrefix` | DNS resolver inbound subnet prefix |
| `fidelityEdge` | Whether to deploy the optional firewall and VPN gateway; required |
| `firewallSubnetPrefix` | `AzureFirewallSubnet` address prefix when the edge is enabled |
| `gatewaySubnetPrefix` | `GatewaySubnet` address prefix when the edge is enabled |
| `fidelitySiteAddressSpace` | Address space allowed to use the firewall's application rules |
| `firewallAvailabilityZones` | Azure Firewall availability zones; defaults to an empty array |
| `tags` | Resource tags |
| `serviceBusCapacity` | Premium Service Bus messaging units, default 1 |
| `pullTokenRepositories` | Required repository names and prefixes available to the site pull token |
| `buildMachineSize` | Size of the build machine |
| `buildMachineImage` | Marketplace image publisher, offer, SKU and explicit version |

`keyVaultSoftDeleteDays` defaults to 7. `keyVaultPurgeProtection` is required: the test parameter file sets it to `false` for final cleanup, and production parameter files must set it to `true`. `serviceBusCapacity` defaults to one messaging unit and accepts 1, 2, 4, 8 or 16. `pullTokenRepositories` is required and lists repository names or prefixes ending in `/*`. Parameters contain no credentials.

`modules/network.bicep` deploys the platform virtual network, three network security groups, the build subnet NAT gateway and public IP, and the DNS Private Resolver. All subnets disable default outbound access. Only the build subnet has a NAT gateway. The private endpoint subnet permits HTTPS and AMQP from virtual network peers. The resolver subnet permits TCP and UDP DNS from those peers. The build subnet and resolver subnet deny inbound internet traffic and all other inbound traffic.

## Fidelity edge

`test.bicepparam` sets `fidelityEdge = false`; `fidelity.bicepparam` has the same values except that it sets the edge on. Both use `10.40.2.0/26` for `AzureFirewallSubnet` and `10.40.2.64/27` for `GatewaySubnet`. Those subnets are added only when the edge is on. The template refuses non-canonical IPv4 prefixes, prefixes outside `addressSpace`, prefixes smaller than the Azure Firewall or VPN gateway minimum subnet sizes, and any overlap with another platform subnet.

The firewall policy and firewall use the pinned Azure Verified Modules `avm/res/network/firewall-policy:0.4.0` and `avm/res/network/azure-firewall:0.11.1`. The VPN gateway uses `avm/res/network/virtual-network-gateway:0.12.0`. The module inputs follow the [firewall policy module reference](https://github.com/Azure/bicep-registry-modules/tree/main/avm/res/network/firewall-policy), [firewall module reference](https://github.com/Azure/bicep-registry-modules/tree/main/avm/res/network/azure-firewall), [VPN gateway module reference](https://github.com/Azure/bicep-registry-modules/tree/main/avm/res/network/virtual-network-gateway), and the [Azure Firewall resource reference](https://learn.microsoft.com/en-us/azure/templates/microsoft.network/2025-05-01/azurefirewalls).

The Standard firewall has a Standard static public IP, the configured availability zones and an attached Standard firewall policy with DNS proxy enabled and threat intelligence set to deny. DNS proxy is configured on the policy only because policy DNS settings override the firewall settings. The policy's explicit proxy is enabled on HTTP port 8080 and HTTPS port 8443, without PAC hosting. One application rule collection allows HTTP and HTTPS only from `fidelitySiteAddressSpace` to these FQDNs; no network rule collection is deployed:

| Purpose | Allowed FQDNs | Source |
| --- | --- | --- |
| Azure Arc for Kubernetes, including Entra ID, Azure Resource Manager, Cluster Connect and Arc extensions | `management.azure.com`, `login.microsoftonline.com`, `login.windows.net`, `<location>.login.microsoft.com`, `<location>.dp.kubernetesconfiguration.azure.com`, `guestnotificationservice.azure.com`, `*.guestnotificationservice.azure.com`, `*.his.arc.azure.com`, `*.servicebus.windows.net`, `sts.windows.net`, `mcr.microsoft.com`, `*.data.mcr.microsoft.com`, `linuxgeneva-microsoft.azurecr.io` | [Arc-enabled Kubernetes network requirements](https://learn.microsoft.com/en-us/azure/azure-arc/kubernetes/network-requirements) |
| Connectedk8s kubectl onboarding download | `dl.k8s.io`, `cdn.dl.k8s.io` | [Arc-enabled Kubernetes network requirements](https://learn.microsoft.com/en-us/azure/azure-arc/kubernetes/network-requirements), [Kubernetes kubectl installation](https://kubernetes.io/docs/tasks/tools/install-kubectl-linux/), [kubectl download CDN host](https://cdn.dl.k8s.io/) |
| Pinned K3s, Calico and Helm downloads | `github.com`, `release-assets.githubusercontent.com`, `raw.githubusercontent.com`, `get.helm.sh` | [K3s release](https://github.com/k3s-io/k3s/releases), [Calico manifests](https://github.com/projectcalico/calico/tree/master/manifests), [Helm downloads](https://get.helm.sh/) |
| Azure CLI package and connectedk8s extension artefact | `packages.microsoft.com`, `azcliprod.blob.core.windows.net` | [First-boot installer](../sites/cloud/first-boot/first-boot.sh) |
| Ubuntu package archive | `archive.ubuntu.com`, `azure.archive.ubuntu.com`, `security.ubuntu.com` | [Ubuntu archive mirrors](https://launchpad.net/ubuntu/+archivemirrors) |
| Pinned model downloads and redirects | `huggingface.co`, `cas-bridge.xethub.hf.co`, `cas-server.xethub.hf.co`, `cas-server.xethub-eu.hf.co`, `transfer.xethub.hf.co`, `transfer.xethub-eu.hf.co`, `us.aws.cdn.hf.co`, `us.gcp.cdn.hf.co`, `cdn-lfs-us-1.hf.co`, `cdn-lfs-eu-1.hf.co` | [Hugging Face: downloading behind a proxy or firewall](https://huggingface.co/docs/hub/models-downloading#downloading-behind-a-proxy-or-firewall), [Xet bridge for clients without the Xet protocol](https://discuss.huggingface.co/t/how-to-get-a-list-of-all-huggingface-download-redirections-to-whitelist/30486/16) |
| Azure Monitor agent and data ingestion for the configured region | `global.handler.control.monitor.azure.com`, `<location>.handler.control.monitor.azure.com`, `<location>.ingest.monitor.azure.com`, `*.ods.opinsights.azure.com`, `*.oms.opinsights.azure.com`, `*.monitoring.azure.com` | [Azure Monitor agent network configuration](https://learn.microsoft.com/en-us/azure/azure-monitor/agents/azure-monitor-agent-network-configuration) |

`location` supplies the regional Azure Monitor FQDNs. The site address space defaults to `10.45.0.0/16` in both parameter files. The firewall output `firewallPrivateIp` is its private address and `explicitProxyUrl` is `http://<private IP>:8080`; `vpnGatewayId` identifies the platform VPN gateway. All three are empty when the edge is off.

Arc agents require WebSocket connections through the explicit proxy. The Arc network requirements page's allowlist request translates `*.servicebus.windows.net` into the specific names required for the selected region.

The route-based VPN gateway is active-standby, uses `VpnGw1AZ` generation 2 and a Standard static public IP, and has BGP disabled. Fidelity sites create both VPN connections in their own stack. A connection needs `Microsoft.Network/connections/write` on the connection resource ([VPN Gateway roles and permissions](https://learn.microsoft.com/en-us/azure/vpn-gateway/roles-permissions)), and Azure defines no join action for virtual network gateways, so the platform stack excludes no gateway action from its deny assignment; the first `fidelity` run confirms that the connections need no further exclusion.

This environment runs what-if only for the edge. For indicative US list pricing, Azure Firewall Standard is about US$1.25 per deployed firewall hour plus data processing, and VpnGw1AZ is about US$0.21 per gateway hour (US$153.30 per month divided by 730 hours). Rates vary by region and agreement; verify the selected region in the [Azure Firewall pricing](https://azure.microsoft.com/en-us/pricing/details/azure-firewall/) and [VPN Gateway pricing](https://azure.microsoft.com/en-us/pricing/details/vpn-gateway/) pages before deployment. Both resources are billed while provisioned.

`modules/dns.bicep` creates and links twelve shared service private DNS zones without auto-registration, including the five zones required by Azure Monitor private link. Private endpoints in each layer register through private DNS zone groups. The resolver inbound endpoint has a static IP in `snet-dns-inbound`; that address is the DNS server for cloud and site networks.

`modules/keyvault.bicep` deploys an Azure RBAC-enabled Key Vault with public network access disabled, deny-by-default network rules, soft delete and a private endpoint registered in `privatelink.vaultcore.azure.net`. Trusted Azure services may pass its firewall: Azure Resource Manager needs this to create the signing keys and to write the pull token secret for the pipeline, whose runner has no network path to the vault. Every caller still needs a role on the vault or the item. Template deployment is disabled by default; the test parameter files enable it so that site deployments can resolve the secrets of their run, as described below. It creates the non-exportable `release-signing` and `platform-signing` P-256 elliptic-curve keys. The build identity alone receives `Key Vault Crypto User` on each key. Rotate by creating a new key version and publishing its public key with a new release; private key material remains in Key Vault. Each key carries a rotation policy that only notifies before an expiry and gives a rotated version an expiry of two years, because the Key Vault module refuses a key without one; nothing rotates automatically.

`modules/servicebus.bicep` deploys a Premium Service Bus namespace with local authentication and public network access disabled, TLS 1.2 minimum, deny-by-default network rules, trusted service access off, and a private endpoint registered in `privatelink.servicebus.windows.net`. The namespace has one messaging unit by default. Queues are read from `queues.json`, which is derived from the message type catalogue and checked against it by the infrastructure test. It excludes the separate inner-loop queue. Each queue enables duplicate detection for ten minutes, dead-letters expired messages, has a one-minute lock and a maximum delivery count of five. Sessions and default time to live follow the catalogue.

`modules/registry.bicep` deploys a Premium Container Registry with admin and anonymous pull disabled, public network access disabled, and trusted Azure service bypass enabled for image import. Its private endpoint is registered in `privatelink.azurecr.io`, including the regional data endpoint. The build identity alone receives `AcrPush`. The `site-pull` token is bound to the `site-pull` scope map, which grants only content and metadata reads for `pullTokenRepositories`.

`modules/build-identity.bicep` creates the user-assigned identity for the build machine. It receives no registry-wide or Key Vault permissions beyond `AcrPush` on the registry and `Key Vault Crypto User` on the two signing keys.

`modules/build-machine.bicep` deploys the Ubuntu build machine in the build subnet with no public address and only the build identity. The subnet denies inbound connections. SSH password authentication is disabled and the lock public key has no retained private key. Operations drive the machine through Azure Resource Manager Run Command instead of an inbound connection. The 128 GiB Premium SSD operating system disk retains the build cache across deallocation. Platform deployment and removal, Tier B end-to-end tests, and CLI build operations hold the same host-local `flock` lease and wait for existing VM Run Commands before starting work or changing the machine.

`modules/monitoring.bicep` keeps the Log Analytics workspace at 30-day retention and a 1 GB daily ingestion cap. Public query access stays enabled for hosted-runner test-result queries; Microsoft Entra ID controls access. A workspace-based Application Insights component sets `AzureMonitorWorkspaceIngestionMode` to `NotOptedIn`, with local authentication and public ingestion disabled. The platform declares the component's Failure Anomalies smart detection rule, which Azure would otherwise create outside the stack, without an action group; a production platform adds its own action group to the rule. Direct OTLP logs and traces go to Log Analytics, and metrics go to an Azure Monitor workspace. The data collection endpoint disables public network access.

An Azure Monitor private link scope contains the Log Analytics workspace, Application Insights component and data collection endpoint. Its query and ingestion modes are both `Open`, so hosted-runner queries and agents outside the scope continue to work. One `azuremonitor` private endpoint in the platform private endpoint subnet registers the required Azure Monitor private DNS zones. The deployment dependencies remove the private endpoint and scoped-resource links, then the scope, before deleting its linked monitoring resources. `/azure platform-down` deletes the stack as usual and needs no manual disconnection.

The pipeline identity receives `Monitoring Data Reader` on the platform resource group only when that assignment is missing. This built-in role grants `Microsoft.Monitor/accounts/data/metrics/read`, the data action needed by the Azure Monitor workspace Prometheus query API.

The Azure Monitor workspace has consumption charges for metric samples ingested and processed by queries. At current US list rates, metric ingestion is US$0.11 per 10 million samples and query processing is US$0.001 per 10 million samples. The private endpoint is about US$0.01 per hour, plus charges for data processed. Rates depend on region and usage; use the [Azure Monitor pricing](https://azure.microsoft.com/en-us/pricing/details/monitor/) and [Private Link pricing](https://azure.microsoft.com/en-us/pricing/details/private-link/) pages for an estimate.

All Azure Verified Module versions are pinned in [`bom.yaml`](../bom.yaml).

## Outputs

`main.bicep` exposes the virtual network ID and name, private endpoint subnet ID and prefix, build subnet ID, resolver inbound IP, private DNS zone IDs keyed by zone name, Key Vault ID and name, Service Bus namespace ID and host, queue IDs keyed by queue name, registry ID, login server and regional data endpoint, pull token name, build identity ID, principal ID and client ID, build machine name, signing key names, Log Analytics workspace ID and customer ID, and the generation-specific suffix. Telemetry outputs are `telemetryDataCollectionRuleId`, `telemetryDataCollectionEndpointId`, `telemetryLogsEndpoint`, `telemetryTracesEndpoint`, `telemetryMetricsEndpoint`, `azureMonitorWorkspaceId`, `azureMonitorWorkspaceQueryEndpoint` and `applicationInsightsId`. It also exposes `firewallPrivateIp`, `explicitProxyUrl` and `vpnGatewayId`, which are empty when the fidelity edge is disabled. These outputs contain identifiers and endpoint URLs only. No secret values, token passwords or public key material are outputs.

## Names and generation

The suffix is `take(uniqueString(resourceGroup().id, 'platform', generation), 8)`. Resource names, including the globally scoped Key Vault and Log Analytics workspace names, include this suffix so another generation does not collide with soft-deleted names. The network is named `vnet-<namePrefix>-platform-<suffix>`, the Key Vault `kv-<namePrefix>-<suffix>`, the workspace `log-<namePrefix>-<suffix>`, and the resolver `dnspr-<namePrefix>-<suffix>`.

Before a stack update, preflight refuses an unowned disk with the build machine's implicit OS disk name; confirm it is unused and remove it before retrying. The optional build disk guard checks whether external cost automation changed the existing deallocated build machine's OS disk SKU and restores the template SKU if needed. Normal VM deletion also deletes its OS disk, but the SKU guard remains useful while the VM is retained across deallocation and platform updates. If the machine or its disk cannot be identified, the stack update proceeds without this optional SKU guard.

The test address plan uses `10.40.0.0/22`, with `10.40.0.0/24` for private endpoints, `10.40.1.0/27` for the build subnet and `10.40.1.32/28` for the resolver. `10.40.2.0/24` is reserved for the optional fidelity subnets.

## Stack protection

`/azure platform-up` creates or updates the `cp-platform` resource-group deployment stack with `denyWriteAndDelete` and `deleteAll`. Deny settings do not apply to child scopes and no principals are excluded. The pipeline identity receives `Azure Deployment Stack Owner`, `Resource Policy Contributor` and `Monitoring Data Reader` on the platform resource group only when an assignment is missing. Protected platform resource properties are changed through stack updates; the excluded actions below are the narrowly documented run operations.

| Excluded action | Reason |
| --- | --- |
| `Microsoft.Network/virtualNetworks/virtualNetworkPeerings/write` and `Microsoft.Network/virtualNetworks/virtualNetworkPeerings/delete` | Create and remove run-owned network peerings |
| `Microsoft.Network/virtualNetworks/peer/action` | Connect or disconnect the run's virtual networks |
| `Microsoft.Network/virtualNetworks/join/action` | Attach run resources to the shared network |
| `Microsoft.Network/privateDnsZones/join/action` | Attach run private endpoints to shared DNS zones |
| `Microsoft.Authorization/roleAssignments/write` and `Microsoft.Authorization/roleAssignments/delete` | Create and remove run-owned role assignments |
| `Microsoft.Compute/virtualMachines/start/action`, `Microsoft.Compute/virtualMachines/deallocate/action` and `Microsoft.Compute/virtualMachines/runCommand/action` | Start, stop and bootstrap run virtual machines |
| `Microsoft.ContainerRegistry/registries/importImage/action` | Import run images |
| `Microsoft.ContainerRegistry/registries/push/write` | Let the build identity push release images, signatures, attestations and the release summary: Container Registry authorises a push as this management action, which the deny assignment otherwise refuses even with `AcrPush`. Only the build identity holds `AcrPush`, and the environments admit only images signed with the release key |
| `Microsoft.ContainerRegistry/registries/generateCredentials/action` | Generate the site pull token password |
| `Microsoft.KeyVault/vaults/secrets/write` | Store the site pull token password and test credentials in the platform vault; secret values are never output |
| `Microsoft.KeyVault/vaults/deploy/action` | Let the deployments of `fidelity` sites and of the Tier B host and site resolve the secrets of their run; effective only when the vault allows template deployment |
| `Microsoft.KeyVault/vaults/keys/write` | Let stack updates write the signing keys again: Key Vault performs the key write of a deployment under its own management-plane identity, which the deny assignment of each existing key otherwise refuses. Deleting keys stays denied |
| `Microsoft.OperationalInsights/workspaces/sharedKeys/action` | Diagnostic settings of the cloud zone and of the sites that send to the platform workspace: Azure checks this action on the workspace when another stack writes such a setting |
| `Microsoft.Insights/dataCollectionEndpoints/write` | Link a site's Container insights data collection rule and the cluster's configuration access association to the platform data collection endpoint: Azure checks this action on the endpoint when another stack writes such a rule or association. The exclusion also permits direct changes of the endpoint by identities with write rights on the resource group, which the next stack update reverts; deleting the endpoint stays denied |

The excluded actions permit run-level operations without changing the stack's protected resource definitions. The pipeline identity is not an excluded principal. Both test parameter files enable template deployment on the vault; this permits ARM parameter references to the SQL Server password and VPN key of a run (`fidelity` sites), to the administrator password of the Tier B host and to the SQL Server password of a Tier B site, which must stay the same across updates of the run's stack, without granting secret read access to the deployment identity. Within its role assignment rights the pipeline identity could grant itself a data-plane role on the vault anyway, so the setting adds little to what it can reach. The template keeps template deployment disabled by default. `./deploy.sh platform-up` generates the `site-pull` password when the Key Vault secret is missing or expires within ten days, and when the token has no password. Azure Container Registry removes the passwords of a token that a deployment writes again ([Azure/acr#667](https://github.com/Azure/acr/issues/667)), and every stack update writes the token again, so a platform update replaces the password. Sites read the password at first boot. As an interim safeguard, platform updates refuse while site stacks exist unless `--force` is supplied; forcing an update can interrupt image pulls. This safeguard supports the documented order, which deploys the platform once before any site. The password is renewed for 30 days and written through Azure Resource Manager. It is handled only in mode-600 temporary files, removed on exit, and never printed. The site's identity reads `registry-pull-password` from Key Vault.

## Stack what-if

`/azure platform-whatif` and `/azure platform-whatif fidelity` run `az stack-whatif group create` against the `cp-platform` deployment stack resource ID, using the same deny mode, excluded actions and unmanage action as `/azure platform-up`. The stack itself does not need to exist yet. The preview shows each changed resource's final resource ID segment and change type, including resources to detach or delete, and reports a deny-settings change when present.

The CLI returns the REST `Microsoft.Resources/deploymentStacksWhatIfResults` result. Resource changes are read from `properties.changes.resourceChanges[]`, using `id` or, when absent, `symbolicName`, together with `changeType`; a stack deny-settings change is read from `properties.changes.denySettingsChange`. A result with a different shape is rejected rather than shown as an empty preview.

The preview identity needs `Microsoft.Resources/deploymentStacksWhatIfResults/write` and, because the request includes deny settings, `Microsoft.Resources/deploymentStacks/manageDenySetting/action`. It also needs `Microsoft.Resources/deploymentStacksWhatIfResults/delete` to remove the result. The command deletes its uniquely named result on exit; if cleanup cannot run, Azure expires it after the one-day `P1D` retention interval.

## Commands

- `/azure platform-whatif` previews the platform template with the current stack generation, or a new generation if the stack does not yet exist.
- `/azure platform-whatif fidelity` previews the platform template with the firewall and platform VPN gateway enabled.
- `./deploy.sh platform-up [fidelity] [--force]` reuses or creates a generation, updates the protected stack, deallocates the build machine and prints its power state, duration and output names without resource identifiers. The optional fidelity profile enables the firewall and VPN gateway and can take 30 to 45 minutes. Before the stack update it gives the build machine's operating system disk the Premium SSD type of the template again if the disk of the deallocated machine was changed to another type outside the stack, for example by cost automation of the subscription, because Azure refuses a stack update that would change the type through the virtual machine.
- `./deploy.sh platform-down` refuses while `cp-cloud`, a `cp-site-*` or a `cp-tierb-*` stack exists. Remove those dependent stacks first. It then deletes `cp-platform` and lists any remaining resources tagged `layer=platform`. Soft-deleted resources remain until the final cleanup.
- `./deploy.sh mirror-images` checks the pinned third-party images and charts through the build machine's private registry connection and imports missing entries by digest. The import runs from the operator shell through Azure Resource Manager and the trusted-service bypass without opening the registry to the operator shell. Signing follows in the release build.
- `/azure registry-check` confirms that public network access to the registry is disabled in Azure Resource Manager and that the registry refuses, with HTTP 403, the exchange of the hosted runner's own Microsoft Entra token, then that the build machine resolves both registry endpoints privately, authenticates with its managed identity and lists the repository catalogue. The runner check reads the registry's answer directly: Azure CLI reports a firewall refusal only as a warning followed by a generic authentication error, and the registry answers the anonymous challenge of `/v2/` even when public network access is disabled. Both commands start a deallocated build machine and deallocate it afterwards; a machine already running is left running.

For authenticated Docker Hub imports, supply both `CP_DOCKERHUB_USERNAME` and
`CP_DOCKERHUB_TOKEN` as non-empty environment variables in the operator shell before running
`mirror-images`. Obtain the token securely and do not put its value in commands, configuration
files or shell history. The credentials are sent only in the import request body for `docker.io`;
other registries are unaffected. Unset both variables for anonymous Docker Hub imports. A partial
or empty pair is rejected before Azure is contacted.

## Indicative cost

The network, resolver, private DNS zones, Key Vault private endpoint and low-volume Log Analytics usage are expected to cost roughly US$10 to US$15 per day, depending on region and ingestion. Service Bus Premium with one messaging unit and Container Registry Premium are billed hourly while the platform exists and add substantial persistent cost. The optional firewall and VPN gateway add roughly US$1.25 and US$0.21 per hour respectively at US list rates, before firewall data processing, and are billed only while deployed. Confirm a dated estimate in the Azure pricing calculator for the selected region.

---

Reviewed and curated with the help of AI.
