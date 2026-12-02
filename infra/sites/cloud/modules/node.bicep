targetScope = 'resourceGroup'

param location string
param namePrefix string
param run string
param subnetId string
param identityResourceId string
param nodeSize string
param nodeImage object
param adminUsername string = 'azureuser'
@secure()
param customData string
param tags object

var nodeName = 'vm-${namePrefix}-site-${run}-0'

// A raw NIC and VM are used because the site requires a single identity, trusted launch, serial boot diagnostics and secure custom data.
resource nic 'Microsoft.Network/networkInterfaces@2025-01-01' = {
  name: 'nic-${namePrefix}-site-${run}-0'
  location: location
  properties: {
    ipConfigurations: [
      {
        name: 'ipconfig-node-0'
        properties: {
          primary: true
          privateIPAllocationMethod: 'Dynamic'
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
      computerName: 'node-0'
      adminUsername: adminUsername
      customData: base64(customData)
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
        name: 'osdisk-${namePrefix}-site-${run}-0'
        createOption: 'FromImage'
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
