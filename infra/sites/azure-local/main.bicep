import { nodeLabel } from '../../local-zone/contract.bicep'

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
    ipPools: [
      {
        start: ipPoolStart
        end: ipPoolEnd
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

module cluster 'br/public:avm/res/hybrid-container-service/provisioned-cluster-instance:0.2.1' = {
  name: 'azureLocalCluster'
  params: {
    name: 'aks-${namePrefix}'
    location: location
    customLocationResourceId: customLocationId
    cloudProviderProfile: {
      infraNetworkProfile: {
        vnetSubnetIds: [
          logicalNetwork.outputs.resourceId
        ]
      }
    }
    aadProfile: {
      adminGroupObjectIDs: adminGroupObjectIds
      enableAzureRBAC: true
      tenantID: tenant().tenantId
    }
    oidcIssuerProfile: {
      enabled: false
    }
    securityProfile: {
      workloadIdentity: {
        enabled: false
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
    connectClustersTags: tags
    tags: tags
    enableTelemetry: false
  }
}

output clusterResourceId string = resourceId('Microsoft.Kubernetes/connectedClusters', 'aks-${namePrefix}')
