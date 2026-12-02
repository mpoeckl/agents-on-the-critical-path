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

@description('Resource ID of the platform Log Analytics workspace.')
output logAnalyticsWorkspaceId string = monitoring.outputs.logAnalyticsWorkspaceId

@description('Customer ID of the platform Log Analytics workspace.')
output logAnalyticsCustomerId string = monitoring.outputs.logAnalyticsCustomerId

@description('Generation-specific platform resource suffix.')
output suffix string = suffix
