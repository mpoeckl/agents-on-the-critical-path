targetScope = 'resourceGroup'

@description('Resource ID of the Arc-connected Kubernetes cluster.')
param clusterResourceId string
@description('Resource ID of the Log Analytics workspace.')
param logAnalyticsWorkspaceId string
@description('Optional resource ID of the data collection endpoint for cluster configuration.')
param dataCollectionEndpointId string = ''
@description('Namespaces whose ContainerLogV2 records are collected.')
param containerLogNamespaces array
@description('Tags applied to monitoring resources.')
param tags object

resource connectedCluster 'Microsoft.Kubernetes/connectedClusters@2026-05-01' existing = {
  name: last(split(clusterResourceId, '/'))
}

// The transformation uses the literal list form of `in` that the Container insights
// transformation examples use; namespace names are DNS labels and need no escaping.
var containerLogFilter = empty(containerLogNamespaces)
  ? 'source | where false'
  : 'source | where PodNamespace in (${join(map(containerLogNamespaces, name => '\'${name}\''), ', ')})'
var containerLogStreams = empty(containerLogNamespaces) ? [] : [
  'Microsoft-ContainerLogV2'
]
var inventoryStreams = [
  'Microsoft-KubeEvents'
  'Microsoft-KubePodInventory'
  'Microsoft-KubeNodeInventory'
  'Microsoft-KubePVInventory'
  'Microsoft-InsightsMetrics'
]

// One rule per cluster: sites that share a resource group must not share a rule, because a
// shared rule would carry one site's data collection endpoint to the other site's agent and
// would be removed together with the stack of the first site that is removed.
resource containerInsights 'Microsoft.Insights/dataCollectionRules@2024-03-11' = {
  name: 'container-insights-${connectedCluster.name}'
  location: resourceGroup().location
  kind: 'Linux'
  properties: {
    dataCollectionEndpointId: empty(dataCollectionEndpointId) ? null : dataCollectionEndpointId
    dataSources: {
      extensions: [
        {
          name: 'ContainerInsightsExtension'
          extensionName: 'ContainerInsights'
          streams: concat(containerLogStreams, inventoryStreams)
          extensionSettings: {
            dataCollectionSettings: {
              interval: '1m'
              namespaceFilteringMode: 'Off'
              enableContainerLogV2: !empty(containerLogNamespaces)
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
    dataFlows: concat(
      empty(containerLogNamespaces)
        ? []
        : [
            {
              streams: containerLogStreams
              destinations: [
                'workspace'
              ]
              transformKql: containerLogFilter
            }
          ],
      [
        {
          streams: inventoryStreams
          destinations: [
            'workspace'
          ]
        }
      ]
    )
  }
  tags: tags
}

resource association 'Microsoft.Insights/dataCollectionRuleAssociations@2024-03-11' = {
  name: 'ContainerInsightsExtension'
  scope: connectedCluster
  properties: {
    dataCollectionRuleId: containerInsights.id
  }
}

resource configurationAccessEndpoint 'Microsoft.Insights/dataCollectionRuleAssociations@2024-03-11' = if (!empty(dataCollectionEndpointId)) {
  name: 'configurationAccessEndpoint'
  scope: connectedCluster
  properties: {
    dataCollectionEndpointId: dataCollectionEndpointId
  }
}
