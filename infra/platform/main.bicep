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

@description('Required. Resource tags applied to platform resources.')
param tags object

@description('Number of days to retain soft-deleted Key Vault data.')
@minValue(7)
@maxValue(90)
param keyVaultSoftDeleteDays int = 7

@description('Whether Key Vault purge protection is enabled.')
param keyVaultPurgeProtection bool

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

var suffix = take(uniqueString(resourceGroup().id, 'platform', generation), 8)
module network 'modules/network.bicep' = {
  name: 'platform-network-${suffix}'
  params: {
    addressSpace: addressSpace
    buildSubnetPrefix: buildSubnetPrefix
    location: location
    namePrefix: namePrefix
    privateEndpointSubnetPrefix: privateEndpointSubnetPrefix
    resolverInboundSubnetPrefix: resolverInboundSubnetPrefix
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
