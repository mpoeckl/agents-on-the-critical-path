targetScope = 'resourceGroup'

param location string
param namePrefix string
param suffix string
param tags object
@allowed([
  'identities'
  'cloud-roles'
  'platform-roles'
])
param mode string
param registryId string
param queueIds object
param openAiAccountId string
param contentSafetyAccountId string
param principals object
param sqlAdminPrincipalId string
param telemetryCollectorPrincipalId string
param telemetryDataCollectionRuleId string

var units = [
  'workflow-host'
  'exchange-relay'
  'partner-exchange'
  'notification-service'
]

resource telemetryCollectorMetricsRole 'Microsoft.Authorization/roleAssignments@2022-04-01' = if (mode == 'platform-roles') {
  scope: telemetryDataCollectionRule
  name: guid(telemetryDataCollectionRule.id, telemetryCollectorPrincipalId, monitoringMetricsPublisher)
  properties: {
    roleDefinitionId: monitoringMetricsPublisher
    principalId: telemetryCollectorPrincipalId
    principalType: 'ServicePrincipal'
  }
}

var acrPull = subscriptionResourceId('Microsoft.Authorization/roleDefinitions', '7f951dda-4ed3-4680-a7ca-43fe172d538d')
var monitoringMetricsPublisher = subscriptionResourceId('Microsoft.Authorization/roleDefinitions', '3913510d-42f4-4e42-8a64-420c390055eb')
var receiver = subscriptionResourceId('Microsoft.Authorization/roleDefinitions', '4f6d3b9b-027b-4f4c-9142-0e5a2a2247e0')
var sender = subscriptionResourceId('Microsoft.Authorization/roleDefinitions', '69a216fc-b8fb-44d8-bc22-1f3c2cd27a39')
var cognitiveUser = subscriptionResourceId('Microsoft.Authorization/roleDefinitions', 'a97b65f3-24c7-4388-baec-2e87135dc908')
var openAiUser = subscriptionResourceId('Microsoft.Authorization/roleDefinitions', '5e0bd9bd-7b93-4f28-af87-19fc36ad61bd')

module identities 'br:mcr.microsoft.com/bicep/avm/res/managed-identity/user-assigned-identity:0.6.0' = [
  for unit in units: if (mode == 'identities') {
    name: 'identity-${unit}'
    params: {
      name: 'id-${namePrefix}-${unit}-${suffix}'
      location: location
      tags: tags
      enableTelemetry: false
    }
  }
]

module telemetryCollectorIdentity 'br:mcr.microsoft.com/bicep/avm/res/managed-identity/user-assigned-identity:0.6.0' = if (mode == 'identities') {
  name: 'identity-telemetry-collector'
  params: {
    name: 'id-${namePrefix}-telemetry-collector-${suffix}'
    location: location
    tags: tags
    enableTelemetry: false
  }
}

resource openAi 'Microsoft.CognitiveServices/accounts@2025-06-01' existing = {
  name: last(split(openAiAccountId, '/'))
}

resource telemetryDataCollectionRule 'Microsoft.Insights/dataCollectionRules@2024-03-11' existing = {
  name: last(split(telemetryDataCollectionRuleId, '/'))
}

resource contentSafety 'Microsoft.CognitiveServices/accounts@2025-06-01' existing = {
  name: last(split(contentSafetyAccountId, '/'))
}

resource workflowOpenAiRole 'Microsoft.Authorization/roleAssignments@2022-04-01' = if (mode == 'cloud-roles') {
  scope: openAi
  name: guid(openAi.id, principals['workflow-host'].principalId, openAiUser)
  properties: {
    roleDefinitionId: openAiUser
    principalId: principals['workflow-host'].principalId
    principalType: 'ServicePrincipal'
  }
}

resource workflowSafetyRole 'Microsoft.Authorization/roleAssignments@2022-04-01' = if (mode == 'cloud-roles') {
  scope: contentSafety
  name: guid(contentSafety.id, principals['workflow-host'].principalId, cognitiveUser)
  properties: {
    roleDefinitionId: cognitiveUser
    principalId: principals['workflow-host'].principalId
    principalType: 'ServicePrincipal'
  }
}

resource registry 'Microsoft.ContainerRegistry/registries@2025-11-01' existing = {
  name: last(split(registryId, '/'))
}

var registryPrincipals = mode == 'platform-roles' ? [
  principals['workflow-host'].principalId
  principals['exchange-relay'].principalId
  principals['partner-exchange'].principalId
  principals['notification-service'].principalId
  telemetryCollectorPrincipalId
  sqlAdminPrincipalId
] : []

resource registryRoles 'Microsoft.Authorization/roleAssignments@2022-04-01' = [
  for principalId in registryPrincipals: {
    scope: registry
    name: guid(registry.id, principalId, acrPull)
    properties: {
      roleDefinitionId: acrPull
      principalId: principalId
      principalType: 'ServicePrincipal'
    }
  }
]

var queues = mode == 'platform-roles' ? filter(items(queueIds), queue => startsWith(queue.key, 'l2c-') || startsWith(queue.key, 'c2l-')) : []

resource queueResources 'Microsoft.ServiceBus/namespaces/queues@2026-01-01' existing = [
  for queue in queues: {
    name: '${split(queue.value, '/')[8]}/${last(split(queue.value, '/'))}'
  }
]

resource queueRoles 'Microsoft.Authorization/roleAssignments@2022-04-01' = [
  for (queue, index) in queues: {
    scope: queueResources[index]
    name: guid(queueResources[index].id, principals['exchange-relay'].principalId, startsWith(queue.key, 'l2c-') ? receiver : sender)
    properties: {
      roleDefinitionId: startsWith(queue.key, 'l2c-') ? receiver : sender
      principalId: principals['exchange-relay'].principalId
      principalType: 'ServicePrincipal'
    }
  }
]

output unitIdentities object = mode == 'identities' ? {
  'workflow-host': {
    name: identities[0]!.outputs.name
    clientId: identities[0]!.outputs.clientId
    principalId: identities[0]!.outputs.principalId
    id: identities[0]!.outputs.resourceId
  }
  'exchange-relay': {
    name: identities[1]!.outputs.name
    clientId: identities[1]!.outputs.clientId
    principalId: identities[1]!.outputs.principalId
    id: identities[1]!.outputs.resourceId
  }
  'partner-exchange': {
    name: identities[2]!.outputs.name
    clientId: identities[2]!.outputs.clientId
    principalId: identities[2]!.outputs.principalId
    id: identities[2]!.outputs.resourceId
  }
  'notification-service': {
    name: identities[3]!.outputs.name
    clientId: identities[3]!.outputs.clientId
    principalId: identities[3]!.outputs.principalId
    id: identities[3]!.outputs.resourceId
  }
} : {}

output telemetryCollectorIdentity object = mode == 'identities' ? {
  name: telemetryCollectorIdentity!.outputs.name
  clientId: telemetryCollectorIdentity!.outputs.clientId
  principalId: telemetryCollectorIdentity!.outputs.principalId
  id: telemetryCollectorIdentity!.outputs.resourceId
} : {}
