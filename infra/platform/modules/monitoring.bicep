@description('Required. Azure region for the Log Analytics workspace.')
param location string

@description('Required. Platform name prefix.')
param namePrefix string

@description('Required. Generation-specific resource suffix.')
param suffix string

@description('Required. Resource tags.')
param tags object

@description('Required. Resource ID of the private endpoint subnet.')
param privateEndpointSubnetId string

@description('Required. Resource IDs of the Azure Monitor private DNS zones.')
param privateDnsZoneIds object

module logAnalytics 'br/public:avm/res/operational-insights/workspace:0.9.1' = {
  name: 'platform-log-analytics-${suffix}'
  params: {
    dailyQuotaGb: 1
    dataRetention: 30
    enableTelemetry: false
    location: location
    name: 'log-${namePrefix}-${suffix}'
    publicNetworkAccessForIngestion: 'Enabled'
    publicNetworkAccessForQuery: 'Enabled'
    tags: tags
  }
}

resource azureMonitorWorkspace 'Microsoft.Monitor/accounts@2025-10-03' = {
  name: 'amw-${namePrefix}-${suffix}'
  location: location
  properties: {
    publicNetworkAccess: 'Enabled'
  }
  tags: tags
}

resource applicationInsights 'Microsoft.Insights/components@2020-02-02' = {
  name: 'appi-${namePrefix}-${suffix}'
  location: location
  kind: 'web'
  properties: any({
    Application_Type: 'web'
    AzureMonitorWorkspaceIngestionMode: 'NotOptedIn'
    DisableLocalAuth: true
    Flow_Type: 'Bluefield'
    IngestionMode: 'LogAnalytics'
    Request_Source: 'rest'
    WorkspaceResourceId: logAnalytics.outputs.resourceId
    publicNetworkAccessForIngestion: 'Disabled'
    publicNetworkAccessForQuery: 'Enabled'
  })
  tags: tags
}

resource failureAnomalies 'Microsoft.AlertsManagement/smartDetectorAlertRules@2021-04-01' = {
  name: 'Failure Anomalies - ${applicationInsights.name}'
  location: 'global'
  properties: {
    description: 'Failure Anomalies notifies you of an unusual rise in the rate of failed HTTP requests or dependency calls.'
    state: 'Enabled'
    severity: 'Sev2'
    frequency: 'PT1M'
    detector: {
      id: 'FailureAnomaliesDetector'
    }
    scope: [
      applicationInsights.id
    ]
    actionGroups: {
      groupIds: []
    }
  }
  tags: tags
}

resource dataCollectionEndpoint 'Microsoft.Insights/dataCollectionEndpoints@2024-03-11' = {
  name: 'dce-${namePrefix}-${suffix}'
  location: location
  properties: {
    description: 'Private OTLP ingestion endpoint for platform telemetry.'
    networkAcls: {
      publicNetworkAccess: 'Disabled'
    }
  }
  tags: tags
}

resource dataCollectionRule 'Microsoft.Insights/dataCollectionRules@2024-03-11' = {
  name: 'dcr-${namePrefix}-${suffix}'
  location: location
  properties: {
    dataCollectionEndpointId: dataCollectionEndpoint.id
    description: 'Routes direct OTLP telemetry to platform monitoring workspaces.'
    directDataSources: {
      otelLogs: [
        {
          enrichWithResourceAttributes: [
            '*'
          ]
          enrichWithReference: 'applicationInsightsResource'
          name: 'otelLogsDataSourceDirect'
          replaceResourceIdWithReference: true
          streams: [
            'Microsoft-OTel-Logs'
          ]
        }
      ]
      otelMetrics: [
        {
          enrichWithResourceAttributes: [
            '*'
          ]
          enrichWithReference: 'applicationInsightsResource'
          name: 'otelMetricsDataSourceDirect'
          streams: [
            'Custom-Metrics-Otel'
          ]
        }
      ]
      otelTraces: [
        {
          enrichWithResourceAttributes: [
            '*'
          ]
          enrichWithReference: 'applicationInsightsResource'
          name: 'otelTracesDataSourceDirect'
          replaceResourceIdWithReference: true
          streams: [
            'Microsoft-OTel-Traces-Spans'
            'Microsoft-OTel-Traces-Events'
            'Microsoft-OTel-Traces-Resources'
          ]
        }
      ]
    }
    destinations: {
      logAnalytics: [
        {
          name: 'platformLogAnalytics'
          workspaceResourceId: logAnalytics.outputs.resourceId
        }
      ]
      monitoringAccounts: [
        {
          accountResourceId: azureMonitorWorkspace.id
          name: 'platformAzureMonitorWorkspace'
        }
      ]
    }
    dataFlows: [
      {
        destinations: [
          'platformAzureMonitorWorkspace'
        ]
        streams: [
          'Custom-Metrics-Otel'
        ]
      }
      {
        destinations: [
          'platformLogAnalytics'
        ]
        streams: [
          'Microsoft-OTel-Logs'
          'Microsoft-OTel-Traces-Spans'
          'Microsoft-OTel-Traces-Events'
          'Microsoft-OTel-Traces-Resources'
        ]
      }
    ]
    references: {
      applicationInsights: [
        {
          name: 'applicationInsightsResource'
          resourceId: applicationInsights.id
        }
      ]
    }
  }
  tags: tags
}

resource privateLinkScope 'Microsoft.Insights/privateLinkScopes@2021-09-01' = {
  name: 'ampls-${namePrefix}-${suffix}'
  location: 'global'
  properties: {
    accessModeSettings: {
      ingestionAccessMode: 'Open'
      queryAccessMode: 'Open'
    }
  }
  dependsOn: [
    logAnalytics
    azureMonitorWorkspace
    applicationInsights
    dataCollectionEndpoint
    dataCollectionRule
  ]
  tags: tags
}

resource logAnalyticsScopedResource 'Microsoft.Insights/privateLinkScopes/scopedResources@2021-09-01' = {
  parent: privateLinkScope
  name: 'platform-log-analytics'
  properties: {
    linkedResourceId: logAnalytics.outputs.resourceId
  }
}

resource dataCollectionEndpointScopedResource 'Microsoft.Insights/privateLinkScopes/scopedResources@2021-09-01' = {
  parent: privateLinkScope
  name: 'platform-data-collection-endpoint'
  properties: {
    linkedResourceId: dataCollectionEndpoint.id
  }
}

resource applicationInsightsScopedResource 'Microsoft.Insights/privateLinkScopes/scopedResources@2021-09-01' = {
  parent: privateLinkScope
  name: 'platform-application-insights'
  properties: {
    linkedResourceId: applicationInsights.id
  }
}

resource privateEndpoint 'Microsoft.Network/privateEndpoints@2025-01-01' = {
  name: 'pe-${namePrefix}-azuremonitor-${suffix}'
  location: location
  properties: {
    privateLinkServiceConnections: [
      {
        name: 'azuremonitor'
        properties: {
          groupIds: [
            'azuremonitor'
          ]
          privateLinkServiceId: privateLinkScope.id
        }
      }
    ]
    subnet: {
      id: privateEndpointSubnetId
    }
  }
  tags: tags
}

var azureMonitorDnsZones = [
  'privatelink.monitor.azure.com'
  'privatelink.oms.opinsights.azure.com'
  'privatelink.ods.opinsights.azure.com'
  'privatelink.agentsvc.azure-automation.net'
  'privatelink.blob.${environment().suffixes.storage}'
]

resource privateEndpointDnsZoneGroup 'Microsoft.Network/privateEndpoints/privateDnsZoneGroups@2025-01-01' = {
  parent: privateEndpoint
  name: 'azuremonitor'
  properties: {
    privateDnsZoneConfigs: [
      for zone in azureMonitorDnsZones: {
        name: replace(zone, '.', '-')
        properties: {
          privateDnsZoneId: privateDnsZoneIds[zone]
        }
      }
    ]
  }
}

output logAnalyticsWorkspaceId string = logAnalytics.outputs.resourceId
output logAnalyticsCustomerId string = logAnalytics.outputs.logAnalyticsWorkspaceId
output telemetryDataCollectionRuleId string = dataCollectionRule.id
output telemetryDataCollectionEndpointId string = dataCollectionEndpoint.id
output telemetryLogsEndpoint string = '${dataCollectionEndpoint.properties.logsIngestion.endpoint}/dataCollectionRules/${dataCollectionRule.properties.immutableId}/streams/Microsoft-OTLP-Logs/otlp/v1/logs'
output telemetryTracesEndpoint string = '${dataCollectionEndpoint.properties.logsIngestion.endpoint}/dataCollectionRules/${dataCollectionRule.properties.immutableId}/streams/Microsoft-OTLP-Traces/otlp/v1/traces'
output telemetryMetricsEndpoint string = '${dataCollectionEndpoint.properties.metricsIngestion.endpoint}/dataCollectionRules/${dataCollectionRule.properties.immutableId}/streams/Custom-Metrics-Otel/otlp/v1/metrics'
output azureMonitorWorkspaceId string = azureMonitorWorkspace.id
output azureMonitorWorkspaceQueryEndpoint string = azureMonitorWorkspace.properties.metrics.prometheusQueryEndpoint
output applicationInsightsId string = applicationInsights.id
