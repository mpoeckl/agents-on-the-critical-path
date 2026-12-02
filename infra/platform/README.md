# Platform layer

The persistent platform stack provides the shared network, private name resolution, Key Vault for test credentials and Log Analytics workspace described in [test environment sections 12.5 and 12.6](../../docs/12-test-environment.md#125-tier-a-design). Service Bus Premium, Container Registry Premium, the build runner, firewall and VPN gateways are separate work packages.

## Modules and parameters

`main.bicep` is scoped to the platform resource group. Its required parameters are:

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

`keyVaultSoftDeleteDays` defaults to 7. `keyVaultPurgeProtection` is required: the test parameter file sets it to `false` for final cleanup, and production parameter files must set it to `true`. Parameters contain no credentials.

`modules/network.bicep` deploys the platform virtual network, three network security groups, the build subnet NAT gateway and public IP, and the DNS Private Resolver. All subnets disable default outbound access. Only the build subnet has a NAT gateway. The private endpoint subnet permits HTTPS and AMQP from virtual network peers. The resolver subnet permits TCP and UDP DNS from those peers. The build subnet and resolver subnet deny inbound internet traffic and all other inbound traffic.

`modules/dns.bicep` creates and links the eight shared service private DNS zones without auto-registration. Private endpoints in this and later layers register through private DNS zone groups. The resolver inbound endpoint has a static IP in `snet-dns-inbound`; that address is the DNS server for cloud and site networks.

`modules/keyvault.bicep` deploys an Azure RBAC-enabled Key Vault with public network access disabled, deny-by-default network rules, soft delete and a private endpoint registered in `privatelink.vaultcore.azure.net`.

`modules/monitoring.bicep` deploys a Log Analytics workspace with 30-day retention and a 1 GB daily ingestion cap. Public ingestion and query access are enabled for hosted-runner test-result queries; Microsoft Entra ID controls access.

All Azure Verified Module versions are pinned in [`bom.yaml`](../bom.yaml).

## Outputs

`main.bicep` exposes the virtual network ID and name, private endpoint subnet ID and prefix, build subnet ID, resolver inbound IP, private DNS zone IDs keyed by zone name, Key Vault ID and name, Log Analytics workspace ID and customer ID, and the generation-specific suffix. No secret values are outputs.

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
| `Microsoft.ContainerRegistry/registries/importImage/action` and `Microsoft.ContainerRegistry/registries/generateCredentials/action` | Import run images and obtain the short-lived registry credentials required by the build |
| `Microsoft.KeyVault/vaults/secrets/write` | Store test credentials in the platform vault; secret values are never output |

The excluded actions permit run-level operations without changing the stack's protected resource definitions. The pipeline identity is not an excluded principal.

## Commands

- `/azure platform-whatif` previews the platform template with the current stack generation, or a new generation if the stack does not yet exist.
- `/azure platform-up` reuses or creates a generation, updates the protected stack, and prints its duration and output names without resource identifiers.
- `/azure platform-down` refuses while `cp-cloud` or a `cp-site-*` stack exists. Remove those dependent stacks first. It then deletes `cp-platform` and lists any remaining resources tagged `layer=platform`. Soft-deleted resources remain until the final cleanup.

## Indicative cost

The network, resolver, private DNS zones, Key Vault private endpoint and low-volume Log Analytics usage are expected to cost roughly US$10 to US$15 per day, depending on region and ingestion. This excludes Service Bus Premium, Container Registry Premium, the build runner, and optional firewall or VPN resources. Confirm a dated estimate in the Azure pricing calculator for the selected region.

---

Reviewed and curated with the help of AI.
