targetScope = 'resourceGroup'

@description('Resource ID of the Arc-connected Kubernetes cluster.')
param clusterResourceId string
@description('Resource ID of the Log Analytics workspace.')
param logAnalyticsWorkspaceId string
@description('Pinned Flux extension version.')
param fluxExtensionVersion string
@description('Pinned Azure Policy extension version; empty omits the extension on a cluster for which the extension service supports no version.')
param policyExtensionVersion string
@description('Pinned Azure Monitor extension version; empty follows the stable release train with minor upgrades until a site reports the version to pin.')
param monitorExtensionVersion string
resource connectedCluster 'Microsoft.Kubernetes/connectedClusters@2026-05-01' existing = {
  name: last(split(clusterResourceId, '/'))
}

var workspaceIdSegments = split(logAnalyticsWorkspaceId, '/')

resource workspace 'Microsoft.OperationalInsights/workspaces@2025-07-01' existing = {
  name: last(workspaceIdSegments)
  scope: resourceGroup(workspaceIdSegments[2], workspaceIdSegments[4])
}

// On an Arc-enabled cluster, the extension agents reach Azure with the extension's own
// system-assigned identity. The Azure CLI adds it by default; a template must declare it,
// otherwise the cluster identity operator cannot issue the extension's tokens.
resource flux 'Microsoft.KubernetesConfiguration/extensions@2025-03-01' = {
  scope: connectedCluster
  name: 'flux'
  identity: {
    type: 'SystemAssigned'
  }
  properties: {
    extensionType: 'microsoft.flux'
    autoUpgradeMinorVersion: false
    version: fluxExtensionVersion
    configurationSettings: {
      'multiTenancy.enforce': 'true'
    }
  }
}

resource policy 'Microsoft.KubernetesConfiguration/extensions@2025-03-01' = if (!empty(policyExtensionVersion)) {
  scope: connectedCluster
  name: 'azurepolicy'
  identity: {
    type: 'SystemAssigned'
  }
  properties: {
    extensionType: 'microsoft.policyinsights'
    autoUpgradeMinorVersion: false
    version: policyExtensionVersion
  }
}

resource monitor 'Microsoft.KubernetesConfiguration/extensions@2025-03-01' = {
  scope: connectedCluster
  name: 'azuremonitor-containers'
  dependsOn: [
    flux
  ]
  identity: {
    type: 'SystemAssigned'
  }
  properties: {
    extensionType: 'microsoft.azuremonitor.containers'
    // A pinned version must be published on this release train. The regional listing of
    // published versions is not available everywhere: with an empty pin the extension follows
    // the train, and ./deploy.sh extension-versions --site <run> shows the installed version to pin.
    releaseTrain: 'stable'
    autoUpgradeMinorVersion: empty(monitorExtensionVersion)
    version: empty(monitorExtensionVersion) ? null : monitorExtensionVersion
    configurationSettings: {
      'amalogs.useAADAuth': 'true'
      logAnalyticsWorkspaceResourceID: logAnalyticsWorkspaceId
    }
    // The Container insights chart creates its agents only when the workspace ID and a key value
    // are set. With managed identity authentication the key is not used, so the Azure CLI
    // (k8s-extension, ContainerInsights.py) sets the placeholder '<not_used>' and the workspace
    // ID as protected settings; the template does the same, so no workspace key reaches the
    // cluster.
    configurationProtectedSettings: {
      'amalogs.secret.wsid': workspace.properties.customerId
      'amalogs.secret.key': '<not_used>'
    }
  }
}

output names array = concat([flux.name], empty(policyExtensionVersion) ? [] : ['azurepolicy'], [monitor.name])
