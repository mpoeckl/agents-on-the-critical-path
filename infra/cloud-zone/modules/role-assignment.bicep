targetScope = 'resourceGroup'

param keyVaultName string
param principalId string

resource vault 'Microsoft.KeyVault/vaults@2025-05-01' existing = {
  name: keyVaultName
}

resource gatewayCertificateSecret 'Microsoft.KeyVault/vaults/secrets@2025-05-01' existing = {
  parent: vault
  name: 'partner-gateway-tls'
}

resource gatewayCertificateRole 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  name: guid(gatewayCertificateSecret.id, principalId, 'Key Vault Secrets User')
  scope: gatewayCertificateSecret
  properties: {
    roleDefinitionId: subscriptionResourceId(
      'Microsoft.Authorization/roleDefinitions',
      '4633458b-17de-408a-b874-0445c86b69e6'
    )
    principalId: principalId
    principalType: 'ServicePrincipal'
  }
}
