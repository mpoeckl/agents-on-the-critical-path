targetScope = 'resourceGroup'

param location string
param namePrefix string
param run string
param identityMode string
param gatewayPrincipalId string
param oidcIssuerUrl string
param keyVaultId string
param keyVaultName string
param queueIds object
param tags object

var bootstrapName = 'id-${namePrefix}-site-${run}'
var gatewayName = 'id-${namePrefix}-gateway-${run}'
var arcOnboardingRole = 'b7e6dc6d-f1e8-4753-8033-0f276bb0955b'
var serviceBusSenderRole = '69a216fc-b8fb-44d8-bc22-1f3c2cd27a39'
var serviceBusReceiverRole = '090c5cfd-751d-490a-894a-3ce6f1109419'

module bootstrap 'br:mcr.microsoft.com/bicep/avm/res/managed-identity/user-assigned-identity:0.6.0' = {
  name: 'site-bootstrap-identity'
  params: {
    name: bootstrapName
    location: location
    tags: tags
    enableTelemetry: false
  }
}

module gateway 'br:mcr.microsoft.com/bicep/avm/res/managed-identity/user-assigned-identity:0.6.0' = if (identityMode == 'workload-identity') {
  name: 'site-gateway-identity'
  params: {
    name: gatewayName
    location: location
    tags: tags
    enableTelemetry: false
  }
}

resource bootstrapArcRole 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  name: guid(resourceGroup().id, bootstrap.outputs.principalId, arcOnboardingRole)
  properties: {
    principalId: bootstrap.outputs.principalId
    principalType: 'ServicePrincipal'
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', arcOnboardingRole)
  }
}

module registrySecretRole './secret-role.bicep' = {
  name: 'registry-pull-secret-role'
  scope: resourceGroup(split(keyVaultId, '/')[2], split(keyVaultId, '/')[4])
  params: {
    keyVaultName: keyVaultName
    secretName: 'registry-pull-password'
    principalId: bootstrap.outputs.principalId
  }
}

module certificateSecretRole './secret-role.bicep' = if (identityMode == 'certificate') {
  name: 'exchange-certificate-secret-role'
  scope: resourceGroup(split(keyVaultId, '/')[2], split(keyVaultId, '/')[4])
  params: {
    keyVaultName: keyVaultName
    secretName: 'exchange-certificate'
    principalId: bootstrap.outputs.principalId
  }
}

resource gatewayIdentity 'Microsoft.ManagedIdentity/userAssignedIdentities@2024-11-30' existing = {
  name: gatewayName
}

resource gatewayFederatedCredential 'Microsoft.ManagedIdentity/userAssignedIdentities/federatedIdentityCredentials@2024-11-30' = if (identityMode == 'workload-identity' && !empty(oidcIssuerUrl)) {
  parent: gatewayIdentity
  name: 'boundary-gateway'
  properties: {
    issuer: oidcIssuerUrl
    subject: 'system:serviceaccount:boundary-gateway:boundary-gateway'
    audiences: [
      'api://AzureADTokenExchange'
    ]
  }
}

module gatewayQueueRoles './queue-role.bicep' = [for queue in items(queueIds): if (startsWith(queue.key, 'l2c-') || startsWith(queue.key, 'c2l-')) {
  name: 'gateway-queue-role-${replace(queue.key, '-', '')}'
  scope: resourceGroup(split(queue.value, '/')[2], split(queue.value, '/')[4])
  params: {
    queueId: queue.value
    principalId: identityMode == 'workload-identity' ? gateway.outputs.?principalId ?? '' : gatewayPrincipalId
    roleDefinitionGuid: startsWith(queue.key, 'l2c-') ? serviceBusSenderRole : serviceBusReceiverRole
  }
}]

output bootstrapIdentityName string = bootstrapName
output bootstrapIdentityResourceId string = bootstrap.outputs.resourceId
output bootstrapPrincipalId string = bootstrap.outputs.principalId
output gatewayIdentityName string = identityMode == 'workload-identity' ? gatewayName : ''
output gatewayPrincipalId string = identityMode == 'workload-identity' ? gateway.outputs.?principalId ?? '' : ''
output gatewayClientId string = identityMode == 'workload-identity' ? gateway.outputs.?clientId ?? '' : ''
