using './main.bicep'

param location = readEnvironmentVariable('AZURE_LOCATION', '')
param namePrefix = readEnvironmentVariable('CP_NAME_PREFIX', 'cp')
param run = readEnvironmentVariable('CP_RUN_ID', 'r000000')
param profile = 'fidelity'
param addressSpace = '10.45.0.0/22'
param nodeSubnetPrefix = '10.45.0.0/24'
param gatewaySubnetPrefix = '10.45.3.0/27'
param sqlSubnetPrefix = '10.45.1.0/27'
param platformVnetId = readEnvironmentVariable('CP_PLATFORM_VNET_ID', '')
param platformVpnGatewayId = readEnvironmentVariable('CP_PLATFORM_VPN_GATEWAY_ID', '')
param egressProxyUrl = readEnvironmentVariable('CP_EGRESS_PROXY_URL', '')
param cloudVnetId = readEnvironmentVariable('CP_CLOUD_VNET_ID', '')
param resolverInboundIp = readEnvironmentVariable('CP_RESOLVER_INBOUND_IP', '')
param privateEndpointPrefix = readEnvironmentVariable('CP_PRIVATE_ENDPOINT_PREFIX', '')
param keyVaultId = readEnvironmentVariable('CP_KEY_VAULT_ID', '')
param keyVaultName = readEnvironmentVariable('CP_KEY_VAULT_NAME', '')
param logAnalyticsWorkspaceId = readEnvironmentVariable('CP_LOG_ANALYTICS_WORKSPACE_ID', '')
param dataCollectionEndpointId = readEnvironmentVariable('CP_DATA_COLLECTION_ENDPOINT_ID', '')
param telemetryDataCollectionRuleId = readEnvironmentVariable('CP_TELEMETRY_DATA_COLLECTION_RULE_ID', '')
param telemetryLogsEndpoint = readEnvironmentVariable('CP_TELEMETRY_LOGS_ENDPOINT', '')
param telemetryTracesEndpoint = readEnvironmentVariable('CP_TELEMETRY_TRACES_ENDPOINT', '')
param telemetryMetricsEndpoint = readEnvironmentVariable('CP_TELEMETRY_METRICS_ENDPOINT', '')
param serviceBusHost = readEnvironmentVariable('CP_SERVICE_BUS_HOST', '')
param queueIds = json(readEnvironmentVariable('CP_QUEUE_IDS', '{}'))
param registryId = readEnvironmentVariable('CP_REGISTRY_ID', '')
param registryLoginServer = readEnvironmentVariable('CP_REGISTRY_LOGIN_SERVER', '')
param registryDataHost = readEnvironmentVariable('CP_REGISTRY_DATA_HOST', '')
param pullTokenName = readEnvironmentVariable('CP_PULL_TOKEN_NAME', '')
param nodeSize = 'Standard_D8s_v6'
param agentPools = [
  {
    name: 'app'
    count: 2
    size: 'Standard_D4s_v6'
    labels: [
      'critical-path/app=true'
    ]
    taints: []
  }
]
param nodeImage = {
  publisher: 'Canonical'
  offer: 'ubuntu-24_04-lts'
  sku: 'server'
  version: '24.04.202611301'
}
param customData = readEnvironmentVariable('CP_CUSTOM_DATA', '')
param existingNodeNames = json(readEnvironmentVariable('CP_EXISTING_NODE_NAMES', '[]'))
param identityMode = readEnvironmentVariable('CP_IDENTITY_MODE', 'workload-identity')
param gatewayPrincipalId = readEnvironmentVariable('CP_GATEWAY_PRINCIPAL_ID', '')
param gatewayClientId = readEnvironmentVariable('CP_GATEWAY_CLIENT_ID', '')
param gatewayTenantId = readEnvironmentVariable('CP_GATEWAY_TENANT_ID', '')
param oidcIssuerUrl = readEnvironmentVariable('CP_OIDC_ISSUER_URL', '')
param configureCluster = bool(readEnvironmentVariable('CP_CONFIGURE_CLUSTER', 'false'))
param releasesSuspended = bool(readEnvironmentVariable('CP_RELEASES_SUSPENDED', 'false'))
param release = json(readEnvironmentVariable('CP_RELEASE_JSON', '{}'))
param releaseArtefactOverrides = json(readEnvironmentVariable('CP_RELEASE_ARTEFACT_OVERRIDES', '{}'))
param fluxExtensionVersion = '1.26.6'
param policyExtensionVersion = '1.21.0'
// Empty until a site reports the published version to pin (./deploy.sh extension-versions --site <run>);
// meanwhile the Azure Monitor extension follows the stable release train.
param monitorExtensionVersion = ''
param tags = {
  project: 'agents-on-the-critical-path'
  layer: 'site'
  run: readEnvironmentVariable('CP_RUN_ID', 'r000000')
  createdAt: readEnvironmentVariable('CP_CREATED_AT', '1970-01-01T00:00:00Z')
}
