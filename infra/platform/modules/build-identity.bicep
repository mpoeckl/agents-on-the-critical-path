@description('Required. Azure region for the build identity.')
param location string

@description('Required. Platform resource name prefix.')
param namePrefix string

@description('Required. Generation-specific resource suffix.')
param suffix string

@description('Required. Resource tags.')
param tags object

module identity 'br/public:avm/res/managed-identity/user-assigned-identity:0.6.0' = {
  name: 'platform-build-identity-resource-${suffix}'
  params: {
    enableTelemetry: false
    location: location
    name: 'id-${namePrefix}-build-${suffix}'
    tags: tags
  }
}

output identityId string = identity.outputs.resourceId
output principalId string = identity.outputs.principalId
output clientId string = identity.outputs.clientId
