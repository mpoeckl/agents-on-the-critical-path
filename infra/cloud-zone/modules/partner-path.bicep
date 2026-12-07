targetScope = 'resourceGroup'

param location string
param namePrefix string
param suffix string
param zoneRedundant bool
param tags object
param deployPartnerPath bool
param keyVaultId string
param appGatewaySubnetId string
param apiManagementSubnetId string
param privateEndpointSubnetId string
param containerAppsSubnetPrefix string
param logAnalyticsWorkspaceId string
param privateDnsZoneIds object
param environmentDefaultDomain string
param partnerGatewayDnsLabel string
param partnerGatewayCertificate string
param partnerClientCa string
param partnerClientThumbprints object
param partnerIssuerKey object
param partnerTokenIssuer string
param partnerTokenAudience string
param apiManagementPublisherEmail string
param apiManagementPublisherName string
param apiManagementPublicNetworkAccess string

var partnerDirectory = loadYamlContent('../../../config/exchange/partners.yaml')
var partnerPartitions = [for partner in partnerDirectory.partners: partner.partition]
var partnerRoleClaimValues = [
  for partition in partnerPartitions: '<value>Partner.${partition}</value>'
]
var partnerServiceName = 'apim-${namePrefix}-${suffix}'
var partnerGatewayHost = '${partnerServiceName}.azure-api.net'
var partnerPublicHost = '${partnerGatewayDnsLabel}.${location}.cloudapp.azure.com'
// A Container App is reached under its resource name in the default domain of its
// environment; apps.bicep names the app '<namePrefix>-partner-exchange'.
var partnerExchangeUrl = 'https://${namePrefix}-partner-exchange.${environmentDefaultDomain}'
var containerAppsCidr = parseCidr(containerAppsSubnetPrefix)
var appGatewayName = 'agw-${namePrefix}-cloud-${suffix}'
var appGatewayIdentityName = 'id-${namePrefix}-cloud-appgw-${suffix}'
var publicIpName = 'pip-${namePrefix}-cloud-appgw-${suffix}'

resource vault 'Microsoft.KeyVault/vaults@2025-05-01' existing = {
  name: last(split(keyVaultId, '/'))
  scope: resourceGroup(split(keyVaultId, '/')[2], split(keyVaultId, '/')[4])
}

module gatewayIdentity 'br:mcr.microsoft.com/bicep/avm/res/managed-identity/user-assigned-identity:0.6.0' = if (deployPartnerPath) {
  name: 'partner-gateway-identity'
  params: {
    name: appGatewayIdentityName
    location: location
    tags: tags
    enableTelemetry: false
  }
}

module gatewayCertificateRole 'role-assignment.bicep' = if (deployPartnerPath) {
  name: 'partner-gateway-certificate-role'
  scope: resourceGroup(split(keyVaultId, '/')[2], split(keyVaultId, '/')[4])
  params: {
    keyVaultName: vault.name
    principalId: gatewayIdentity!.outputs.principalId
  }
}

module gatewayPublicIp 'br:mcr.microsoft.com/bicep/avm/res/network/public-ip-address:0.12.0' = if (deployPartnerPath) {
  name: 'partner-gateway-public-ip'
  params: {
    name: publicIpName
    location: location
    skuName: 'Standard'
    publicIPAllocationMethod: 'Static'
    dnsSettings: { domainNameLabel: partnerGatewayDnsLabel }
    availabilityZones: zoneRedundant ? [1, 2, 3] : []
    tags: tags
    enableTelemetry: false
  }
}

resource wafPolicy 'Microsoft.Network/ApplicationGatewayWebApplicationFirewallPolicies@2025-01-01' = if (deployPartnerPath) {
  name: 'waf-${namePrefix}-cloud-appgw-${suffix}'
  location: location
  tags: tags
  properties: {
    policySettings: {
      state: 'Enabled'
      mode: 'Prevention'
      requestBodyCheck: true
    }
    managedRules: {
      managedRuleSets: [
        {
          ruleSetType: 'Microsoft_DefaultRuleSet'
          ruleSetVersion: '2.1'
        }
      ]
    }
  }
}

module appGateway 'br:mcr.microsoft.com/bicep/avm/res/network/application-gateway:0.10.0' = if (deployPartnerPath) {
  name: 'partner-application-gateway'
  params: {
    name: appGatewayName
    location: location
    tags: tags
    managedIdentities: {
      userAssignedResourceIds: [gatewayIdentity!.outputs.resourceId]
    }
    sku: 'WAF_v2'
    autoscaleMinCapacity: 0
    autoscaleMaxCapacity: 2
    availabilityZones: zoneRedundant ? [1, 2, 3] : []
    firewallPolicyResourceId: wafPolicy.id
    sslPolicyType: 'Predefined'
    sslPolicyName: 'AppGwSslPolicy20220101S'
    gatewayIPConfigurations: [
      {
        name: 'gateway-ip'
        properties: {
          subnet: { id: appGatewaySubnetId }
        }
      }
    ]
    frontendIPConfigurations: [
      {
        name: 'public'
        properties: {
          publicIPAddress: { id: gatewayPublicIp!.outputs.resourceId }
        }
      }
    ]
    frontendPorts: [
      {
        name: 'https'
        properties: { port: 443 }
      }
    ]
    sslCertificates: [
      {
        name: 'partner-gateway'
        properties: {
          keyVaultSecretId: partnerGatewayCertificate
        }
      }
    ]
    trustedClientCertificates: [
      {
        name: 'partner-client-ca'
        properties: { data: partnerClientCa }
      }
    ]
    sslProfiles: [
      {
        name: 'partner-strict-mtls'
        properties: {
          trustedClientCertificates: [
            { id: resourceId('Microsoft.Network/applicationGateways/trustedClientCertificates', appGatewayName, 'partner-client-ca') }
          ]
          clientAuthConfiguration: {
            verifyClientCertIssuerDN: true
          }
        }
      }
    ]
    httpListeners: [
      {
        name: 'partner-https'
        properties: {
          frontendIPConfiguration: {
            id: resourceId('Microsoft.Network/applicationGateways/frontendIPConfigurations', appGatewayName, 'public')
          }
          frontendPort: {
            id: resourceId('Microsoft.Network/applicationGateways/frontendPorts', appGatewayName, 'https')
          }
          protocol: 'Https'
          sslCertificate: {
            id: resourceId('Microsoft.Network/applicationGateways/sslCertificates', appGatewayName, 'partner-gateway')
          }
          sslProfile: {
            id: resourceId('Microsoft.Network/applicationGateways/sslProfiles', appGatewayName, 'partner-strict-mtls')
          }
        }
      }
    ]
    backendAddressPools: [
      {
        name: 'api-management'
        properties: {
          backendAddresses: [{ fqdn: partnerGatewayHost }]
        }
      }
    ]
    backendHttpSettingsCollection: [
      {
        name: 'api-management-https'
        properties: {
          port: 443
          protocol: 'Https'
          pickHostNameFromBackendAddress: true
          probe: {
            id: resourceId('Microsoft.Network/applicationGateways/probes', appGatewayName, 'api-management')
          }
        }
      }
    ]
    probes: [
      {
        name: 'api-management'
        properties: {
          protocol: 'Https'
          path: '/status-0123456789abcdef'
          interval: 30
          timeout: 30
          unhealthyThreshold: 3
          pickHostNameFromBackendHttpSettings: true
          match: { statusCodes: ['200-399'] }
        }
      }
    ]
    rewriteRuleSets: [
      {
        name: 'partner-client-certificate'
        properties: {
          rewriteRules: [
            {
              name: 'set-client-certificate-thumbprint'
              ruleSequence: 100
              actionSet: {
                requestHeaderConfigurations: [
                  {
                    headerName: 'X-Client-Certificate-Thumbprint'
                    headerValue: '{var_client_certificate_fingerprint}'
                  }
                ]
              }
            }
          ]
        }
      }
    ]
    requestRoutingRules: [
      {
        name: 'partner-api'
        properties: {
          ruleType: 'Basic'
          priority: 100
          httpListener: {
            id: resourceId('Microsoft.Network/applicationGateways/httpListeners', appGatewayName, 'partner-https')
          }
          backendAddressPool: {
            id: resourceId('Microsoft.Network/applicationGateways/backendAddressPools', appGatewayName, 'api-management')
          }
          backendHttpSettings: {
            id: resourceId('Microsoft.Network/applicationGateways/backendHttpSettingsCollection', appGatewayName, 'api-management-https')
          }
          rewriteRuleSet: {
            id: resourceId('Microsoft.Network/applicationGateways/rewriteRuleSets', appGatewayName, 'partner-client-certificate')
          }
        }
      }
    ]
    // Access and firewall logs of the internet edge, for security operations and diagnosis.
    diagnosticSettings: [
      {
        name: 'partner-gateway-logs'
        workspaceResourceId: logAnalyticsWorkspaceId
        logAnalyticsDestinationType: 'Dedicated'
        logCategoriesAndGroups: [
          { category: 'ApplicationGatewayAccessLog' }
          { category: 'ApplicationGatewayFirewallLog' }
        ]
        metricCategories: [{ category: 'AllMetrics' }]
      }
    ]
    enableTelemetry: false
  }
  dependsOn: [gatewayCertificateRole]
}

module apiManagement 'br:mcr.microsoft.com/bicep/avm/res/api-management/service:0.16.0' = if (deployPartnerPath) {
  name: 'partner-api-management'
  params: {
    name: partnerServiceName
    location: location
    tags: tags
    publisherEmail: apiManagementPublisherEmail
    publisherName: apiManagementPublisherName
    sku: 'StandardV2'
    skuCapacity: 1
    virtualNetworkType: 'External'
    subnetResourceId: apiManagementSubnetId
    publicNetworkAccess: apiManagementPublicNetworkAccess
    enableDeveloperPortal: false
    // Gateway logs record requests without their bodies or headers.
    diagnosticSettings: [
      {
        name: 'partner-api-logs'
        workspaceResourceId: logAnalyticsWorkspaceId
        logAnalyticsDestinationType: 'Dedicated'
        logCategoriesAndGroups: [{ category: 'GatewayLogs' }]
        metricCategories: [{ category: 'AllMetrics' }]
      }
    ]
    enableTelemetry: false
  }
}

resource apiManagementResource 'Microsoft.ApiManagement/service@2024-05-01' existing = {
  name: partnerServiceName
}

resource apiManagementPrivateEndpoint 'Microsoft.Network/privateEndpoints@2025-01-01' = if (deployPartnerPath) {
  name: 'pe-${namePrefix}-apim-${suffix}'
  location: location
  tags: tags
  properties: {
    subnet: { id: privateEndpointSubnetId }
    privateLinkServiceConnections: [
      {
        name: 'api-management-gateway'
        properties: {
          privateLinkServiceId: apiManagementResource.id
          groupIds: ['Gateway']
          requestMessage: 'Private gateway access from the cloud zone'
        }
      }
    ]
  }
  dependsOn: [apiManagement]
}

resource apiManagementDnsZoneGroup 'Microsoft.Network/privateEndpoints/privateDnsZoneGroups@2025-01-01' = if (deployPartnerPath) {
  parent: apiManagementPrivateEndpoint
  name: 'default'
  properties: {
    privateDnsZoneConfigs: [
      {
        name: 'privatelink.azure-api.net'
        properties: {
          privateDnsZoneId: privateDnsZoneIds['privatelink.azure-api.net']
        }
      }
    ]
  }
}

var issuerKey = partnerIssuerKey
var issuerJwks = {
  keys: [
    {
      kty: 'RSA'
      use: 'sig'
      alg: 'RS256'
      kid: issuerKey.kid
      n: issuerKey.n
      e: issuerKey.e
    }
  ]
}
var namedValues = [
  { name: 'partner-issuer-kid', value: issuerKey.kid }
  { name: 'partner-issuer-n', value: issuerKey.n }
  { name: 'partner-issuer-e', value: issuerKey.e }
  { name: 'partner-issuer-jwks', value: string(issuerJwks) }
  { name: 'partner-token-issuer', value: partnerTokenIssuer }
  { name: 'partner-token-audience', value: partnerTokenAudience }
  { name: 'partner-client-thumbprints', value: string(partnerClientThumbprints) }
]

resource apiManagementNamedValues 'Microsoft.ApiManagement/service/namedValues@2024-05-01' = [
  for item in namedValues: if (deployPartnerPath) {
    parent: apiManagementResource
    name: item.name
    properties: {
      displayName: item.name
      value: item.value
      secret: false
    }
    dependsOn: [apiManagement]
  }
]

resource partnerApi 'Microsoft.ApiManagement/service/apis@2024-05-01' = if (deployPartnerPath) {
  parent: apiManagementResource
  name: 'partner'
  properties: {
    displayName: 'Partner API'
    path: ''
    protocols: ['https']
    subscriptionRequired: false
    serviceUrl: partnerExchangeUrl
    format: 'openapi'
    value: loadTextContent('../../../contracts/api/partner-api.openapi.yaml')
  }
  dependsOn: [apiManagement]
}

resource partnerApiPolicy 'Microsoft.ApiManagement/service/apis/policies@2024-05-01' = if (deployPartnerPath) {
  parent: partnerApi
  name: 'policy'
  properties: {
    format: 'rawxml'
    value: replace(
      loadTextContent('../policies/partner-api.xml'),
      '__PARTNER_ROLE_CLAIMS__',
      join(partnerRoleClaimValues, '\n          ')
    )
  }
  dependsOn: [apiManagementNamedValues]
}

resource partnerProducts 'Microsoft.ApiManagement/service/products@2024-05-01' = [
  for partition in partnerPartitions: if (deployPartnerPath) {
    parent: apiManagementResource
    name: 'partner-${partition}'
    properties: {
      displayName: 'partner-${partition}'
      description: 'Partner API product for ${partition}'
      subscriptionRequired: false
      state: 'published'
    }
    dependsOn: [apiManagement]
  }
]

resource partnerProductApi 'Microsoft.ApiManagement/service/products/apis@2024-05-01' = [
  for (partition, index) in partnerPartitions: if (deployPartnerPath) {
    parent: partnerProducts[index]
    name: partnerApi.name
  }
]

resource testIssuerApi 'Microsoft.ApiManagement/service/apis@2024-05-01' = if (deployPartnerPath) {
  parent: apiManagementResource
  name: 'test-issuer'
  properties: {
    displayName: 'Partner test issuer'
    path: 'test-issuer'
    protocols: ['https']
    subscriptionRequired: false
  }
  dependsOn: [apiManagement]
}

resource testIssuerOperation 'Microsoft.ApiManagement/service/apis/operations@2024-05-01' = if (deployPartnerPath) {
  parent: testIssuerApi
  name: 'get-jwks'
  properties: {
    displayName: 'Get test issuer JWKS'
    method: 'GET'
    urlTemplate: '/jwks.json'
    templateParameters: []
    responses: [{ statusCode: 200, description: 'JSON Web Key Set' }]
  }
}

resource testIssuerPolicy 'Microsoft.ApiManagement/service/apis/policies@2024-05-01' = if (deployPartnerPath) {
  parent: testIssuerApi
  name: 'policy'
  properties: {
    format: 'rawxml'
    value: replace(
      replace(
        loadTextContent('../policies/test-issuer.xml'),
        '__CONTAINER_APPS_SUBNET_START__',
        containerAppsCidr.network
      ),
      '__CONTAINER_APPS_SUBNET_END__',
      containerAppsCidr.broadcast
    )
  }
  dependsOn: [apiManagementNamedValues]
}

output partnerGatewayHost string = deployPartnerPath ? partnerPublicHost : ''
output apiManagementName string = deployPartnerPath ? partnerServiceName : ''
output apiManagementGatewayHost string = deployPartnerPath ? partnerGatewayHost : ''
