@description('Required. Azure region for the Container Registry.')
param location string

@description('Required. Platform resource name prefix.')
param namePrefix string

@description('Required. Generation-specific resource suffix.')
@minLength(3)
param suffix string

@description('Required. Resource tags.')
param tags object

@description('Required. Private endpoint subnet resource ID.')
param privateEndpointSubnetId string

@description('Required. Private DNS zone resource ID for Container Registry.')
param privateDnsZoneId string

@description('Required. Principal ID of the build machine identity.')
param buildIdentityPrincipalId string

@description('Required. Repositories the site pull token can read.')
param pullTokenRepositories string[]

var registryName = 'cr${replace(toLower(namePrefix), '-', '')}${suffix}'
var scopeMapId = resourceId('Microsoft.ContainerRegistry/registries/scopeMaps', registryName, 'site-pull')
var contentReadActions = [
  for repository in pullTokenRepositories: 'repositories/${repository}/content/read'
]
var metadataReadActions = [
  for repository in pullTokenRepositories: 'repositories/${repository}/metadata/read'
]
var actions = concat(contentReadActions, metadataReadActions)

module registry 'br/public:avm/res/container-registry/registry:0.13.3' = {
  name: 'platform-registry-resource-${suffix}'
  params: {
    acrAdminUserEnabled: false
    acrSku: 'Premium'
    anonymousPullEnabled: false
    dataEndpointEnabled: true
    enableTelemetry: false
    location: location
    name: registryName
    networkRuleBypassOptions: 'AzureServices'
    networkRuleSetDefaultAction: 'Deny'
    privateEndpoints: [
      {
        name: 'pe-acr-${namePrefix}-${suffix}'
        privateDnsZoneGroup: {
          privateDnsZoneGroupConfigs: [
            {
              privateDnsZoneResourceId: privateDnsZoneId
            }
          ]
        }
        service: 'registry'
        subnetResourceId: privateEndpointSubnetId
      }
    ]
    publicNetworkAccess: 'Disabled'
    roleAssignments: [
      {
        principalId: buildIdentityPrincipalId
        principalType: 'ServicePrincipal'
        roleDefinitionIdOrName: 'AcrPush'
      }
    ]
    scopeMaps: [
      {
        actions: actions
        description: 'Read access to site image repositories.'
        name: 'site-pull'
      }
    ]
    tags: tags
    tokens: [
      {
        name: 'site-pull'
        scopeMapResourceId: scopeMapId
        status: 'enabled'
      }
    ]
  }
}

output registryId string = registry.outputs.resourceId
output registryLoginServer string = '${registry.outputs.name}.azurecr.io'
output registryDataHost string = toLower('${registry.outputs.name}.${location}.data.azurecr.io')
output pullTokenName string = 'site-pull'
