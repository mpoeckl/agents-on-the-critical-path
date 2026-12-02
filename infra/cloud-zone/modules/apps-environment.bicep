targetScope = 'resourceGroup'

param location string
param namePrefix string
param suffix string
param containerAppsSubnetId string
param cloudVnetId string
param platformVnetId string
param logAnalyticsWorkspaceId string
param zoneRedundant bool
param tags object

module environment 'br:mcr.microsoft.com/bicep/avm/res/app/managed-environment:0.16.0' = {
  name: 'cloud-apps-environment'
  params: {
    name: 'cae-${namePrefix}-${suffix}'
    location: location
    tags: tags
    enableTelemetry: false
    infrastructureSubnetResourceId: containerAppsSubnetId
    internal: true
    zoneRedundant: zoneRedundant
    workloadProfiles: [
      {
        name: 'Consumption'
        workloadProfileType: 'Consumption'
      }
    ]
    appLogsConfiguration: {
      destination: 'azure-monitor'
    }
    diagnosticSettings: [
      {
        workspaceResourceId: logAnalyticsWorkspaceId
        logCategoriesAndGroups: [
          {
            category: 'ContainerAppSystemLogs'
          }
        ]
        metricCategories: [
          {
            category: 'AllMetrics'
          }
        ]
      }
    ]
  }
}

resource domain 'Microsoft.Network/privateDnsZones@2024-06-01' = {
  name: environment.outputs.defaultDomain
  location: 'global'
  tags: tags
}

resource records 'Microsoft.Network/privateDnsZones/A@2024-06-01' = [
  for recordName in ['*', '@']: {
    parent: domain
    name: recordName
    properties: {
      TTL: 300
      aRecords: [
        {
          ipv4Address: environment.outputs.staticIp!
        }
      ]
    }
  }
]

resource links 'Microsoft.Network/privateDnsZones/virtualNetworkLinks@2024-06-01' = [
  for (vnetId, index) in [cloudVnetId, platformVnetId]: {
    parent: domain
    name: index == 0 ? 'cloud' : 'platform'
    location: 'global'
    properties: {
      registrationEnabled: false
      virtualNetwork: {
        id: vnetId
      }
    }
  }
]

output appsEnvironmentName string = environment.outputs.name
output appsEnvironmentDefaultDomain string = environment.outputs.defaultDomain
output appsEnvironmentStaticIp string = environment.outputs.staticIp!
