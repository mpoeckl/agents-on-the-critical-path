using './site.bicep'

param run = readEnvironmentVariable('CP_RUN_ID', 'r000000')
param location = readEnvironmentVariable('AZURE_LOCATION', '')
param azureLocalInstanceLocation = readEnvironmentVariable('CP_TIER_B_INSTANCE_LOCATION', 'westeurope')
param customLocationId = readEnvironmentVariable('CP_TIER_B_CUSTOM_LOCATION_ID', '')
param platformVnetId = readEnvironmentVariable('CP_PLATFORM_VNET_ID', '')
param privateEndpointPrefix = readEnvironmentVariable('CP_PRIVATE_ENDPOINT_PREFIX', '')
param logAnalyticsWorkspaceId = readEnvironmentVariable('CP_LOG_ANALYTICS_WORKSPACE_ID', '')
param k8sRuntimeFpaObjectId = readEnvironmentVariable('CP_K8S_RUNTIME_FPA_OBJECT_ID', '')
param kubernetesVersion = readEnvironmentVariable('CP_AZURE_LOCAL_KUBERNETES_VERSION', '')
param arcNetworkingExtensionVersion = readEnvironmentVariable('CP_ARC_NETWORKING_EXTENSION_VERSION', '')
param sqlExtensionVersion = readEnvironmentVariable('CP_SQL_EXTENSION_VERSION', '')
param sshPublicKey = readEnvironmentVariable('CP_TIER_B_SSH_PUBLIC_KEY', '')
param sqlImageId = readEnvironmentVariable('CP_TIER_B_SQL_IMAGE_ID', '')
param sqlIpAddress = readEnvironmentVariable('CP_TIER_B_SQL_IP_ADDRESS', '10.10.0.15')
param sqlAdminPassword = az.getSecret(
  readEnvironmentVariable('CP_KEY_VAULT_SUBSCRIPTION_ID', ''),
  readEnvironmentVariable('CP_KEY_VAULT_RESOURCE_GROUP', ''),
  readEnvironmentVariable('CP_KEY_VAULT_NAME', ''),
  readEnvironmentVariable('CP_TIER_B_SQL_PASSWORD_SECRET', '')
)
param registry = readEnvironmentVariable('CP_REGISTRY_LOGIN_SERVER', '')
param exchangeNamespace = readEnvironmentVariable('CP_SERVICE_BUS_HOST', '')
param queueIds = json(readEnvironmentVariable('CP_QUEUE_IDS', '{}'))
param release = json(readEnvironmentVariable('CP_RELEASE_JSON', '{}'))
param fluxExtensionVersion = readEnvironmentVariable('CP_FLUX_EXTENSION_VERSION', '')
param policyExtensionVersion = readEnvironmentVariable('CP_POLICY_EXTENSION_VERSION', '')
param monitorExtensionVersion = readEnvironmentVariable('CP_MONITOR_EXTENSION_VERSION', '')
param auditExtensionVersion = readEnvironmentVariable('CP_AUDIT_EXTENSION_VERSION', '')
param configureCluster = bool(readEnvironmentVariable('CP_CONFIGURE_CLUSTER', 'false'))
param releasesSuspended = bool(readEnvironmentVariable('CP_RELEASES_SUSPENDED', 'true'))
param oidcIssuerUrl = readEnvironmentVariable('CP_OIDC_ISSUER_URL', '')
param tags = {
  project: 'agents-on-the-critical-path'
  layer: 'tier-b-site'
  run: readEnvironmentVariable('CP_RUN_ID', 'r000000')
}
