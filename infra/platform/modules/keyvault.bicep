@description('Required. Azure region for the Key Vault.')
param location string

@description('Required. Platform name prefix.')
param namePrefix string

@description('Required. Generation-specific resource suffix.')
param suffix string

@description('Required. Resource tags.')
param tags object

@description('Required. Private endpoint subnet resource ID.')
param privateEndpointSubnetId string

@description('Required. Private DNS zone resource ID for Key Vault.')
param privateDnsZoneId string

@description('Required. Number of days to retain soft-deleted Key Vault data.')
param keyVaultSoftDeleteDays int

@description('Required. Whether Key Vault purge protection is enabled.')
param keyVaultPurgeProtection bool

@description('Required. Principal ID of the build machine identity.')
param buildIdentityPrincipalId string

module keyVault 'br/public:avm/res/key-vault/vault:0.9.0' = {
  name: 'platform-key-vault-${suffix}'
  params: {
    enablePurgeProtection: keyVaultPurgeProtection
    enableRbacAuthorization: true
    enableSoftDelete: true
    enableTelemetry: false
    enableVaultForDeployment: false
    enableVaultForDiskEncryption: false
    enableVaultForTemplateDeployment: false
    keys: [
      {
        curveName: 'P-256'
        keyOps: [
          'sign'
          'verify'
        ]
        kty: 'EC'
        name: 'release-signing'
        // The key module refuses a key without a rotation policy (InvalidKeyRotationPolicy:
        // 'lifetimeActions' is null). The policy only notifies before an expiry and gives a
        // rotated version two years; rotation stays manual, with a new release of the public key.
        rotationPolicy: {
          attributes: {
            expiryTime: 'P2Y'
          }
          lifetimeActions: [
            {
              action: {
                type: 'Notify'
              }
              trigger: {
                timeBeforeExpiry: 'P30D'
              }
            }
          ]
        }
        roleAssignments: [
          {
            principalId: buildIdentityPrincipalId
            principalType: 'ServicePrincipal'
            roleDefinitionIdOrName: 'Key Vault Crypto User'
          }
        ]
      }
      {
        curveName: 'P-256'
        keyOps: [
          'sign'
          'verify'
        ]
        kty: 'EC'
        name: 'platform-signing'
        // The key module refuses a key without a rotation policy (InvalidKeyRotationPolicy:
        // 'lifetimeActions' is null). The policy only notifies before an expiry and gives a
        // rotated version two years; rotation stays manual, with a new release of the public key.
        rotationPolicy: {
          attributes: {
            expiryTime: 'P2Y'
          }
          lifetimeActions: [
            {
              action: {
                type: 'Notify'
              }
              trigger: {
                timeBeforeExpiry: 'P30D'
              }
            }
          ]
        }
        roleAssignments: [
          {
            principalId: buildIdentityPrincipalId
            principalType: 'ServicePrincipal'
            roleDefinitionIdOrName: 'Key Vault Crypto User'
          }
        ]
      }
    ]
    location: location
    name: 'kv-${namePrefix}-${suffix}'
    networkAcls: {
      bypass: 'None'
      defaultAction: 'Deny'
    }
    privateEndpoints: [
      {
        name: 'pe-kv-${namePrefix}-${suffix}'
        privateDnsZoneGroup: {
          privateDnsZoneGroupConfigs: [
            {
              privateDnsZoneResourceId: privateDnsZoneId
            }
          ]
        }
        service: 'vault'
        subnetResourceId: privateEndpointSubnetId
      }
    ]
    publicNetworkAccess: 'Disabled'
    softDeleteRetentionInDays: keyVaultSoftDeleteDays
    tags: tags
  }
}

output keyVaultId string = keyVault.outputs.resourceId
output keyVaultName string = keyVault.outputs.name
