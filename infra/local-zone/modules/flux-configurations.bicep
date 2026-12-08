import { artefactReference, siteContract, siteVariables } from '../contract.bicep'

targetScope = 'resourceGroup'

@description('Site contract produced by the site adapter.')
param site siteContract
@description('OCI repository containing the signed platform source.')
param platformRepository string
@description('OCI repository containing the signed workload release.')
param releaseRepository string
@description('Platform artefact reference.')
param platformArtefact artefactReference
@description('Workload release artefact reference.')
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
resource connectedCluster 'Microsoft.Kubernetes/connectedClusters@2026-05-01' existing = {
  name: last(split(site.clusterResourceId, '/'))
}

var postBuildSubstitution = siteVariables(site)
var platformDigest = platformArtefact.?digest ?? ''
var releaseDigest = releaseArtefact.?digest ?? ''
var releaseNamespaces = concat(applicationNamespaces, map(items(extraNamespaceVariables), entry => entry.key))
var checkedPlatformPath = contains(['.', './azure-local', './azure-local-test'], platformPath)
  ? platformPath
  : fail('platformPath must be ., ./azure-local or ./azure-local-test')

resource platform 'Microsoft.KubernetesConfiguration/fluxConfigurations@2025-04-01' = {
  scope: connectedCluster
  name: 'platform'
  properties: {
    scope: 'cluster'
    namespace: 'flux-system'
    sourceKind: 'OCIRepository'
    ociRepository: {
      url: platformRepository
      repositoryRef: empty(platformDigest)
        ? {
            tag: platformArtefact.tag
          }
        : {
            digest: platformDigest
          }
      localAuthRef: 'registry-pull'
      verify: {
        provider: 'cosign'
        // The Flux extension expects each verification key base64-encoded.
        verificationConfig: {
          'cosign.pub': base64(platformPublicKey)
        }
      }
    }
    kustomizations: {
      infrastructure: {
        retryIntervalInSeconds: 60
        path: '${checkedPlatformPath}/infrastructure'
        prune: true
        wait: true
        postBuild: {
          substitute: postBuildSubstitution
        }
      }
      policies: {
        retryIntervalInSeconds: 60
        path: '${checkedPlatformPath}/policies'
        dependsOn: [
          'infrastructure'
        ]
        prune: true
        wait: true
        postBuild: {
          substitute: postBuildSubstitution
        }
      }
      egress: {
        retryIntervalInSeconds: 60
        path: site.egress.mode == 'proxy' ? '${checkedPlatformPath}/egress/proxy' : '${checkedPlatformPath}/egress/direct'
        dependsOn: [
          'policies'
        ]
        prune: true
        wait: true
        postBuild: {
          substitute: postBuildSubstitution
        }
      }
    }
  }
}

resource releases 'Microsoft.KubernetesConfiguration/fluxConfigurations@2025-04-01' = [
  for namespace in releaseNamespaces: {
    scope: connectedCluster
    name: 'release-${namespace}'
    dependsOn: [
      platform
    ]
    properties: {
      suspend: releasesSuspended
      scope: 'namespace'
      namespace: namespace
      sourceKind: 'OCIRepository'
      ociRepository: {
        url: releaseRepository
        repositoryRef: contains(releaseArtefactOverrides, namespace)
          ? {
              tag: releaseArtefactOverrides[namespace].tag
            }
          : empty(releaseDigest)
              ? {
                  tag: releaseArtefact.tag
                }
              : {
                  digest: releaseDigest
                }
        localAuthRef: 'registry-pull'
        verify: {
          provider: 'cosign'
          // The Flux extension expects each verification key base64-encoded.
          verificationConfig: {
            'cosign.pub': base64(releasePublicKey)
          }
        }
      }
      kustomizations: {
        workload: {
          retryIntervalInSeconds: 60
          path: namespace == 'model-serving' ? modelServingReleasePath : (namespace == 'local-data' ? localDataReleasePath : './${namespace}')
          prune: true
          wait: true
          postBuild: {
            // Safe access: Azure Resource Manager refuses a missing property before ?? applies.
            substitute: union(postBuildSubstitution, extraNamespaceVariables[?namespace] ?? {})
          }
        }
      }
    }
  }
]

// Built from the inputs: a deployment could not evaluate the names of the resource collection.
output names array = concat([platform.name], map(releaseNamespaces, namespace => 'release-${namespace}'))
