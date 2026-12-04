@description('Required. Platform name prefix.')
param namePrefix string

@description('Required. Generation-specific resource suffix.')
param suffix string

@description('Required. Resource tags.')
param tags object

@description('Required. Platform virtual network resource ID.')
param virtualNetworkId string

var zones = [
  'privatelink.servicebus.windows.net'
  'privatelink.azurecr.io'
  'privatelink.vaultcore.azure.net'
  'privatelink.blob.${environment().suffixes.storage}'
  'privatelink${environment().suffixes.sqlServerHostname}'
  'privatelink.openai.azure.com'
  'privatelink.cognitiveservices.azure.com'
  'privatelink.azure-api.net'
  'privatelink.monitor.azure.com'
  'privatelink.oms.opinsights.azure.com'
  'privatelink.ods.opinsights.azure.com'
  'privatelink.agentsvc.azure-automation.net'
]

module privateDnsZone 'br/public:avm/res/network/private-dns-zone:0.8.1' = [
  for zone in zones: {
    // Nested deployment names are limited to 64 characters; the zone name comes last.
    name: take('pdns-${suffix}-${replace(zone, '.', '-')}', 64)
    params: {
      enableTelemetry: false
      location: 'global'
      name: zone
      tags: tags
      virtualNetworkLinks: [
        {
          name: 'vnet-${namePrefix}-platform-${suffix}'
          registrationEnabled: false
          virtualNetworkResourceId: virtualNetworkId
        }
      ]
    }
  }
]

output privateDnsZoneIds object = {
  'privatelink.servicebus.windows.net': privateDnsZone[0].outputs.resourceId
  'privatelink.azurecr.io': privateDnsZone[1].outputs.resourceId
  'privatelink.vaultcore.azure.net': privateDnsZone[2].outputs.resourceId
  'privatelink.blob.${environment().suffixes.storage}': privateDnsZone[3].outputs.resourceId
  'privatelink${environment().suffixes.sqlServerHostname}': privateDnsZone[4].outputs.resourceId
  'privatelink.openai.azure.com': privateDnsZone[5].outputs.resourceId
  'privatelink.cognitiveservices.azure.com': privateDnsZone[6].outputs.resourceId
  'privatelink.azure-api.net': privateDnsZone[7].outputs.resourceId
  'privatelink.monitor.azure.com': privateDnsZone[8].outputs.resourceId
  'privatelink.oms.opinsights.azure.com': privateDnsZone[9].outputs.resourceId
  'privatelink.ods.opinsights.azure.com': privateDnsZone[10].outputs.resourceId
  'privatelink.agentsvc.azure-automation.net': privateDnsZone[11].outputs.resourceId
}
