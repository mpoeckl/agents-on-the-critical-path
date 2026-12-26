import { artefactReference, siteContract } from './contract.bicep'

targetScope = 'resourceGroup'

@description('Site contract produced by the site adapter.')
param site siteContract
@description('OCI repository containing the signed platform source.')
param platformRepository string
@description('OCI repository containing the signed workload release.')
param releaseRepository string
@description('Signed platform artefact reference.')
param platformArtefact artefactReference
@description('Signed workload release artefact reference.')
param releaseArtefact artefactReference
@description('Cosign public key for the platform source.')
param platformPublicKey string
@description('Cosign public key for workload releases.')
param releasePublicKey string
@description('Root path of the platform configuration within the signed platform source.')
param platformPath string = '.'
@description('Suspend reconciliation of workload release configurations.')
param releasesSuspended bool = false
@description('Application namespaces that receive workload releases.')
param applicationNamespaces array
@description('Additional post-build variables keyed by on-demand namespace releases.')
param extraNamespaceVariables object = {}
@description('Release artefact tags overridden for selected application namespaces.')
param releaseArtefactOverrides object = {}
@description('Release path for the model-serving namespace.')
param modelServingReleasePath string = './model-serving'
@description('Release path for the local-data namespace.')
param localDataReleasePath string = './local-data'
@description('Namespaces whose ContainerLogV2 records are collected.')
param containerLogNamespaces array
@description('Resource ID of the Log Analytics workspace.')
param logAnalyticsWorkspaceId string
@description('Optional resource ID of the data collection endpoint for cluster configuration.')
param dataCollectionEndpointId string = ''
@description('Pinned Flux extension version.')
param fluxExtensionVersion string
@description('Pinned Azure Policy extension version; empty omits the extension and the approved-registry assignment on a cluster for which the extension service supports no version.')
param policyExtensionVersion string
@description('Pinned Azure Monitor extension version; empty follows the stable release train until a site reports the version to pin.')
param monitorExtensionVersion string
@description('Tags applied to the cluster configuration resources.')
param tags object
@description('Namespaces excluded from the approved-registry policy.')
param policyExcludedNamespaces array = [
  'kube-system'
  'gatekeeper-system'
  'azure-arc'
  'azure-extensions-usage-system'
  'flux-system'
]

var requiredApplicationNamespaces = [
  'decision-service'
  'workflow-host'
  'tool-gateway'
  'connector-host'
  'action-executor'
  'boundary-gateway'
  'evaluation-runner'
]
var missingApplicationNamespaces = filter(
  requiredApplicationNamespaces,
  namespace => !contains(applicationNamespaces, namespace)
)
var checkedApplicationNamespaces = empty(missingApplicationNamespaces)
  ? applicationNamespaces
  : fail('applicationNamespaces must include all seven deployment-unit namespaces')
func isValidDigest(digest string) bool => length(digest) == 71 ? startsWith(digest, 'sha256:') && empty(filter(range(7, 64), index => !contains('0123456789abcdefABCDEF', substring(digest, index, 1)))) : false
var platformDigest = platformArtefact.?digest ?? ''
var platformDigestInvalid = !empty(platformDigest) ? !isValidDigest(platformDigest) : false
var checkedPlatformArtefact = platformDigestInvalid
  ? fail('platformArtefact.digest must be sha256 followed by 64 hexadecimal characters')
  : platformArtefact
var releaseDigest = releaseArtefact.?digest ?? ''
var releaseDigestInvalid = !empty(releaseDigest) ? !isValidDigest(releaseDigest) : false
var checkedReleaseArtefact = releaseDigestInvalid
  ? fail('releaseArtefact.digest must be sha256 followed by 64 hexadecimal characters')
  : releaseArtefact
var proxyParts = split(site.egress.proxy, ':')
var proxyPort = length(proxyParts) == 3 ? proxyParts[2] : ''
var validProxyPort = !empty(proxyPort) && length(proxyPort) <= 5 && empty(filter(range(0, length(proxyPort)), index => !contains('0123456789', substring(proxyPort, index, 1))))
  ? int(proxyPort) >= 1 && int(proxyPort) <= 65535
  : false
var validProxy = length(proxyParts) == 3 && contains(['http', 'https'], proxyParts[0]) && startsWith(proxyParts[1], '//') && length(proxyParts[1]) > 2 && validProxyPort
var validEgress = site.egress.mode == 'direct'
  ? empty(site.egress.proxy) && empty(site.egress.proxyAddressPrefix)
  : validProxy && !empty(site.egress.proxyAddressPrefix)
var checkedSite = validEgress ? site : fail('direct egress requires an empty proxy and prefix; proxy egress requires a proxy URL with port and a proxy address prefix')
var invalidReleaseArtefactOverrides = filter(items(releaseArtefactOverrides), entry => !contains(checkedApplicationNamespaces, entry.key) || length(entry.value) != 1 || empty(entry.value.tag ?? ''))
var checkedReleaseArtefactOverrides = empty(invalidReleaseArtefactOverrides)
  ? releaseArtefactOverrides
  : fail('releaseArtefactOverrides must map application namespaces to an object containing only a non-empty tag')
var checkedPlatformPath = contains(['.', './azure-local', './azure-local-test'], platformPath)
  ? platformPath
  : fail('platformPath must be ., ./azure-local or ./azure-local-test')

module extensions './modules/extensions.bicep' = {
  name: 'localZoneExtensions'
  params: {
    clusterResourceId: site.clusterResourceId
    logAnalyticsWorkspaceId: logAnalyticsWorkspaceId
    fluxExtensionVersion: fluxExtensionVersion
    policyExtensionVersion: policyExtensionVersion
    monitorExtensionVersion: monitorExtensionVersion
  }
}

module fluxConfigurations './modules/flux-configurations.bicep' = {
  name: 'localZoneFluxConfigurations'
  dependsOn: [
    extensions
  ]
  params: {
    site: checkedSite
    platformRepository: platformRepository
    releaseRepository: releaseRepository
    platformArtefact: checkedPlatformArtefact
    releaseArtefact: checkedReleaseArtefact
    platformPublicKey: platformPublicKey
    releasePublicKey: releasePublicKey
    platformPath: checkedPlatformPath
    releasesSuspended: releasesSuspended
    applicationNamespaces: checkedApplicationNamespaces
    extraNamespaceVariables: extraNamespaceVariables
    releaseArtefactOverrides: checkedReleaseArtefactOverrides
    modelServingReleasePath: modelServingReleasePath
    localDataReleasePath: localDataReleasePath
  }
}

// The assignment is enforced in the cluster by the Azure Policy extension, so it is created with it.
module approvedRegistries './modules/approved-registries.bicep' = if (!empty(policyExtensionVersion)) {
  name: 'localZoneApprovedRegistries'
  params: {
    clusterResourceId: site.clusterResourceId
    registry: site.registry
    excludedNamespaces: policyExcludedNamespaces
  }
}

module monitoring './modules/monitoring.bicep' = {
  name: 'localZoneMonitoring'
  dependsOn: [
    extensions
  ]
  params: {
    clusterResourceId: site.clusterResourceId
    logAnalyticsWorkspaceId: logAnalyticsWorkspaceId
    dataCollectionEndpointId: dataCollectionEndpointId
    containerLogNamespaces: containerLogNamespaces
    tags: tags
  }
}

output extensionNames array = extensions.outputs.names
output fluxConfigurationNames array = fluxConfigurations.outputs.names
