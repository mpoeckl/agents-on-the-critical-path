targetScope = 'resourceGroup'

@description('Required. Azure region for the platform resources.')
param location string

@description('Required. Prefix used in platform resource names.')
param namePrefix string

@description('Required. Six-character lowercase hexadecimal platform generation, prefixed with g.')
@minLength(7)
@maxLength(7)
param generation string

@description('Required. Address space of the platform virtual network.')
param addressSpace string

@description('Required. Address prefix of the private endpoint subnet.')
param privateEndpointSubnetPrefix string

@description('Required. Address prefix of the build subnet.')
param buildSubnetPrefix string

@description('Required. Address prefix of the DNS resolver inbound subnet.')
param resolverInboundSubnetPrefix string

@description('Required. Whether to deploy the optional fidelity network edge.')
param fidelityEdge bool

@description('Required. Address prefix of AzureFirewallSubnet when the fidelity edge is enabled.')
param firewallSubnetPrefix string

@description('Required. Address prefix of GatewaySubnet when the fidelity edge is enabled.')
param gatewaySubnetPrefix string

@description('Required. Address space of the fidelity site networks.')
param fidelitySiteAddressSpace string

@description('Availability zones for Azure Firewall. An empty array disables zone redundancy.')
param firewallAvailabilityZones int[] = []

@description('Required. Resource tags applied to platform resources.')
param tags object

@description('Number of days to retain soft-deleted Key Vault data.')
@minValue(7)
@maxValue(90)
param keyVaultSoftDeleteDays int = 7

@description('Whether Key Vault purge protection is enabled.')
param keyVaultPurgeProtection bool

@description('Whether Key Vault template deployments can resolve secure parameters.')
param keyVaultTemplateDeployment bool = false

@description('Number of Premium Service Bus messaging units.')
@allowed([
  1
  2
  4
  8
  16
])
param serviceBusCapacity int = 1

@description('Repository scopes that the site pull token can read.')
param pullTokenRepositories string[]

@description('Required. Size of the build machine.')
param buildMachineSize string

@description('Required. Explicit marketplace image reference for the build machine.')
param buildMachineImage {
  publisher: string
  offer: string
  sku: string
  version: string
}

func ipv4Number(address string) int => reduce(split(address, '.'), 0, (total, octet) => total * 256 + int(octet))

func prefixIsCanonicalIpv4(prefix string, minimumPrefixLength int) bool =>
  length(split(prefix, '/')) == 2 && parseCidr(prefix).cidr <= minimumPrefixLength && length(split(
    parseCidr(prefix).network,
    '.'
  )) == 4 && split(prefix, '/')[0] == parseCidr(prefix).network

func prefixStart(prefix string) int => ipv4Number(parseCidr(prefix).network)

func prefixEnd(prefix string) int => ipv4Number(parseCidr(prefix).broadcast)

func prefixesOverlap(left string, right string) bool =>
  prefixStart(left) <= prefixEnd(right) && prefixStart(right) <= prefixEnd(left)

func prefixIsContained(outer string, inner string) bool =>
  prefixStart(inner) >= prefixStart(outer) && prefixEnd(inner) <= prefixEnd(outer)

var fidelityPrefixChecks = [
  prefixIsCanonicalIpv4(firewallSubnetPrefix, 26)
  prefixIsCanonicalIpv4(gatewaySubnetPrefix, 27)
  prefixIsContained(addressSpace, firewallSubnetPrefix)
  prefixIsContained(addressSpace, gatewaySubnetPrefix)
  !prefixesOverlap(firewallSubnetPrefix, gatewaySubnetPrefix)
  !prefixesOverlap(firewallSubnetPrefix, privateEndpointSubnetPrefix)
  !prefixesOverlap(firewallSubnetPrefix, buildSubnetPrefix)
  !prefixesOverlap(firewallSubnetPrefix, resolverInboundSubnetPrefix)
  !prefixesOverlap(gatewaySubnetPrefix, privateEndpointSubnetPrefix)
  !prefixesOverlap(gatewaySubnetPrefix, buildSubnetPrefix)
  !prefixesOverlap(gatewaySubnetPrefix, resolverInboundSubnetPrefix)
]
var fidelityPrefixIsValid = reduce(fidelityPrefixChecks, true, (valid, check) => valid && check)
var fidelityEdgeEnabled = fidelityEdge
  ? (fidelityPrefixIsValid
      ? true
      : fail('Fidelity edge subnet prefixes must be canonical IPv4 ranges inside addressSpace and must not overlap any platform subnet. Azure Firewall requires /26 or larger and VPN Gateway requires /27 or larger.'))
  : false

var suffix = take(uniqueString(resourceGroup().id, 'platform', generation), 8)
module network 'modules/network.bicep' = {
  name: 'platform-network-${suffix}'
  params: {
    addressSpace: addressSpace
    buildSubnetPrefix: buildSubnetPrefix
    fidelityEdge: fidelityEdgeEnabled
    firewallSubnetPrefix: firewallSubnetPrefix
    gatewaySubnetPrefix: gatewaySubnetPrefix
    location: location
    namePrefix: namePrefix
    privateEndpointSubnetPrefix: privateEndpointSubnetPrefix
    resolverInboundSubnetPrefix: resolverInboundSubnetPrefix
    suffix: suffix
    tags: tags
  }
}

module edge 'modules/edge.bicep' = if (fidelityEdgeEnabled) {
  name: 'platform-fidelity-edge-${suffix}'
  params: {
    firewallAvailabilityZones: firewallAvailabilityZones
    fidelitySiteAddressSpace: fidelitySiteAddressSpace
    location: location
    namePrefix: namePrefix
    platformVnetId: network.outputs.platformVnetId
    suffix: suffix
    tags: tags
  }
}

module dns 'modules/dns.bicep' = {
  name: 'platform-dns-${suffix}'
  params: {
    namePrefix: namePrefix
    suffix: suffix
    tags: tags
    virtualNetworkId: network.outputs.platformVnetId
  }
}

module keyVault 'modules/keyvault.bicep' = {
  name: 'platform-keyvault-${suffix}'
  params: {
    buildIdentityPrincipalId: buildIdentity.outputs.principalId
    keyVaultPurgeProtection: keyVaultPurgeProtection
    keyVaultTemplateDeployment: keyVaultTemplateDeployment
    keyVaultSoftDeleteDays: keyVaultSoftDeleteDays
    location: location
    namePrefix: namePrefix
    privateDnsZoneId: dns.outputs.privateDnsZoneIds['privatelink.vaultcore.azure.net']
    privateEndpointSubnetId: network.outputs.privateEndpointSubnetId
    suffix: suffix
    tags: tags
  }
}

module buildIdentity 'modules/build-identity.bicep' = {
  name: 'platform-build-identity-${suffix}'
  params: {
    location: location
    namePrefix: namePrefix
    suffix: suffix
    tags: tags
  }
}

module buildMachine 'modules/build-machine.bicep' = {
  name: 'platform-build-machine-${suffix}'
  params: {
    buildIdentityId: buildIdentity.outputs.identityId
    buildMachineImage: buildMachineImage
    buildMachineSize: buildMachineSize
    buildSubnetId: network.outputs.buildSubnetId
    location: location
    namePrefix: namePrefix
    tags: tags
  }
}

module serviceBus 'modules/servicebus.bicep' = {
  name: 'platform-servicebus-${suffix}'
  params: {
    location: location
    namePrefix: namePrefix
    privateDnsZoneId: dns.outputs.privateDnsZoneIds['privatelink.servicebus.windows.net']
    privateEndpointSubnetId: network.outputs.privateEndpointSubnetId
    serviceBusCapacity: serviceBusCapacity
    suffix: suffix
    tags: tags
  }
}

module registry 'modules/registry.bicep' = {
  name: 'platform-registry-${suffix}'
  params: {
    buildIdentityPrincipalId: buildIdentity.outputs.principalId
    location: location
    namePrefix: namePrefix
    privateDnsZoneId: dns.outputs.privateDnsZoneIds['privatelink.azurecr.io']
    privateEndpointSubnetId: network.outputs.privateEndpointSubnetId
    pullTokenRepositories: pullTokenRepositories
    suffix: suffix
    tags: tags
  }
}

module monitoring 'modules/monitoring.bicep' = {
  name: 'platform-monitoring-${suffix}'
  params: {
    location: location
    namePrefix: namePrefix
    privateDnsZoneIds: dns.outputs.privateDnsZoneIds
    privateEndpointSubnetId: network.outputs.privateEndpointSubnetId
    suffix: suffix
    tags: tags
  }
}

@description('Resource ID of the platform virtual network.')
output platformVnetId string = network.outputs.platformVnetId

@description('Name of the platform virtual network.')
output platformVnetName string = network.outputs.platformVnetName

@description('Resource ID of the private endpoint subnet.')
output privateEndpointSubnetId string = network.outputs.privateEndpointSubnetId

@description('Address prefix of the private endpoint subnet.')
output privateEndpointPrefix string = privateEndpointSubnetPrefix

@description('Resource ID of the build subnet.')
output buildSubnetId string = network.outputs.buildSubnetId

@description('Private IP address of the DNS resolver inbound endpoint.')
output resolverInboundIp string = network.outputs.resolverInboundIp

@description('Resource IDs of the platform private DNS zones, keyed by zone name.')
output privateDnsZoneIds object = dns.outputs.privateDnsZoneIds

@description('Resource ID of the platform Key Vault.')
output keyVaultId string = keyVault.outputs.keyVaultId

@description('Name of the platform Key Vault.')
output keyVaultName string = keyVault.outputs.keyVaultName

@description('Resource ID of the platform telemetry data collection rule.')
output telemetryDataCollectionRuleId string = monitoring.outputs.telemetryDataCollectionRuleId

@description('Resource ID of the platform telemetry data collection endpoint.')
output telemetryDataCollectionEndpointId string = monitoring.outputs.telemetryDataCollectionEndpointId

@description('Logs endpoint for direct OTLP ingestion.')
output telemetryLogsEndpoint string = monitoring.outputs.telemetryLogsEndpoint

@description('Traces endpoint for direct OTLP ingestion.')
output telemetryTracesEndpoint string = monitoring.outputs.telemetryTracesEndpoint

@description('Metrics endpoint for direct OTLP ingestion.')
output telemetryMetricsEndpoint string = monitoring.outputs.telemetryMetricsEndpoint

@description('Resource ID of the platform Azure Monitor workspace.')
output azureMonitorWorkspaceId string = monitoring.outputs.azureMonitorWorkspaceId

@description('Prometheus query endpoint of the platform Azure Monitor workspace.')
output azureMonitorWorkspaceQueryEndpoint string = monitoring.outputs.azureMonitorWorkspaceQueryEndpoint

@description('Resource ID of the platform Application Insights component.')
output applicationInsightsId string = monitoring.outputs.applicationInsightsId

@description('Resource ID of the platform Service Bus namespace.')
output serviceBusNamespaceId string = serviceBus.outputs.namespaceId

@description('Service Bus namespace host name.')
output serviceBusHost string = serviceBus.outputs.host

@description('Resource IDs of the Service Bus queues keyed by queue name.')
output queueIds object = serviceBus.outputs.queueIds

@description('Resource ID of the platform Container Registry.')
output registryId string = registry.outputs.registryId

@description('Container Registry login server.')
output registryLoginServer string = registry.outputs.registryLoginServer

@description('Container Registry regional data endpoint host.')
output registryDataHost string = registry.outputs.registryDataHost

@description('Name of the site pull token.')
output pullTokenName string = registry.outputs.pullTokenName

@description('Resource ID of the build machine managed identity.')
output buildIdentityId string = buildIdentity.outputs.identityId

@description('Principal ID of the build machine managed identity.')
output buildIdentityPrincipalId string = buildIdentity.outputs.principalId

@description('Client ID of the build machine managed identity.')
output buildIdentityClientId string = buildIdentity.outputs.clientId

@description('Name of the build machine.')
output buildMachineName string = buildMachine.outputs.name

@description('Name of the release signing key.')
output releaseSigningKeyName string = 'release-signing'

@description('Name of the platform signing key.')
output platformSigningKeyName string = 'platform-signing'

@description('Resource ID of the platform Log Analytics workspace.')
output logAnalyticsWorkspaceId string = monitoring.outputs.logAnalyticsWorkspaceId

@description('Customer ID of the platform Log Analytics workspace.')
output logAnalyticsCustomerId string = monitoring.outputs.logAnalyticsCustomerId

@description('Generation-specific platform resource suffix.')
output suffix string = suffix

@description('Private IP address of the fidelity Azure Firewall, or empty when the edge is off.')
output firewallPrivateIp string = edge.?outputs.firewallPrivateIp ?? ''

@description('Explicit proxy URL for fidelity sites, or empty when the edge is off.')
output explicitProxyUrl string = edge.?outputs.explicitProxyUrl ?? ''

@description('Resource ID of the platform VPN gateway, or empty when the edge is off.')
output vpnGatewayId string = edge.?outputs.vpnGatewayId ?? ''
