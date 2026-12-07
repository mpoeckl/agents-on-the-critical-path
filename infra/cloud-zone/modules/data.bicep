targetScope = 'resourceGroup'

param location string
param namePrefix string
@minLength(3)
param suffix string
param privateEndpointSubnetId string
param privateDnsZoneIds object
param logAnalyticsWorkspaceId string
param sqlSkuName string
param sqlAutoPauseDelayMinutes int
param zoneRedundant bool
param archiveRetentionDays int
param tags object

var sqlServerName = 'sql-${namePrefix}-${suffix}'
var storageAccountName = 'st${replace(toLower(namePrefix), '-', '')}${suffix}'

module sqlAdminIdentity 'br:mcr.microsoft.com/bicep/avm/res/managed-identity/user-assigned-identity:0.6.0' = {
  name: 'sql-admin-identity'
  params: {
    name: 'id-${namePrefix}-sql-admin-${suffix}'
    location: location
    tags: tags
    enableTelemetry: false
  }
}

module sqlServerModule 'br:mcr.microsoft.com/bicep/avm/res/sql/server:0.23.2' = {
  name: 'sql-server'
  params: {
    name: sqlServerName
    location: location
    tags: tags
    administrators: {
      principalType: 'Application'
      login: sqlAdminIdentity.outputs.name
      sid: sqlAdminIdentity.outputs.principalId
      tenantId: subscription().tenantId
      azureADOnlyAuthentication: true
    }
    minimalTlsVersion: '1.2'
    publicNetworkAccess: 'Disabled'
    enableTelemetry: false
  }
}

resource sqlServer 'Microsoft.Sql/servers@2025-08-01-preview' existing = {
  name: sqlServerName
}

resource database 'Microsoft.Sql/servers/databases@2025-08-01-preview' = {
  parent: sqlServer
  name: 'exchange'
  location: location
  sku: {
    name: sqlSkuName
    tier: 'GeneralPurpose'
  }
  properties: {
    autoPauseDelay: sqlAutoPauseDelayMinutes
    minCapacity: json('0.5')
    zoneRedundant: zoneRedundant
    requestedBackupStorageRedundancy: zoneRedundant ? 'Zone' : 'Local'
    createMode: 'Default'
  }
  dependsOn: [sqlServerModule]
}

resource sqlEndpoint 'Microsoft.Network/privateEndpoints@2026-03-01' = {
  name: 'pe-${namePrefix}-sql-${suffix}'
  location: location
  tags: tags
  properties: {
    subnet: {
      id: privateEndpointSubnetId
    }
    privateLinkServiceConnections: [
      {
        name: 'sqlServer'
        properties: {
          privateLinkServiceId: sqlServer.id
          groupIds: ['sqlServer']
        }
      }
    ]
  }
  dependsOn: [sqlServerModule]
}

resource sqlDnsGroup 'Microsoft.Network/privateEndpoints/privateDnsZoneGroups@2026-03-01' = {
  parent: sqlEndpoint
  name: 'default'
  properties: {
    privateDnsZoneConfigs: [
      {
        name: 'sql'
        properties: {
          privateDnsZoneId: privateDnsZoneIds['privatelink${environment().suffixes.sqlServerHostname}']
        }
      }
    ]
  }
}

module storageModule 'br:mcr.microsoft.com/bicep/avm/res/storage/storage-account:0.33.3' = {
  name: 'archive-storage'
  params: {
    name: storageAccountName
    location: location
    tags: tags
    kind: 'StorageV2'
    skuName: zoneRedundant ? 'Standard_ZRS' : 'Standard_LRS'
    allowSharedKeyAccess: false
    allowBlobPublicAccess: false
    publicNetworkAccess: 'Disabled'
    supportsHttpsTrafficOnly: true
    minimumTlsVersion: 'TLS1_2'
    networkAcls: {
      defaultAction: 'Deny'
      bypass: 'None'
    }
    managementPolicyRules: [
      {
        enabled: true
        name: 'delete-expired-partner-messages'
        type: 'Lifecycle'
        definition: {
          filters: {
            blobTypes: ['blockBlob']
            prefixMatch: ['partner-messages/']
          }
          actions: {
            baseBlob: {
              delete: {
                daysAfterCreationGreaterThan: archiveRetentionDays
              }
            }
          }
        }
      }
    ]
    enableTelemetry: false
  }
}

resource storage 'Microsoft.Storage/storageAccounts@2026-09-01' existing = {
  name: storageAccountName
}

resource blobService 'Microsoft.Storage/storageAccounts/blobServices@2026-09-01' = {
  parent: storage
  name: 'default'
  dependsOn: [storageModule]
}

resource archiveContainer 'Microsoft.Storage/storageAccounts/blobServices/containers@2026-09-01' = {
  parent: blobService
  name: 'partner-messages'
  properties: {
    publicAccess: 'None'
  }
  dependsOn: [storageModule]
}

resource blobEndpoint 'Microsoft.Network/privateEndpoints@2026-03-01' = {
  name: 'pe-${namePrefix}-blob-${suffix}'
  location: location
  tags: tags
  properties: {
    subnet: {
      id: privateEndpointSubnetId
    }
    privateLinkServiceConnections: [
      {
        name: 'blob'
        properties: {
          privateLinkServiceId: storage.id
          groupIds: ['blob']
        }
      }
    ]
  }
  dependsOn: [storageModule]
}

resource blobDnsGroup 'Microsoft.Network/privateEndpoints/privateDnsZoneGroups@2026-03-01' = {
  parent: blobEndpoint
  name: 'default'
  properties: {
    privateDnsZoneConfigs: [
      {
        name: 'blob'
        properties: {
          privateDnsZoneId: privateDnsZoneIds['privatelink.blob.${environment().suffixes.storage}']
        }
      }
    ]
  }
}

// The suggested stable version is older than this preview version.
#disable-next-line use-recent-api-versions
resource sqlDiagnostics 'Microsoft.Insights/diagnosticSettings@2021-05-01-preview' = {
  scope: database
  name: 'metrics-only'
  properties: {
    workspaceId: logAnalyticsWorkspaceId
    metrics: [
      {
        category: 'AllMetrics'
        enabled: true
      }
    ]
    logs: []
  }
}

// The suggested stable version is older than this preview version.
#disable-next-line use-recent-api-versions
resource blobDiagnostics 'Microsoft.Insights/diagnosticSettings@2021-05-01-preview' = {
  scope: blobService
  name: 'metrics-only'
  properties: {
    workspaceId: logAnalyticsWorkspaceId
    metrics: [
      {
        category: 'AllMetrics'
        enabled: true
      }
    ]
    logs: []
  }
}

// The outputs use names and module outputs only: a template compiled with symbolic names reads
// an existing resource as soon as its runtime properties are used, before the module that
// creates it has run.
output sqlServerId string = sqlServer.id
output sqlServerName string = sqlServer.name
output sqlServerFqdn string = '${sqlServerName}${environment().suffixes.sqlServerHostname}'
output sqlDatabaseName string = database.name
output sqlAdminIdentityId string = sqlAdminIdentity.outputs.resourceId
output sqlAdminIdentityName string = sqlAdminIdentity.outputs.name
output sqlAdminPrincipalId string = sqlAdminIdentity.outputs.principalId
output sqlAdminClientId string = sqlAdminIdentity.outputs.clientId
output storageAccountId string = storage.id
output storageAccountName string = storage.name
output blobEndpoint string = 'https://${storageAccountName}.blob.${environment().suffixes.storage}/'
output archiveContainerName string = archiveContainer.name
