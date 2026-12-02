targetScope = 'resourceGroup'

param keyVaultName string
param secretName string
param principalId string
param principalName string
param run string

var keyVaultSecretsUserRole = '4633458b-17de-408a-b874-0445c86b69e6'

resource secret 'Microsoft.KeyVault/vaults/secrets@2025-05-01' existing = {
  name: '${keyVaultName}/${secretName}'
}

// This extension role assignment is scoped to one secret, never to the vault.
resource secretReader 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  name: guid(secret.id, principalName, run, keyVaultSecretsUserRole)
  scope: secret
  properties: {
    principalId: principalId
    principalType: 'ServicePrincipal'
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', keyVaultSecretsUserRole)
  }
}
