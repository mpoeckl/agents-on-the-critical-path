targetScope = 'resourceGroup'

param location string
param namePrefix string
param suffix string
param containerAppsSubnetId string
param platformVnetId string
param logAnalyticsWorkspaceId string
param zoneRedundant bool
param tags object

module environment 'br:mcr.microsoft.com/bicep/avm/res/app/managed-environment:0.16.0' = {
  name: 'cloud-apps-managed-environment'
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

module dns 'apps-dns.bicep' = {
  name: 'cloud-apps-dns'
  params: {
    defaultDomain: environment.outputs.defaultDomain
    staticIp: environment.outputs.staticIp!
    platformVnetId: platformVnetId
    tags: tags
  }
}

output appsEnvironmentName string = environment.outputs.name
output appsEnvironmentDefaultDomain string = environment.outputs.defaultDomain
output appsEnvironmentStaticIp string = environment.outputs.staticIp!
