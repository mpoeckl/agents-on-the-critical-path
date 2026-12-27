targetScope = 'resourceGroup'

@description('Azure region for the cloud-zone resources.')
param location string

@description('Lower-case resource-name prefix.')
@minLength(1)
param namePrefix string

@minLength(7)
@maxLength(7)
@description('Generation identifier in the form g followed by six lower-case hexadecimal characters.')
param generation string

param addressSpace string
param appGatewaySubnetPrefix string
param apiManagementSubnetPrefix string
param containerAppsSubnetPrefix string
param privateEndpointSubnetPrefix string
param platformVnetId string
param keyVaultId string
param resolverInboundIp string
param privateDnsZoneIds object
param logAnalyticsWorkspaceId string
param registryId string
param telemetryDataCollectionRuleId string
param telemetryCollectorImage string
param telemetryTracesEndpoint string
param telemetryLogsEndpoint string
param telemetryMetricsEndpoint string
param deploymentEnvironment string
param queueIds object
param registryLoginServer string
param serviceBusHost string
param images object
param workerImages object = images
param deployApps bool
param deployTelemetryCanary bool = false
param deployPartnerPath bool
param partnerGatewayDnsLabel string
param partnerGatewayCertificate string
param partnerClientCa string
param partnerClientThumbprints object
param partnerIssuerKey object
param partnerTokenIssuer string
param partnerTokenAudience string
param apiManagementPublisherEmail string
param apiManagementPublisherName string
@allowed([
  'Enabled'
  'Disabled'
])
param apiManagementPublicNetworkAccess string
param cloudModelEnvironment string
param notificationLinkBase string
param sqlSkuName string
param sqlAutoPauseDelayMinutes int
param zoneRedundant bool
param archiveRetentionDays int
param openAiDeploymentName string
param openAiModelName string
param openAiModelVersion string
param openAiDeploymentSku string
param openAiCapacity int
param tags object

var suffix = take(uniqueString(resourceGroup().id, 'cloud', generation), 8)
var partnerDirectory = loadYamlContent('../../config/exchange/partners.yaml')
var requiredPartnerApplications = [
  for partner in partnerDirectory.partners: partner.clientApplications[0]
]
var missingPartnerApplications = filter(
  requiredPartnerApplications,
  application => !contains(partnerClientThumbprints, application)
)
var partnerCredentialsPresent = !empty(keyVaultId) && !empty(partnerGatewayDnsLabel) && !empty(partnerGatewayCertificate) && !empty(partnerClientCa)
var partnerIssuerPresent = !empty(partnerIssuerKey.kid) && !empty(partnerIssuerKey.n) && !empty(partnerIssuerKey.e)
var partnerApiSettingsPresent = !empty(partnerTokenIssuer) && !empty(partnerTokenAudience) && !empty(apiManagementPublisherEmail) && !empty(apiManagementPublisherName) && !empty(apiManagementPublicNetworkAccess)
var partnerCredentialsValid = !deployPartnerPath || (partnerCredentialsPresent && partnerIssuerPresent && partnerApiSettingsPresent && empty(missingPartnerApplications))
var partnerPathGuard = partnerCredentialsValid ? true : fail('Partner-path credentials are incomplete or do not cover the partner directory.')

module network 'modules/network.bicep' = {
  name: 'cloud-network'
  params: {
    location: location
    namePrefix: namePrefix
    suffix: suffix
    addressSpace: addressSpace
    appGatewaySubnetPrefix: appGatewaySubnetPrefix
    apiManagementSubnetPrefix: apiManagementSubnetPrefix
    containerAppsSubnetPrefix: containerAppsSubnetPrefix
    privateEndpointSubnetPrefix: privateEndpointSubnetPrefix
    platformVnetId: platformVnetId
    resolverInboundIp: resolverInboundIp
    tags: tags
  }
}

module data 'modules/data.bicep' = {
  name: 'cloud-data'
  params: {
    location: location
    namePrefix: namePrefix
    suffix: suffix
    privateEndpointSubnetId: network.outputs.privateEndpointSubnetId
    privateDnsZoneIds: privateDnsZoneIds
    logAnalyticsWorkspaceId: logAnalyticsWorkspaceId
    sqlSkuName: sqlSkuName
    sqlAutoPauseDelayMinutes: sqlAutoPauseDelayMinutes
    zoneRedundant: zoneRedundant
    archiveRetentionDays: archiveRetentionDays
    tags: tags
  }
}

module ai 'modules/ai.bicep' = {
  name: 'cloud-ai'
  params: {
    location: location
    namePrefix: namePrefix
    suffix: suffix
    privateEndpointSubnetId: network.outputs.privateEndpointSubnetId
    privateDnsZoneIds: privateDnsZoneIds
    logAnalyticsWorkspaceId: logAnalyticsWorkspaceId
    openAiDeploymentName: openAiDeploymentName
    openAiModelName: openAiModelName
    openAiModelVersion: openAiModelVersion
    openAiDeploymentSku: openAiDeploymentSku
    openAiCapacity: openAiCapacity
    tags: tags
  }
}

module appsEnvironment 'modules/apps-environment.bicep' = {
  name: 'cloud-apps-environment'
  params: {
    location: location
    namePrefix: namePrefix
    suffix: suffix
    containerAppsSubnetId: network.outputs.containerAppsSubnetId
    platformVnetId: platformVnetId
    logAnalyticsWorkspaceId: logAnalyticsWorkspaceId
    zoneRedundant: zoneRedundant
    tags: tags
  }
}

module partnerPath 'modules/partner-path.bicep' = if (deployPartnerPath) {
  name: 'cloud-partner-path'
  params: {
    location: location
    namePrefix: namePrefix
    suffix: suffix
    zoneRedundant: zoneRedundant
    tags: tags
    deployPartnerPath: deployPartnerPath && partnerPathGuard
    keyVaultId: keyVaultId
    appGatewaySubnetId: network.outputs.appGatewaySubnetId
    apiManagementSubnetId: network.outputs.apiManagementSubnetId
    privateEndpointSubnetId: network.outputs.privateEndpointSubnetId
    containerAppsSubnetPrefix: containerAppsSubnetPrefix
    logAnalyticsWorkspaceId: logAnalyticsWorkspaceId
    privateDnsZoneIds: privateDnsZoneIds
    environmentDefaultDomain: appsEnvironment.outputs.appsEnvironmentDefaultDomain
    partnerGatewayDnsLabel: partnerGatewayDnsLabel
    partnerGatewayCertificate: partnerGatewayCertificate
    partnerClientCa: partnerClientCa
    partnerClientThumbprints: partnerClientThumbprints
    partnerIssuerKey: partnerIssuerKey
    partnerTokenIssuer: partnerTokenIssuer
    partnerTokenAudience: partnerTokenAudience
    apiManagementPublisherEmail: apiManagementPublisherEmail
    apiManagementPublisherName: apiManagementPublisherName
    apiManagementPublicNetworkAccess: apiManagementPublicNetworkAccess
  }
}

module identities 'modules/identities.bicep' = {
  name: 'cloud-identities'
  params: {
    location: location
    namePrefix: namePrefix
    suffix: suffix
    tags: tags
    mode: 'identities'
    registryId: ''
    queueIds: {}
    openAiAccountId: ''
    contentSafetyAccountId: ''
    principals: {}
    sqlAdminPrincipalId: ''
    telemetryCollectorPrincipalId: ''
    telemetryDataCollectionRuleId: ''
  }
}

module cloudRoles 'modules/identities.bicep' = {
  name: 'cloud-ai-roles'
  params: {
    location: location
    namePrefix: namePrefix
    suffix: suffix
    tags: tags
    mode: 'cloud-roles'
    registryId: ''
    queueIds: {}
    openAiAccountId: ai.outputs.openAiAccountId
    contentSafetyAccountId: ai.outputs.contentSafetyAccountId
    principals: identities.outputs.unitIdentities
    sqlAdminPrincipalId: ''
    telemetryCollectorPrincipalId: ''
    telemetryDataCollectionRuleId: ''
  }
}

module platformRoles 'modules/identities.bicep' = {
  name: 'cloud-platform-roles'
  scope: resourceGroup(split(registryId, '/')[2], split(registryId, '/')[4])
  params: {
    location: location
    namePrefix: namePrefix
    suffix: suffix
    tags: tags
    mode: 'platform-roles'
    registryId: registryId
    queueIds: queueIds
    openAiAccountId: ''
    contentSafetyAccountId: ''
    principals: identities.outputs.unitIdentities
    sqlAdminPrincipalId: data.outputs.sqlAdminPrincipalId
    telemetryCollectorPrincipalId: identities.outputs.telemetryCollectorIdentity.principalId
    telemetryDataCollectionRuleId: telemetryDataCollectionRuleId
  }
}

module apps 'modules/apps.bicep' = {
  name: 'cloud-apps'
  params: {
    location: location
    namePrefix: namePrefix
    environmentName: appsEnvironment.outputs.appsEnvironmentName
    environmentDefaultDomain: appsEnvironment.outputs.appsEnvironmentDefaultDomain
    unitIdentities: identities.outputs.unitIdentities
    telemetryCollectorIdentity: identities.outputs.telemetryCollectorIdentity
    telemetryCollectorImage: telemetryCollectorImage
    telemetryTracesEndpoint: telemetryTracesEndpoint
    telemetryLogsEndpoint: telemetryLogsEndpoint
    telemetryMetricsEndpoint: telemetryMetricsEndpoint
    deploymentEnvironment: deploymentEnvironment
    sqlAdminIdentityId: data.outputs.sqlAdminIdentityId
    sqlAdminClientId: data.outputs.sqlAdminClientId
    images: images
    workerImages: workerImages
    deployApps: deployApps
    deployTelemetryCanary: deployTelemetryCanary
    registryLoginServer: registryLoginServer
    sqlServerFqdn: data.outputs.sqlServerFqdn
    sqlDatabaseName: data.outputs.sqlDatabaseName
    serviceBusHost: serviceBusHost
    cloudModelEnvironment: cloudModelEnvironment
    openAiEndpoint: ai.outputs.openAiEndpoint
    contentSafetyEndpoint: ai.outputs.contentSafetyEndpoint
    notificationLinkBase: notificationLinkBase
    deployPartnerPath: deployPartnerPath
    apiManagementSubnetPrefix: apiManagementSubnetPrefix
    partnerTokenIssuer: partnerTokenIssuer
    partnerTokenAudience: partnerTokenAudience
    apiManagementGatewayHost: deployPartnerPath ? partnerPath!.outputs.apiManagementGatewayHost : ''
    tags: tags
  }
  dependsOn: [cloudRoles, platformRoles]
}

output cloudVnetId string = network.outputs.cloudVnetId
output cloudVnetName string = network.outputs.cloudVnetName
output cloudAddressSpace string = addressSpace
output appGatewaySubnetId string = network.outputs.appGatewaySubnetId
output apiManagementSubnetId string = network.outputs.apiManagementSubnetId
output containerAppsSubnetId string = network.outputs.containerAppsSubnetId
output privateEndpointSubnetId string = network.outputs.privateEndpointSubnetId
output suffix string = suffix
output sqlServerId string = data.outputs.sqlServerId
output sqlServerName string = data.outputs.sqlServerName
output sqlServerFqdn string = data.outputs.sqlServerFqdn
output sqlDatabaseName string = data.outputs.sqlDatabaseName
output sqlAdminIdentityId string = data.outputs.sqlAdminIdentityId
output sqlAdminIdentityName string = data.outputs.sqlAdminIdentityName
output storageAccountId string = data.outputs.storageAccountId
output storageAccountName string = data.outputs.storageAccountName
output blobEndpoint string = data.outputs.blobEndpoint
output archiveContainerName string = data.outputs.archiveContainerName
output openAiAccountId string = ai.outputs.openAiAccountId
output openAiAccountName string = ai.outputs.openAiAccountName
output openAiEndpoint string = ai.outputs.openAiEndpoint
output openAiDeploymentName string = openAiDeploymentName
output contentSafetyAccountId string = ai.outputs.contentSafetyAccountId
output contentSafetyAccountName string = ai.outputs.contentSafetyAccountName
output contentSafetyEndpoint string = ai.outputs.contentSafetyEndpoint
output appsEnvironmentName string = appsEnvironment.outputs.appsEnvironmentName
output appsEnvironmentDefaultDomain string = appsEnvironment.outputs.appsEnvironmentDefaultDomain
output appsEnvironmentStaticIp string = appsEnvironment.outputs.appsEnvironmentStaticIp
output unitIdentities object = identities.outputs.unitIdentities
output partnerGatewayHost string = deployPartnerPath ? partnerPath!.outputs.partnerGatewayHost : ''
output apiManagementName string = deployPartnerPath ? partnerPath!.outputs.apiManagementName : ''
output apiManagementGatewayHost string = deployPartnerPath ? partnerPath!.outputs.apiManagementGatewayHost : ''
