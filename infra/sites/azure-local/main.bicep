import { artefactReference, egressSettings, nodeLabel, siteContract } from '../../local-zone/contract.bicep'

targetScope = 'resourceGroup'

param location string
param customLocationId string
param namePrefix string
param tags object
param vmSwitchName string
param addressPrefix string
param defaultGateway string
param ipPoolStart string
param ipPoolEnd string
param vlan int
param dnsServers string[]
param kubernetesVersion string
param controlPlaneIp string
param controlPlaneCount int
param controlPlaneVmSize string
param sshPublicKey string
param adminGroupObjectIds string[]
param podCidr string
param systemVmSize string
param systemNodeCount int
param appVmSize string
param appNodeCount int
param gpuVmSize string
@minValue(0)
param gpuNodeCount int
param nodePoolLabels {
  system: nodeLabel
  app: nodeLabel
  gpu: nodeLabel
}
@minLength(1)
param arcNetworkingExtensionVersion string
param k8sRuntimeFpaObjectId string
@description('Gateway authentication mode. Workload identity is a preview feature that must be enabled when the cluster is created.')
@allowed([
  'certificate'
  'workload-identity'
])
param identityMode string = 'certificate'
@description('Create the shared cluster configuration after the cluster and site infrastructure.')
param configureCluster bool = true
@description('Collect the write operations of the Kubernetes API through the AKS Arc monitoring extension.')
param kubernetesAuditEvents bool = true
@description('Pinned version of the AKS Arc monitoring extension; empty follows the stable release train with minor upgrades.')
param auditExtensionVersion string = ''
param loadBalancerAddresses string[]
@allowed([
  'ARP'
  'BGP'
])
param advertiseMode string
@description('Gallery image of Windows Server 2025 with SQL Server 2025 that supports guest management.')
param sqlImageId string
param sqlIpAddress string
param sqlAdminUsername string
@secure()
param sqlAdminPassword string
param sqlProcessors int
param sqlMemoryMb int
param sqlLicenseType string
param sqlExtensionVersion string
param storageClass string
param loadBalancerClass string
param sqlHostName string
@minLength(1)
param modelServingNamespace string
param modelEndpoints {
  reasoning: string
  embedding: string
  *: string
}
param registry string
param egress egressSettings
param privateEndpointPrefix string
param operatorNetworkPrefix string
param exchangeNamespace string
param gatewayTenantId string
param gatewayClientId string
param platformRepository string
param releaseRepository string
param platformArtefact artefactReference
param releaseArtefact artefactReference
param platformPublicKey string
param releasePublicKey string
@description('Root path of the platform configuration within the signed platform source.')
param platformPath string = './azure-local'
@description('Release path for the model-serving namespace.')
param modelServingReleasePath string = './model-serving'
@description('Release path for the local-data namespace.')
param localDataReleasePath string = './local-data'
@description('Suspend reconciliation of workload release configurations.')
param releasesSuspended bool = false
@description('Additional post-build variables keyed by on-demand namespace releases.')
param extraNamespaceVariables object = {}
param applicationNamespaces array
param containerLogNamespaces array
param logAnalyticsWorkspaceId string
param fluxExtensionVersion string
param policyExtensionVersion string
param monitorExtensionVersion string

module logicalNetwork 'br/public:avm/res/azure-stack-hci/logical-network:0.3.1' = {
  name: 'azureLocalLogicalNetwork'
  params: {
    name: 'lnet-${namePrefix}'
    location: location
    customLocationResourceId: customLocationId
    vmSwitchName: vmSwitchName
    addressPrefix: addressPrefix
    defaultGateway: defaultGateway
    ipAllocationMethod: 'Static'
    // The node address range is the first entry. With the single-address SQL entry first,
    // which the SQL VM uses, the AKS validation reported too few free node addresses.
    ipPools: [
      {
        ipPoolType: 'vm'
        start: ipPoolStart
        end: ipPoolEnd
      }
      {
        ipPoolType: 'vm'
        start: sqlIpAddress
        end: sqlIpAddress
      }
    ]
    routeName: 'default'
    vlanId: vlan
    dnsServers: dnsServers
    tags: tags
    enableTelemetry: false
  }
}

var pools = [
  {
    name: 'system'
    count: systemNodeCount
    vmSize: systemVmSize
    nodeLabels: {
      '${nodePoolLabels.system.key}': nodePoolLabels.system.value
    }
    enableAutoScaling: false
    minCount: systemNodeCount
    maxCount: systemNodeCount
    maxPods: 110
    osSKU: 'CBLMariner'
    osType: 'Linux'
  }
  {
    name: 'app'
    count: appNodeCount
    vmSize: appVmSize
    nodeLabels: {
      '${nodePoolLabels.app.key}': nodePoolLabels.app.value
    }
    enableAutoScaling: false
    minCount: appNodeCount
    maxCount: appNodeCount
    maxPods: 110
    osSKU: 'CBLMariner'
    osType: 'Linux'
  }
]
var gpuPools = gpuNodeCount > 0 ? [
  {
    name: 'gpu'
    count: gpuNodeCount
    vmSize: gpuVmSize
    nodeLabels: {
      '${nodePoolLabels.gpu.key}': nodePoolLabels.gpu.value
    }
    enableAutoScaling: false
    minCount: gpuNodeCount
    maxCount: gpuNodeCount
    maxPods: 110
    osSKU: 'CBLMariner'
    osType: 'Linux'
  }
] : []

// The connected cluster and its provisioned cluster instance are declared directly, as in the
// AKS on Azure Local Bicep quickstart. The provisioned cluster instance module 0.2.1 creates the
// SSH key in a deployment script and keeps it in a key vault, and its template fails validation
// without one; this adapter takes the operator's SSH public key instead.
resource connectedCluster 'Microsoft.Kubernetes/connectedClusters@2026-05-01' = {
  name: 'aks-${namePrefix}'
  location: location
  tags: tags
  kind: 'ProvisionedCluster'
  identity: {
    type: 'SystemAssigned'
  }
  properties: {
    agentPublicKeyCertificate: ''
    aadProfile: {
      adminGroupObjectIDs: adminGroupObjectIds
      enableAzureRBAC: true
      tenantID: tenant().tenantId
    }
    oidcIssuerProfile: {
      enabled: identityMode == 'workload-identity'
    }
    securityProfile: {
      workloadIdentity: {
        enabled: identityMode == 'workload-identity'
      }
    }
  }
}

// 2024-01-01 is the latest non-preview API version of provisioned cluster instances.
#disable-next-line use-recent-api-versions
resource cluster 'Microsoft.HybridContainerService/provisionedClusterInstances@2024-01-01' = {
  scope: connectedCluster
  name: 'default'
  extendedLocation: {
    type: 'CustomLocation'
    name: customLocationId
  }
  properties: {
    cloudProviderProfile: {
      infraNetworkProfile: {
        vnetSubnetIds: [
          logicalNetwork.outputs.resourceId
        ]
      }
    }
    linuxProfile: {
      ssh: {
        publicKeys: [
          {
            keyData: sshPublicKey
          }
        ]
      }
    }
    kubernetesVersion: kubernetesVersion
    controlPlane: {
      count: controlPlaneCount
      vmSize: controlPlaneVmSize
      controlPlaneEndpoint: {
        hostIP: controlPlaneIp
      }
    }
    networkProfile: {
      networkPolicy: 'calico'
      podCidr: podCidr
      loadBalancerProfile: {
        count: 0
      }
    }
    storageProfile: {
      nfsCsiDriver: {
        enabled: false
      }
      smbCsiDriver: {
        enabled: false
      }
    }
    agentPoolProfiles: concat(pools, gpuPools)
  }
  // The SQL network interface reserves its address before the cluster allocates node addresses.
  dependsOn: [
    sqlNetworkInterface
  ]
}

// The extension AVM does not expose an explicit autoUpgradeMinorVersion setting.
resource arcNetworking 'Microsoft.KubernetesConfiguration/extensions@2025-03-01' = {
  scope: connectedCluster
  name: 'arcnetworking'
  identity: {
    type: 'SystemAssigned'
  }
  properties: {
    extensionType: 'microsoft.arcnetworking'
    // The service resolves a pinned version on the release train and compares its name with
    // case: this extension type publishes its versions on 'stable' and rejects the default
    // 'Stable'.
    releaseTrain: 'stable'
    autoUpgradeMinorVersion: false
    version: arcNetworkingExtensionVersion
    scope: {
      cluster: {
        releaseNamespace: 'kube-system'
      }
    }
    configurationSettings: {
      k8sRuntimeFpaObjectId: k8sRuntimeFpaObjectId
    }
  }
  dependsOn: [
    cluster
  ]
}

// No Azure Verified Module exists for Kubernetes Runtime load balancers.
resource loadBalancer 'Microsoft.KubernetesRuntime/loadBalancers@2024-03-01' = {
  scope: connectedCluster
  name: 'site'
  properties: {
    addresses: loadBalancerAddresses
    advertiseMode: advertiseMode
  }
  dependsOn: [
    arcNetworking
  ]
}

module sqlNetworkInterface 'br/public:avm/res/azure-stack-hci/network-interface:0.2.0' = {
  name: 'azureLocalSqlNetwork'
  params: {
    name: 'nic-sql-${namePrefix}'
    location: location
    customLocationResourceId: customLocationId
    ipConfigurations: [
      {
        name: 'default'
        properties: {
          privateIPAddress: sqlIpAddress
          subnet: {
            id: logicalNetwork.outputs.resourceId
          }
        }
      }
    ]
    dnsServers: dnsServers
    tags: tags
    enableTelemetry: false
  }
}

// The Arc machine and VM instance are declared separately for explicit control.
resource sqlMachine 'Microsoft.HybridCompute/machines@2025-01-13' = {
  name: 'sql-${namePrefix}'
  location: location
  tags: tags
  kind: 'HCI'
  identity: {
    type: 'SystemAssigned'
  }
}

resource sqlVm 'Microsoft.AzureStackHCI/virtualMachineInstances@2024-01-01' = {
  scope: sqlMachine
  name: 'default'
  extendedLocation: {
    name: customLocationId
    type: 'CustomLocation'
  }
  properties: {
    hardwareProfile: {
      processors: sqlProcessors
      memoryMB: sqlMemoryMb
      vmSize: 'Custom'
    }
    networkProfile: {
      networkInterfaces: [
        {
          id: sqlNetworkInterface.outputs.resourceId
        }
      ]
    }
    osProfile: {
      computerName: 'sql-${namePrefix}'
      adminUsername: sqlAdminUsername
      adminPassword: sqlAdminPassword
      windowsConfiguration: {
        provisionVMAgent: true
        provisionVMConfigAgent: true
        enableAutomaticUpdates: false
      }
    }
    securityProfile: {
      securityType: 'TrustedLaunch'
      enableTPM: true
      uefiSettings: {
        secureBootEnabled: true
      }
    }
    storageProfile: {
      imageReference: {
        id: sqlImageId
      }
      osDisk: {
        osType: 'Windows'
      }
    }
  }
}

module sqlExtension 'br/public:avm/res/hybrid-compute/machine/extension:0.2.0' = {
  name: 'azureLocalSqlExtension'
  params: {
    arcMachineName: 'sql-${namePrefix}'
    name: 'WindowsAgent.SqlServer'
    location: location
    publisher: 'Microsoft.AzureData'
    type: 'WindowsAgent.SqlServer'
    typeHandlerVersion: sqlExtensionVersion
    autoUpgradeMinorVersion: false
    enableAutomaticUpgrade: false
    settings: {
      SqlManagement: {
        IsEnabled: true
      }
      LicenseType: sqlLicenseType
    }
    tags: tags
    enableTelemetry: false
  }
  dependsOn: [
    sqlVm
  ]
}

var site siteContract = {
  clusterResourceId: connectedCluster.id
  nodePoolLabels: nodePoolLabels
  storageClass: storageClass
  gatewayClass: 'istio'
  loadBalancerClass: loadBalancerClass
  sqlEndpoint: '${sqlHostName},1433'
  sqlServerPrefix: '${sqlIpAddress}/32'
  sqlAuthentication: 'sql-login'
  modelServingNamespace: modelServingNamespace
  modelEndpoints: modelEndpoints
  registry: registry
  egress: egress
  dnsServers: dnsServers
  privateEndpointPrefix: privateEndpointPrefix
  // Pods reach the API server through the kubernetes Service, whose endpoints are the control
  // plane node addresses from the IP pool, and network policies match the translated address.
  apiServerPrefix: addressPrefix
  operatorNetworkPrefix: operatorNetworkPrefix
  exchangeNamespace: exchangeNamespace
  identityMode: identityMode
  gatewayTenantId: gatewayTenantId
  gatewayClientId: gatewayClientId
}

resource auditExtension 'Microsoft.KubernetesConfiguration/extensions@2025-03-01' = if (configureCluster && kubernetesAuditEvents) {
  scope: connectedCluster
  name: 'aksarc-azuremonitor'
  identity: {
    type: 'SystemAssigned'
  }
  properties: {
    extensionType: 'Microsoft.AKSArc.AzureMonitor'
    releaseTrain: 'stable'
    autoUpgradeMinorVersion: empty(auditExtensionVersion)
    version: empty(auditExtensionVersion) ? null : auditExtensionVersion
  }
  dependsOn: [
    cluster
    arcNetworking
    clusterConfiguration
  ]
}

// This API version supports resource-specific destination tables.
#disable-next-line use-recent-api-versions
resource auditDiagnostics 'Microsoft.Insights/diagnosticSettings@2021-05-01-preview' = if (configureCluster && kubernetesAuditEvents) {
  scope: connectedCluster
  name: 'kubernetes-audit'
  properties: {
    workspaceId: logAnalyticsWorkspaceId
    logAnalyticsDestinationType: 'Dedicated'
    logs: [
      {
        category: 'kube-audit-admin'
        enabled: true
      }
    ]
  }
  dependsOn: [
    auditExtension
  ]
}

module clusterConfiguration '../../local-zone/main.bicep' = if (configureCluster) {
  name: 'azureLocalClusterConfiguration'
  params: {
    site: site
    platformRepository: platformRepository
    releaseRepository: releaseRepository
    platformArtefact: platformArtefact
    releaseArtefact: releaseArtefact
    platformPublicKey: platformPublicKey
    releasePublicKey: releasePublicKey
    platformPath: platformPath
    releasesSuspended: releasesSuspended
    extraNamespaceVariables: extraNamespaceVariables
    applicationNamespaces: applicationNamespaces
    containerLogNamespaces: containerLogNamespaces
    modelServingReleasePath: modelServingReleasePath
    localDataReleasePath: localDataReleasePath
    logAnalyticsWorkspaceId: logAnalyticsWorkspaceId
    fluxExtensionVersion: fluxExtensionVersion
    policyExtensionVersion: policyExtensionVersion
    monitorExtensionVersion: monitorExtensionVersion
    tags: tags
  }
  dependsOn: [
    cluster
    loadBalancer
  ]
}

output clusterResourceId string = connectedCluster.id
output extensionNames array = configureCluster
  ? concat([arcNetworking.name, sqlExtension.outputs.name], clusterConfiguration!.outputs.extensionNames)
  : [arcNetworking.name, sqlExtension.outputs.name]
output fluxConfigurationNames array = configureCluster
  ? clusterConfiguration!.outputs.fluxConfigurationNames
  : []
