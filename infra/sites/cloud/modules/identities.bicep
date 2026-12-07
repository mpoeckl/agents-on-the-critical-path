targetScope = 'resourceGroup'

param location string
param namePrefix string
param run string
param identityMode string
param gatewayPrincipalId string
param oidcIssuerUrl string
param keyVaultId string
param keyVaultName string
param profile string
param queueIds object
param tags object

var bootstrapName = 'id-${namePrefix}-site-${run}'
var gatewayName = 'id-${namePrefix}-gateway-${run}'
var telemetryName = 'id-${namePrefix}-telemetry-${run}'
var arcOnboardingRole = '34e09817-6cbe-4d01-b1a2-e0eac5743d41'
var serviceBusSenderRole = '69a216fc-b8fb-44d8-bc22-1f3c2cd27a39'
var serviceBusReceiverRole = '4f6d3b9b-027b-4f4c-9142-0e5a2a2247e0'

module bootstrap 'br:mcr.microsoft.com/bicep/avm/res/managed-identity/user-assigned-identity:0.6.0' = {
  name: 'site-bootstrap-identity-${run}'
  params: {
    name: bootstrapName
    location: location
    tags: tags
    enableTelemetry: false
  }
}

module gateway 'br:mcr.microsoft.com/bicep/avm/res/managed-identity/user-assigned-identity:0.6.0' = if (identityMode == 'workload-identity') {
  name: 'site-gateway-identity-${run}'
  params: {
    name: gatewayName
    location: location
    tags: tags
    enableTelemetry: false
  }
}

module telemetry 'br:mcr.microsoft.com/bicep/avm/res/managed-identity/user-assigned-identity:0.6.0' = if (identityMode == 'workload-identity') {
  name: 'site-telemetry-identity-${run}'
  params: {
    name: telemetryName
    location: location
    tags: tags
    enableTelemetry: false
  }
}

resource bootstrapArcRole 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  name: guid(resourceGroup().id, bootstrapName, arcOnboardingRole)
  properties: {
    principalId: bootstrap.outputs.principalId
    principalType: 'ServicePrincipal'
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', arcOnboardingRole)
  }
}

module registrySecretRole './secret-role.bicep' = {
  name: 'registry-pull-secret-role-${run}'
  scope: resourceGroup(split(keyVaultId, '/')[2], split(keyVaultId, '/')[4])
  params: {
    keyVaultName: keyVaultName
    secretName: 'registry-pull-password'
    principalId: bootstrap.outputs.principalId
    principalName: bootstrapName
    run: run
  }
}

module joinSecretRole './secret-role.bicep' = {
  name: 'site-join-secret-role-${run}'
  scope: resourceGroup(split(keyVaultId, '/')[2], split(keyVaultId, '/')[4])
  params: {
    keyVaultName: keyVaultName
    secretName: 'site-${run}-join'
    principalId: bootstrap.outputs.principalId
    principalName: bootstrapName
    run: run
  }
}

module sqlSecretRole './secret-role.bicep' = if (profile == 'fidelity') {
  name: 'site-sql-secret-role-${run}'
  scope: resourceGroup(split(keyVaultId, '/')[2], split(keyVaultId, '/')[4])
  params: {
    keyVaultName: keyVaultName
    secretName: 'site-${run}-sql'
    principalId: bootstrap.outputs.principalId
    principalName: bootstrapName
    run: run
  }
}

module certificateSecretRole './secret-role.bicep' = if (identityMode == 'certificate') {
  name: 'exchange-certificate-secret-role-${run}'
  scope: resourceGroup(split(keyVaultId, '/')[2], split(keyVaultId, '/')[4])
  params: {
    keyVaultName: keyVaultName
    secretName: 'exchange-certificate'
    principalId: bootstrap.outputs.principalId
    principalName: bootstrapName
    run: run
  }
}

resource gatewayIdentity 'Microsoft.ManagedIdentity/userAssignedIdentities@2024-11-30' existing = {
  name: gatewayName
}

resource gatewayFederatedCredential 'Microsoft.ManagedIdentity/userAssignedIdentities/federatedIdentityCredentials@2024-11-30' = if (identityMode == 'workload-identity' && !empty(oidcIssuerUrl)) {
  parent: gatewayIdentity
  name: 'boundary-gateway-${run}'
  properties: {
    issuer: oidcIssuerUrl
    subject: 'system:serviceaccount:boundary-gateway:boundary-gateway'
    audiences: [
      'api://AzureADTokenExchange'
    ]
  }
  dependsOn: [
    gateway
  ]
}

resource telemetryIdentity 'Microsoft.ManagedIdentity/userAssignedIdentities@2024-11-30' existing = if (identityMode == 'workload-identity') {
  name: telemetryName
}

resource telemetryFederatedCredential 'Microsoft.ManagedIdentity/userAssignedIdentities/federatedIdentityCredentials@2024-11-30' = if (identityMode == 'workload-identity' && !empty(oidcIssuerUrl)) {
  parent: telemetryIdentity
  name: 'telemetry-collector-${run}'
  properties: {
    issuer: oidcIssuerUrl
    subject: 'system:serviceaccount:telemetry-collector:telemetry-collector'
    audiences: [
      'api://AzureADTokenExchange'
    ]
  }
  dependsOn: [
    telemetry
  ]
}

module gatewayQueueRoles './queue-role.bicep' = [for queue in items(queueIds): if (startsWith(queue.key, 'l2c-') || startsWith(queue.key, 'c2l-')) {
  name: 'gateway-queue-role-${run}-${replace(queue.key, '-', '')}'
  scope: resourceGroup(split(queue.value, '/')[2], split(queue.value, '/')[4])
  params: {
    queueId: queue.value
    principalId: identityMode == 'workload-identity' ? gateway!.outputs.?principalId ?? '' : gatewayPrincipalId
    principalName: identityMode == 'workload-identity' ? gatewayName : gatewayPrincipalId
    roleDefinitionGuid: startsWith(queue.key, 'l2c-') ? serviceBusSenderRole : serviceBusReceiverRole
    run: run
  }
}]

output bootstrapIdentityName string = bootstrapName
output bootstrapIdentityResourceId string = bootstrap.outputs.resourceId
output bootstrapPrincipalId string = bootstrap.outputs.principalId
output gatewayIdentityName string = identityMode == 'workload-identity' ? gatewayName : ''
output gatewayPrincipalId string = identityMode == 'workload-identity' ? gateway!.outputs.?principalId ?? '' : ''
output gatewayClientId string = identityMode == 'workload-identity' ? gateway!.outputs.?clientId ?? '' : ''
output telemetryPrincipalId string = identityMode == 'workload-identity' ? telemetry!.outputs.?principalId ?? '' : ''
output telemetryClientId string = identityMode == 'workload-identity' ? telemetry!.outputs.?clientId ?? '' : ''
