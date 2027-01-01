@description('Required. Azure region of the build machine.')
param location string

@description('Required. Platform resource name prefix.')
param namePrefix string

@description('Required. Build subnet resource ID.')
param buildSubnetId string

@description('Required. Build identity resource ID.')
param buildIdentityId string

@description('Required. Build machine size.')
param buildMachineSize string

@description('Required. Explicit marketplace image reference.')
param buildMachineImage {
  publisher: string
  offer: string
  sku: string
  version: string
}

@description('Required. Resource tags.')
param tags object

module vm 'br/public:avm/res/compute/virtual-machine:0.23.0' = {
  name: 'platform-build-vm'
  params: {
#disable-next-line use-secure-value-for-secure-inputs // The user name is not secret and authentication uses SSH keys only.
    adminUsername: 'builder'
    availabilityZone: -1
    bootDiagnostics: true
    computerName: 'build'
    disablePasswordAuthentication: true
    enableTelemetry: false
    imageReference: buildMachineImage
    location: location
    managedIdentities: {
      userAssignedResourceIds: [
        buildIdentityId
      ]
    }
    name: 'vm-${namePrefix}-build'
    nicConfigurations: [
      {
        enableAcceleratedNetworking: true
        ipConfigurations: [
          {
            name: 'ipconfig'
            subnetResourceId: buildSubnetId
          }
        ]
        nicSuffix: '-nic'
      }
    ]
    osDisk: {
      caching: 'ReadWrite'
      diskSizeGB: 128
      deleteOption: 'Delete'
      managedDisk: {
        storageAccountType: 'Premium_LRS'
      }
    }
    osType: 'Linux'
    publicKeys: [
      {
        keyData: loadTextContent('../build-machine-lock.pub')
        path: '/home/builder/.ssh/authorized_keys'
      }
    ]
    secureBootEnabled: true
    securityType: 'TrustedLaunch'
    tags: tags
    vTpmEnabled: true
    vmSize: buildMachineSize
  }
}

output name string = vm.outputs.name
