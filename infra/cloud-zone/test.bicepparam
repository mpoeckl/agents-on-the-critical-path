using './main.bicep'

param location = readEnvironmentVariable('AZURE_LOCATION', '')
param namePrefix = 'cp'
param generation = readEnvironmentVariable('CP_GENERATION', 'g000000')
param addressSpace = '10.41.0.0/22'
param appGatewaySubnetPrefix = '10.41.0.0/24'
param apiManagementSubnetPrefix = '10.41.1.0/27'
param privateEndpointSubnetPrefix = '10.41.1.64/26'
param containerAppsSubnetPrefix = '10.41.2.0/24'
param platformVnetId = readEnvironmentVariable('CP_PLATFORM_VNET_ID', '')
param resolverInboundIp = readEnvironmentVariable('CP_RESOLVER_INBOUND_IP', '')
param privateDnsZoneIds = json(readEnvironmentVariable('CP_PRIVATE_DNS_ZONE_IDS', '{}'))
param logAnalyticsWorkspaceId = readEnvironmentVariable('CP_LOG_ANALYTICS_WORKSPACE_ID', '')
param registryId = readEnvironmentVariable('CP_REGISTRY_ID', '')
param queueIds = json(readEnvironmentVariable('CP_QUEUE_IDS', '{}'))
param registryLoginServer = readEnvironmentVariable('CP_REGISTRY_LOGIN_SERVER', '')
param serviceBusHost = readEnvironmentVariable('CP_SERVICE_BUS_HOST', '')
param images = json(readEnvironmentVariable('CP_CLOUD_IMAGES', '{}'))
param deployApps = json(readEnvironmentVariable('CP_DEPLOY_APPS', 'false'))
param cloudModelEnvironment = 'inner-loop'
param notificationLinkBase = 'https://decisions.example.org'
param sqlSkuName = 'GP_S_Gen5_1'
param sqlAutoPauseDelayMinutes = 60
param zoneRedundant = false
param archiveRetentionDays = 7
param openAiDeploymentName = 'gpt-5.4-mini'
param openAiModelName = 'gpt-5.4-mini'
param openAiModelVersion = '2026-03-17'
param openAiDeploymentSku = 'DataZoneStandard'
param openAiCapacity = 10
param tags = {
  project: 'agents-on-the-critical-path'
  layer: 'cloud-zone'
  generation: readEnvironmentVariable('CP_GENERATION', 'g000000')
}
