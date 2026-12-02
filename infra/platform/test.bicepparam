using './main.bicep'

var generationFromEnvironment = readEnvironmentVariable('CP_GENERATION', '')
var resolvedGeneration = generationFromEnvironment == '' ? 'g000000' : generationFromEnvironment

param location = generationFromEnvironment == '' ? '' : readEnvironmentVariable('AZURE_LOCATION', '')
param namePrefix = 'cp'
param generation = resolvedGeneration
param addressSpace = '10.40.0.0/22'
param privateEndpointSubnetPrefix = '10.40.0.0/24'
param buildSubnetPrefix = '10.40.1.0/27'
param resolverInboundSubnetPrefix = '10.40.1.32/28'
param tags = {
  project: 'agents-on-the-critical-path'
  layer: 'platform'
  generation: resolvedGeneration
}
param keyVaultPurgeProtection = false
param buildMachineSize = 'Standard_D4s_v6'
param buildMachineImage = {
  publisher: 'Canonical'
  offer: 'ubuntu-24_04-lts'
  sku: 'server'
  version: '24.04.202411150'
}
param pullTokenRepositories = [
  'thirdparty/*'
  'releases/*'
  'decision-service'
  'workflow-host'
  'tool-gateway'
  'connector-host'
  'action-executor'
  'boundary-gateway'
  'evaluation-runner'
  'tier-a-tests'
]
