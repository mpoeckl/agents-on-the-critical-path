@description('Required. Azure region for the Log Analytics workspace.')
param location string

@description('Required. Platform name prefix.')
param namePrefix string

@description('Required. Generation-specific resource suffix.')
param suffix string

@description('Required. Resource tags.')
param tags object

module logAnalytics 'br/public:avm/res/operational-insights/workspace:0.9.1' = {
  name: 'platform-log-analytics-${suffix}'
  params: {
    dailyQuotaGb: '1'
    dataRetention: 30
    enableTelemetry: false
    location: location
    name: 'log-${namePrefix}-${suffix}'
    publicNetworkAccessForIngestion: 'Enabled'
    publicNetworkAccessForQuery: 'Enabled'
    tags: tags
  }
}

output logAnalyticsWorkspaceId string = logAnalytics.outputs.resourceId
output logAnalyticsCustomerId string = logAnalytics.outputs.logAnalyticsWorkspaceId
