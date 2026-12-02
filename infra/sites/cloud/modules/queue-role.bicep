targetScope = 'resourceGroup'

param queueId string
param principalId string
param roleDefinitionGuid string

resource queue 'Microsoft.ServiceBus/namespaces/queues@2026-01-01' existing = {
  name: '${split(queueId, '/')[8]}/${split(queueId, '/')[10]}'
}

// This extension role assignment is scoped to one queue, never to the namespace.
resource queueRole 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  name: guid(queueId, principalId, roleDefinitionGuid)
  scope: queue
  properties: {
    principalId: principalId
    principalType: 'ServicePrincipal'
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', roleDefinitionGuid)
  }
}
