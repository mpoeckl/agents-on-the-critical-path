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
param keyVaultId = readEnvironmentVariable('CP_KEY_VAULT_ID', '')
param resolverInboundIp = readEnvironmentVariable('CP_RESOLVER_INBOUND_IP', '')
param privateDnsZoneIds = json(readEnvironmentVariable('CP_PRIVATE_DNS_ZONE_IDS', '{}'))
param logAnalyticsWorkspaceId = readEnvironmentVariable('CP_LOG_ANALYTICS_WORKSPACE_ID', '')
param registryId = readEnvironmentVariable('CP_REGISTRY_ID', '')
param telemetryDataCollectionRuleId = readEnvironmentVariable('CP_TELEMETRY_DATA_COLLECTION_RULE_ID', '')
param telemetryCollectorImage = readEnvironmentVariable('CP_TELEMETRY_COLLECTOR_IMAGE', '')
param telemetryTracesEndpoint = readEnvironmentVariable('CP_TELEMETRY_TRACES_ENDPOINT', '')
param telemetryLogsEndpoint = readEnvironmentVariable('CP_TELEMETRY_LOGS_ENDPOINT', '')
param telemetryMetricsEndpoint = readEnvironmentVariable('CP_TELEMETRY_METRICS_ENDPOINT', '')
param deploymentEnvironment = 'tier-a'
param queueIds = json(readEnvironmentVariable('CP_QUEUE_IDS', '{}'))
param registryLoginServer = readEnvironmentVariable('CP_REGISTRY_LOGIN_SERVER', '')
param serviceBusHost = readEnvironmentVariable('CP_SERVICE_BUS_HOST', '')
param images = json(readEnvironmentVariable('CP_CLOUD_IMAGES', '{}'))
param workerImages = json(readEnvironmentVariable('CP_WORKER_IMAGES', readEnvironmentVariable('CP_CLOUD_IMAGES', '{}')))
param deployApps = json(readEnvironmentVariable('CP_DEPLOY_APPS', 'false'))
param deployTelemetryCanary = true
param deployPartnerPath = true
param partnerGatewayDnsLabel = readEnvironmentVariable('CP_PARTNER_GATEWAY_DNS_LABEL', '')
param partnerGatewayCertificate = readEnvironmentVariable('CP_PARTNER_GATEWAY_CERTIFICATE', '')
param partnerClientCa = readEnvironmentVariable('CP_PARTNER_CLIENT_CA', '')
param partnerClientThumbprints = json(readEnvironmentVariable('CP_PARTNER_CLIENT_THUMBPRINTS', '{}'))
param partnerIssuerKey = json(readEnvironmentVariable('CP_PARTNER_ISSUER_KEY', '{}'))
param partnerTokenIssuer = readEnvironmentVariable('CP_PARTNER_TOKEN_ISSUER', 'https://test-issuer.example.org/partners')
param partnerTokenAudience = 'api://agents-on-the-critical-path/partner'
param apiManagementPublisherEmail = readEnvironmentVariable('CP_APIM_PUBLISHER_EMAIL', 'operations@example.org')
param apiManagementPublisherName = readEnvironmentVariable('CP_APIM_PUBLISHER_NAME', 'Agents on the critical path test')
param apiManagementPublicNetworkAccess = readEnvironmentVariable('CP_APIM_PUBLIC_NETWORK_ACCESS', 'Enabled')
param cloudModelEnvironment = 'tier-a'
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
