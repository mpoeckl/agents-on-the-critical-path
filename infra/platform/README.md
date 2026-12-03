# Platform layer

The persistent platform stack provides the shared network, private name resolution, build machine, Service Bus Premium, Container Registry Premium, Key Vault and Log Analytics workspace described in [test environment sections 12.5 and 12.6](../../docs/12-test-environment.md#125-tier-a-design). Firewall and VPN gateways are separate work packages.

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
| `tags` | Resource tags |
| `serviceBusCapacity` | Premium Service Bus messaging units, default 1 |
| `pullTokenRepositories` | Required repository names and prefixes available to the site pull token |
| `buildMachineSize` | Size of the build machine |
| `buildMachineImage` | Marketplace image publisher, offer, SKU and explicit version |

`keyVaultSoftDeleteDays` defaults to 7. `keyVaultPurgeProtection` is required: the test parameter file sets it to `false` for final cleanup, and production parameter files must set it to `true`. `serviceBusCapacity` defaults to one messaging unit and accepts 1, 2, 4, 8 or 16. `pullTokenRepositories` is required and lists repository names or prefixes ending in `/*`. Parameters contain no credentials.

`modules/network.bicep` deploys the platform virtual network, three network security groups, the build subnet NAT gateway and public IP, and the DNS Private Resolver. All subnets disable default outbound access. Only the build subnet has a NAT gateway. The private endpoint subnet permits HTTPS and AMQP from virtual network peers. The resolver subnet permits TCP and UDP DNS from those peers. The build subnet and resolver subnet deny inbound internet traffic and all other inbound traffic.

`modules/dns.bicep` creates and links the eight shared service private DNS zones without auto-registration. Private endpoints in this and later layers register through private DNS zone groups. The resolver inbound endpoint has a static IP in `snet-dns-inbound`; that address is the DNS server for cloud and site networks.

`modules/keyvault.bicep` deploys an Azure RBAC-enabled Key Vault with public network access disabled, deny-by-default network rules, soft delete and a private endpoint registered in `privatelink.vaultcore.azure.net`. Trusted Azure services may pass its firewall: Azure Resource Manager needs this to create the signing keys and to write the pull token secret for the pipeline, whose runner has no network path to the vault. Every caller still needs a role on the vault or the item, and the vault is not enabled for template deployments, so deployments cannot read its secrets. It creates the non-exportable `release-signing` and `platform-signing` P-256 elliptic-curve keys. The build identity alone receives `Key Vault Crypto User` on each key. Rotate by creating a new key version and publishing its public key with a new release; private key material remains in Key Vault. Each key carries a rotation policy that only notifies before an expiry and gives a rotated version an expiry of two years, because the Key Vault module refuses a key without one; nothing rotates automatically.

`modules/servicebus.bicep` deploys a Premium Service Bus namespace with local authentication and public network access disabled, TLS 1.2 minimum, deny-by-default network rules, trusted service access off, and a private endpoint registered in `privatelink.servicebus.windows.net`. The namespace has one messaging unit by default. Queues are read from `queues.json`, which is derived from the message type catalogue and checked against it by the infrastructure test. It excludes the separate inner-loop queue. Each queue enables duplicate detection for ten minutes, dead-letters expired messages, has a one-minute lock and a maximum delivery count of five. Sessions and default time to live follow the catalogue.

`modules/registry.bicep` deploys a Premium Container Registry with admin and anonymous pull disabled, public network access disabled, and trusted Azure service bypass enabled for image import. Its private endpoint is registered in `privatelink.azurecr.io`, including the regional data endpoint. The build identity alone receives `AcrPush`. The `site-pull` token is bound to the `site-pull` scope map, which grants only content and metadata reads for `pullTokenRepositories`.

`modules/build-identity.bicep` creates the user-assigned identity for the build machine. It receives no registry-wide or Key Vault permissions beyond `AcrPush` on the registry and `Key Vault Crypto User` on the two signing keys.

`modules/build-machine.bicep` deploys the Ubuntu build machine in the build subnet with no public address and only the build identity. The subnet denies inbound connections. SSH password authentication is disabled and the lock public key has no retained private key. Operations drive the machine through Azure Resource Manager Run Command instead of an inbound connection. The 128 GiB Premium SSD operating system disk retains the build cache across deallocation. The operations workflow serialises commands so only one build runs at a time.

`modules/monitoring.bicep` deploys a Log Analytics workspace with 30-day retention and a 1 GB daily ingestion cap. Public ingestion and query access are enabled for hosted-runner test-result queries; Microsoft Entra ID controls access.

All Azure Verified Module versions are pinned in [`bom.yaml`](../bom.yaml).

## Outputs

`main.bicep` exposes the virtual network ID and name, private endpoint subnet ID and prefix, build subnet ID, resolver inbound IP, private DNS zone IDs keyed by zone name, Key Vault ID and name, Service Bus namespace ID and host, queue IDs keyed by queue name, registry ID, login server and regional data endpoint, pull token name, build identity ID, principal ID and client ID, build machine name, signing key names, Log Analytics workspace ID and customer ID, and the generation-specific suffix. These outputs contain identifiers only. No secret values, token passwords or public key material are outputs.

## Names and generation

The suffix is `take(uniqueString(resourceGroup().id, 'platform', generation), 8)`. Resource names, including the globally scoped Key Vault and Log Analytics workspace names, include this suffix so a later generation does not collide with soft-deleted names. The network is named `vnet-<namePrefix>-platform-<suffix>`, the Key Vault `kv-<namePrefix>-<suffix>`, the workspace `log-<namePrefix>-<suffix>`, and the resolver `dnspr-<namePrefix>-<suffix>`.

The test address plan uses `10.40.0.0/22`, with `10.40.0.0/24` for private endpoints, `10.40.1.0/27` for the build subnet and `10.40.1.32/28` for the resolver. `10.40.2.0/24` remains free for `fidelity` additions.

## Stack protection

`/azure platform-up` creates or updates the `cp-platform` resource-group deployment stack with `denyWriteAndDelete` and `deleteAll`. Deny settings do not apply to child scopes and no principals are excluded. The pipeline identity receives `Azure Deployment Stack Owner` and `Resource Policy Contributor` on the platform resource group only when either assignment is missing. Protected platform resource properties are changed through stack updates; the excluded actions below are the narrowly documented run operations.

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
| `Microsoft.KeyVault/vaults/keys/write` | Let stack updates write the signing keys again: Key Vault performs the key write of a deployment under its own management-plane identity, which the deny assignment of each existing key otherwise refuses. Deleting keys stays denied |
| `Microsoft.OperationalInsights/workspaces/sharedKeys/action` | Diagnostic settings of the cloud zone and of the sites that send to the platform workspace: Azure checks this action on the workspace when another stack writes such a setting |

The excluded actions permit run-level operations without changing the stack's protected resource definitions. The pipeline identity is not an excluded principal. `/azure platform-up` generates the `site-pull` password only when the Key Vault secret is missing or expires within ten days. The password is renewed for 30 days and written through Azure Resource Manager. It is handled only in mode-600 temporary files, removed on exit, and never printed. The site's identity reads `registry-pull-password` from Key Vault.

## Commands

- `/azure platform-whatif` previews the platform template with the current stack generation, or a new generation if the stack does not yet exist.
- `/azure platform-up` reuses or creates a generation, updates the protected stack, deallocates the build machine and prints its power state, duration and output names without resource identifiers.
- `/azure platform-down` refuses while `cp-cloud` or a `cp-site-*` stack exists. Remove those dependent stacks first. It then deletes `cp-platform` and lists any remaining resources tagged `layer=platform`. Soft-deleted resources remain until the final cleanup.
- `/azure mirror-images` checks the pinned third-party images and charts through the build machine's private registry connection and imports missing entries by digest. The [Azure CLI `az acr import` documentation](https://learn.microsoft.com/en-us/cli/azure/acr#az-acr-import) describes `--source` and `--repository`; the import runs in Azure through the trusted-service bypass without opening the registry to the runner. Signing follows in the release build.
- `/azure registry-check` confirms that public network access to the registry is disabled in Azure Resource Manager and that the registry refuses, with HTTP 403, the exchange of the hosted runner's own Microsoft Entra token, then that the build machine resolves both registry endpoints privately, authenticates with its managed identity and lists the repository catalogue. The runner check reads the registry's answer directly: Azure CLI reports a firewall refusal only as a warning followed by a generic authentication error, and the registry answers the anonymous challenge of `/v2/` even when public network access is disabled. Both commands start a deallocated build machine and deallocate it afterwards; a machine already running is left running.

## Indicative cost

The network, resolver, private DNS zones, Key Vault private endpoint and low-volume Log Analytics usage are expected to cost roughly US$10 to US$15 per day, depending on region and ingestion. Service Bus Premium with one messaging unit and Container Registry Premium are billed hourly while the platform exists and add substantial persistent cost. The build runner and optional firewall or VPN resources are additional. Confirm a dated estimate in the Azure pricing calculator for the selected region.

---

Reviewed and curated with the help of AI.
