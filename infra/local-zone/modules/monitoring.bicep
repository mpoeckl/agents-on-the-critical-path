targetScope = 'resourceGroup'

@description('Resource ID of the Arc-connected Kubernetes cluster.')
param clusterResourceId string
@description('Resource ID of the Log Analytics workspace.')
param logAnalyticsWorkspaceId string
@description('Namespaces whose ContainerLogV2 records are collected.')
param containerLogNamespaces array
@description('Tags applied to monitoring resources.')
param tags object

resource connectedCluster 'Microsoft.Kubernetes/connectedClusters@2026-05-01' existing = {
  name: last(split(clusterResourceId, '/'))
}

var containerLogFilter = empty(containerLogNamespaces)
  ? 'source | where false'
  : 'source | where PodNamespace in (dynamic(${string(containerLogNamespaces)}))'

resource containerInsights 'Microsoft.Insights/dataCollectionRules@2024-03-11' = {
  name: 'container-insights'
  location: resourceGroup().location
  kind: 'Linux'
  properties: {
    dataSources: {
      extensions: [
        {
          name: 'ContainerInsightsExtension'
          extensionName: 'ContainerInsights'
          streams: [
            'Microsoft-ContainerLogV2'
            'Microsoft-KubeEvents'
            'Microsoft-KubePodInventory'
            'Microsoft-KubeNodeInventory'
            'Microsoft-KubePVInventory'
            'Microsoft-InsightsMetrics'
          ]
          extensionSettings: {
            dataCollectionSettings: {
              interval: '1m'
              namespaceFilteringMode: 'Off'
              namespaces: []
              enableContainerLogV2: true
            }
          }
        }
      ]
    }
    destinations: {
      logAnalytics: [
        {
          name: 'workspace'
          workspaceResourceId: logAnalyticsWorkspaceId
        }
      ]
    }
    dataFlows: [
      {
        streams: [
          'Microsoft-ContainerLogV2'
        ]
        destinations: [
          'workspace'
        ]
        transformKql: containerLogFilter
      }
      {
        streams: [
          'Microsoft-KubeEvents'
          'Microsoft-KubePodInventory'
          'Microsoft-KubeNodeInventory'
          'Microsoft-KubePVInventory'
          'Microsoft-InsightsMetrics'
        ]
        destinations: [
          'workspace'
        ]
      }
    ]
  }
  tags: tags
}

resource association 'Microsoft.Insights/dataCollectionRuleAssociations@2024-03-11' = {
  name: 'container-insights'
  scope: connectedCluster
  properties: {
    dataCollectionRuleId: containerInsights.id
  }
}
