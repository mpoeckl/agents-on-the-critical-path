using './main.bicep'

param location = readEnvironmentVariable('AZURE_LOCATION')
param namePrefix = 'cp'
param generation = readEnvironmentVariable('CP_GENERATION')
param addressSpace = '10.40.0.0/22'
param privateEndpointSubnetPrefix = '10.40.0.0/24'
param buildSubnetPrefix = '10.40.1.0/27'
param resolverInboundSubnetPrefix = '10.40.1.32/28'
param tags = {
  project: 'agents-on-the-critical-path'
  layer: 'platform'
  generation: readEnvironmentVariable('CP_GENERATION')
}
param keyVaultPurgeProtection = false
