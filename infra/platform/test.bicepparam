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
param fidelityEdge = false
param firewallSubnetPrefix = '10.40.2.0/26'
param gatewaySubnetPrefix = '10.40.2.64/27'
param fidelitySiteAddressSpace = '10.45.0.0/16'
param tags = {
  project: 'agents-on-the-critical-path'
  layer: 'platform'
  generation: resolvedGeneration
}
param keyVaultPurgeProtection = false
// Site deployments resolve the SQL Server password of their run through Key Vault references.
param keyVaultTemplateDeployment = true
param buildMachineSize = 'Standard_D4s_v6'
param buildMachineImage = {
  publisher: 'Canonical'
  offer: 'ubuntu-24_04-lts'
  sku: 'server'
  version: '24.04.202611301'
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
