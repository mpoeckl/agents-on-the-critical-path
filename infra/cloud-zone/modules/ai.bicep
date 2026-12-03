targetScope = 'resourceGroup'

param location string
param namePrefix string
param suffix string
param privateEndpointSubnetId string
param privateDnsZoneIds object
param logAnalyticsWorkspaceId string
param openAiDeploymentName string
param openAiModelName string
param openAiModelVersion string
param openAiDeploymentSku string
param openAiCapacity int
param tags object

var openAiAccountName = 'oai-${namePrefix}-${suffix}'
var contentSafetyAccountName = 'cs-${namePrefix}-${suffix}'

module openAiModule 'br:mcr.microsoft.com/bicep/avm/res/cognitive-services/account:0.19.3' = {
  name: 'openai-account'
  params: {
    name: openAiAccountName
    location: location
    kind: 'OpenAI'
    sku: 'S0'
    customSubDomainName: openAiAccountName
    disableLocalAuth: true
    publicNetworkAccess: 'Disabled'
    networkAcls: {
      defaultAction: 'Deny'
      bypass: 'None'
      virtualNetworkRules: []
      ipRules: []
    }
    diagnosticSettings: [
      {
        name: 'metrics-only'
        workspaceResourceId: logAnalyticsWorkspaceId
        metricCategories: [{ category: 'AllMetrics' }]
      }
    ]
    tags: tags
    enableTelemetry: false
  }
}

resource openAi 'Microsoft.CognitiveServices/accounts@2025-06-01' existing = {
  name: openAiAccountName
}

resource openAiDeployment 'Microsoft.CognitiveServices/accounts/deployments@2025-06-01' = {
  parent: openAi
  name: openAiDeploymentName
  sku: {
    name: openAiDeploymentSku
    capacity: openAiCapacity
  }
  properties: {
    model: {
      format: 'OpenAI'
      name: openAiModelName
      version: openAiModelVersion
    }
    versionUpgradeOption: 'NoAutoUpgrade'
    raiPolicyName: 'Microsoft.DefaultV2'
  }
  dependsOn: [openAiModule]
}

// The existing references carry no dependency on the account modules, so each private endpoint
// names its module: otherwise it is created before its account exists. The OpenAI endpoint also
// waits for the model deployment, during which the account is not in a state that accepts it.
resource openAiEndpoint 'Microsoft.Network/privateEndpoints@2026-03-01' = {
  name: 'pe-${namePrefix}-openai-${suffix}'
  location: location
  tags: tags
  dependsOn: [openAiModule, openAiDeployment]
  properties: {
    subnet: {
      id: privateEndpointSubnetId
    }
    privateLinkServiceConnections: [
      {
        name: 'account'
        properties: {
          privateLinkServiceId: openAi.id
          groupIds: ['account']
        }
      }
    ]
  }
}

resource openAiDnsGroup 'Microsoft.Network/privateEndpoints/privateDnsZoneGroups@2026-03-01' = {
  parent: openAiEndpoint
  name: 'default'
  properties: {
    privateDnsZoneConfigs: [
      {
        name: 'openai'
        properties: {
          privateDnsZoneId: privateDnsZoneIds['privatelink.openai.azure.com']
        }
      }
    ]
  }
}

module contentSafetyModule 'br:mcr.microsoft.com/bicep/avm/res/cognitive-services/account:0.19.3' = {
  name: 'content-safety-account'
  params: {
    name: contentSafetyAccountName
    location: location
    kind: 'ContentSafety'
    sku: 'S0'
    customSubDomainName: contentSafetyAccountName
    disableLocalAuth: true
    publicNetworkAccess: 'Disabled'
    // The kind ContentSafety refuses any trusted services setting, also 'None', so no bypass is set.
    networkAcls: {
      defaultAction: 'Deny'
      virtualNetworkRules: []
      ipRules: []
    }
    diagnosticSettings: [
      {
        name: 'metrics-only'
        workspaceResourceId: logAnalyticsWorkspaceId
        metricCategories: [{ category: 'AllMetrics' }]
      }
    ]
    tags: tags
    enableTelemetry: false
  }
}

resource contentSafety 'Microsoft.CognitiveServices/accounts@2025-06-01' existing = {
  name: contentSafetyAccountName
}

resource contentSafetyEndpoint 'Microsoft.Network/privateEndpoints@2026-03-01' = {
  name: 'pe-${namePrefix}-contentsafety-${suffix}'
  location: location
  tags: tags
  dependsOn: [contentSafetyModule]
  properties: {
    subnet: {
      id: privateEndpointSubnetId
    }
    privateLinkServiceConnections: [
      {
        name: 'account'
        properties: {
          privateLinkServiceId: contentSafety.id
          groupIds: ['account']
        }
      }
    ]
  }
}

resource contentSafetyDnsGroup 'Microsoft.Network/privateEndpoints/privateDnsZoneGroups@2026-03-01' = {
  parent: contentSafetyEndpoint
  name: 'default'
  properties: {
    privateDnsZoneConfigs: [
      {
        name: 'cognitiveservices'
        properties: {
          privateDnsZoneId: privateDnsZoneIds['privatelink.cognitiveservices.azure.com']
        }
      }
    ]
  }
}

output openAiAccountId string = openAi.id
output openAiAccountName string = openAi.name
output openAiEndpoint string = 'https://${openAi.name}.openai.azure.com/'
output contentSafetyAccountId string = contentSafety.id
output contentSafetyAccountName string = contentSafety.name
output contentSafetyEndpoint string = 'https://${contentSafety.name}.cognitiveservices.azure.com/'
