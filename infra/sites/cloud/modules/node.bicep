targetScope = 'resourceGroup'

param location string
param namePrefix string
param run string
param subnetId string
param identityResourceId string
param nodeSize string
param nodeImage object
@allowed([
  'server'
  'agent'
])
param role string
param pool string
param index int
param serverAddress string
param nodeSubnetPrefix string
param nodeCount int
param nodeLabels string
param nodeTaints string
param egressProxy string
param egressNoProxy string
param joinSecretName string
param adminUsername string = 'azureuser'
@secure()
param customData string
@description('Names of node machines that already exist. Azure refuses to change the custom data of an existing machine, so their deployment leaves it out and they keep the document they were created with.')
param existingNodeNames array = []
param tags object

var nodeSuffix = role == 'server' ? '0' : '${pool}-${index}'
var nodeName = 'vm-${namePrefix}-site-${run}-${nodeSuffix}'
var markers = [
  '__K3S_ROLE__'
  '__K3S_SERVER_ADDRESS__'
  '__K3S_NODE_SUBNET_PREFIX__'
  '__K3S_EXPECTED_NODES__'
  '__K3S_NODE_LABELS__'
  '__K3S_NODE_TAINTS__'
  '__K3S_TOKEN_SECRET__'
  '__SITE_EGRESS_PROXY__'
  '__SITE_EGRESS_NO_PROXY__'
]
var validMarkers = empty(filter(markers, marker => length(split(customData, marker)) != 2))
var settings = [
  { marker: '__K3S_ROLE__', key: 'SITE_NODE_ROLE', value: role }
  { marker: '__K3S_SERVER_ADDRESS__', key: 'SITE_SERVER_ADDRESS', value: serverAddress }
  { marker: '__K3S_NODE_SUBNET_PREFIX__', key: 'SITE_NODE_SUBNET_PREFIX', value: nodeSubnetPrefix }
  { marker: '__K3S_EXPECTED_NODES__', key: 'SITE_NODE_COUNT', value: string(nodeCount) }
  { marker: '__K3S_NODE_LABELS__', key: 'SITE_NODE_POOL_LABELS', value: nodeLabels }
  { marker: '__K3S_NODE_TAINTS__', key: 'SITE_NODE_POOL_TAINTS', value: nodeTaints }
  { marker: '__K3S_TOKEN_SECRET__', key: 'SITE_JOIN_SECRET', value: joinSecretName }
  { marker: '__SITE_EGRESS_PROXY__', key: 'SITE_EGRESS_PROXY', value: egressProxy }
  { marker: '__SITE_EGRESS_NO_PROXY__', key: 'SITE_EGRESS_NO_PROXY', value: egressNoProxy }
]
var lines = split(customData, '\n')
var validSettings = empty(filter(settings, setting => length(filter(lines, line => contains(line, setting.marker) && contains(line, '${setting.key}='))) != 1))
var checkedCustomData = validMarkers && validSettings ? customData : fail('Cluster bootstrap requires each marked setting exactly once')
var serverBlockStart = '      # BEGIN SERVER ONLY\n'
var serverBlockEnd = '      # END SERVER ONLY\n'
var serverToolsStart = '      # BEGIN SERVER TOOLS\n'
var serverToolsEnd = '      # END SERVER TOOLS\n'
var secretFileStart = '  # BEGIN SERVER SECRET FILE\n'
var secretFileEnd = '  # END SERVER SECRET FILE\n'
var validServerBlocks = length(split(checkedCustomData, serverBlockStart)) == 2 && length(split(checkedCustomData, serverBlockEnd)) == 2 && indexOf(checkedCustomData, serverBlockStart) < indexOf(checkedCustomData, serverBlockEnd) && length(split(checkedCustomData, serverToolsStart)) == 2 && length(split(checkedCustomData, serverToolsEnd)) == 2 && indexOf(checkedCustomData, serverToolsStart) < indexOf(checkedCustomData, serverToolsEnd) && length(split(checkedCustomData, secretFileStart)) == 2 && length(split(checkedCustomData, secretFileEnd)) == 2 && indexOf(checkedCustomData, secretFileStart) < indexOf(checkedCustomData, secretFileEnd)
var checkedAgentData = role == 'agent' ? (validServerBlocks ? checkedCustomData : fail('Agent bootstrap requires marked server-only blocks')) : checkedCustomData
var withoutServerBlock = role == 'agent' ? '${first(split(checkedAgentData, serverBlockStart))}${last(split(checkedAgentData, serverBlockEnd))}' : checkedAgentData
var withoutServerTools = role == 'agent' ? '${first(split(withoutServerBlock, serverToolsStart))}${last(split(withoutServerBlock, serverToolsEnd))}' : withoutServerBlock
var roleCustomData = role == 'agent' ? '${first(split(withoutServerTools, secretFileStart))}${last(split(withoutServerTools, secretFileEnd))}' : withoutServerTools
var nodeCustomData = join(map(split(roleCustomData, '\n'), line => empty(filter(settings, setting => contains(line, setting.marker))) ? line : '${first(split(line, '${first(filter(settings, setting => contains(line, setting.marker)))!.key}='))}${first(filter(settings, setting => contains(line, setting.marker)))!.key}=\'${first(filter(settings, setting => contains(line, setting.marker)))!.value}\''), '\n')

// A raw NIC and VM are used because the site requires a single identity, trusted launch, serial boot diagnostics and secure custom data.
resource nic 'Microsoft.Network/networkInterfaces@2025-01-01' = {
  name: 'nic-${namePrefix}-site-${run}-${nodeSuffix}'
  location: location
  properties: {
    ipConfigurations: [
      {
        name: 'ipconfig-node-${nodeSuffix}'
        properties: {
          primary: true
          privateIPAllocationMethod: role == 'server' ? 'Static' : 'Dynamic'
          privateIPAddress: role == 'server' ? serverAddress : null
          subnet: {
            id: subnetId
          }
        }
      }
    ]
  }
  tags: tags
}

resource vm 'Microsoft.Compute/virtualMachines@2025-04-01' = {
  name: nodeName
  location: location
  identity: {
    type: 'UserAssigned'
    userAssignedIdentities: {
      '${identityResourceId}': {}
    }
  }
  properties: {
    hardwareProfile: {
      vmSize: nodeSize
    }
    osProfile: {
      computerName: 'node-${nodeSuffix}'
      adminUsername: adminUsername
      customData: contains(existingNodeNames, nodeName) ? null : base64(nodeCustomData)
      linuxConfiguration: {
        disablePasswordAuthentication: true
        provisionVMAgent: true
        patchSettings: {
          patchMode: 'ImageDefault'
        }
        ssh: {
          publicKeys: [
            {
              path: '/home/azureuser/.ssh/authorized_keys'
              keyData: loadTextContent('../node-lock.pub')
            }
          ]
        }
      }
    }
    storageProfile: {
      imageReference: {
        publisher: nodeImage.publisher
        offer: nodeImage.offer
        sku: nodeImage.sku
        version: nodeImage.version
      }
      osDisk: {
        name: 'osdisk-${namePrefix}-site-${run}-${nodeSuffix}'
        createOption: 'FromImage'
        // The stack removes only the resources of its template; the disk goes with the VM.
        deleteOption: 'Delete'
        diskSizeGB: 128
        managedDisk: {
          storageAccountType: 'Premium_LRS'
        }
      }
    }
    networkProfile: {
      networkInterfaces: [
        {
          id: nic.id
          properties: {
            primary: true
          }
        }
      ]
    }
    diagnosticsProfile: {
      bootDiagnostics: {
        enabled: true
      }
    }
    securityProfile: {
      securityType: 'TrustedLaunch'
      uefiSettings: {
        secureBootEnabled: true
        vTpmEnabled: true
      }
    }
  }
  tags: tags
}

output nodeName string = nodeName
