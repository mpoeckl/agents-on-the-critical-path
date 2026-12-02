targetScope = 'resourceGroup'

@description('Resource ID of the Arc-connected Kubernetes cluster.')
param clusterResourceId string
@description('Registry hostname allowed by the policy.')
param registry string
@description('Namespaces excluded from the approved-registry policy.')
param excludedNamespaces array
resource connectedCluster 'Microsoft.Kubernetes/connectedClusters@2026-05-01' existing = {
  name: last(split(clusterResourceId, '/'))
}

resource assignment 'Microsoft.Authorization/policyAssignments@2025-11-01' = {
  name: 'approved-registries'
  scope: connectedCluster
  properties: {
    displayName: 'Kubernetes cluster containers should only use allowed images'
    policyDefinitionId: '/providers/Microsoft.Authorization/policyDefinitions/febd0533-8e55-448f-b837-bd0e06f16469'
    parameters: {
      effect: {
        value: 'Deny'
      }
      allowedContainerImagesRegex: {
        value: '^${replace(registry, '.', '\\.')}/.+$'
      }
      excludedNamespaces: {
        value: excludedNamespaces
      }
    }
  }
}
