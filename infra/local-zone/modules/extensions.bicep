targetScope = 'resourceGroup'

@description('Resource ID of the Arc-connected Kubernetes cluster.')
param clusterResourceId string
@description('Resource ID of the Log Analytics workspace.')
param logAnalyticsWorkspaceId string
@description('Pinned Flux extension version.')
param fluxExtensionVersion string
@description('Pinned Azure Policy extension version.')
param policyExtensionVersion string
@description('Pinned Azure Monitor extension version.')
param monitorExtensionVersion string
resource connectedCluster 'Microsoft.Kubernetes/connectedClusters@2026-05-01' existing = {
  name: last(split(clusterResourceId, '/'))
}

resource flux 'Microsoft.KubernetesConfiguration/extensions@2025-03-01' = {
  scope: connectedCluster
  name: 'flux'
  properties: {
    extensionType: 'microsoft.flux'
    autoUpgradeMinorVersion: false
    version: fluxExtensionVersion
    configurationSettings: {
      'multiTenancy.enforce': 'true'
    }
  }
}

resource policy 'Microsoft.KubernetesConfiguration/extensions@2025-03-01' = {
  scope: connectedCluster
  name: 'azurepolicy'
  properties: {
    extensionType: 'microsoft.policyinsights'
    autoUpgradeMinorVersion: false
    version: policyExtensionVersion
  }
}

resource monitor 'Microsoft.KubernetesConfiguration/extensions@2025-03-01' = {
  scope: connectedCluster
  name: 'azuremonitor-containers'
  properties: {
    extensionType: 'microsoft.azuremonitor.containers'
    // A pinned version of this extension type resolves only on the release train named in lower case.
    releaseTrain: 'stable'
    autoUpgradeMinorVersion: false
    version: monitorExtensionVersion
    configurationSettings: {
      'amalogs.useAADAuth': 'true'
      logAnalyticsWorkspaceResourceID: logAnalyticsWorkspaceId
    }
  }
}

output names array = [
  flux.name
  policy.name
  monitor.name
]
