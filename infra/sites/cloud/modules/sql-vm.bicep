targetScope = 'resourceGroup'

param location string
param namePrefix string
param run string
param subnetId string
param address string
param vmSize string
param image {
  publisher: string
  offer: string
  sku: string
  version: string
}
@secure()
param adminPassword string
param tags object

var vmName = 'vm-${namePrefix}-site-${run}-sql'
var adminLogin = 'cpadmin'

resource nic 'Microsoft.Network/networkInterfaces@2025-01-01' = {
  name: 'nic-${namePrefix}-site-${run}-sql'
  location: location
  properties: {
    ipConfigurations: [
      {
        name: 'ipconfig-sql'
        properties: {
          primary: true
          privateIPAllocationMethod: 'Static'
          privateIPAddress: address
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
  name: vmName
  location: location
  properties: {
    hardwareProfile: {
      vmSize: vmSize
    }
    osProfile: {
      computerName: 'sql-${run}'
      adminUsername: adminLogin
      adminPassword: adminPassword
      windowsConfiguration: {
        enableAutomaticUpdates: true
        provisionVMAgent: true
      }
    }
    storageProfile: {
      imageReference: {
        publisher: image.publisher
        offer: image.offer
        sku: image.sku
        version: image.version
      }
      osDisk: {
        name: 'osdisk-${namePrefix}-site-${run}-sql'
        createOption: 'FromImage'
        deleteOption: 'Delete'
        diskSizeGB: 128
        managedDisk: {
          storageAccountType: 'Premium_LRS'
        }
      }
      dataDisks: [
        {
          name: 'datadisk-${namePrefix}-site-${run}-sql-data'
          lun: 0
          createOption: 'Empty'
          deleteOption: 'Delete'
          diskSizeGB: 128
          managedDisk: {
            storageAccountType: 'Premium_LRS'
          }
        }
        {
          name: 'datadisk-${namePrefix}-site-${run}-sql-log'
          lun: 1
          createOption: 'Empty'
          deleteOption: 'Delete'
          diskSizeGB: 64
          managedDisk: {
            storageAccountType: 'Premium_LRS'
          }
        }
      ]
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
    securityProfile: {
      securityType: 'TrustedLaunch'
      uefiSettings: {
        secureBootEnabled: true
        vTpmEnabled: true
      }
    }
    diagnosticsProfile: {
      bootDiagnostics: {
        enabled: true
      }
    }
  }
  tags: tags
}

resource sqlVm 'Microsoft.SqlVirtualMachine/sqlVirtualMachines@2023-10-01' = {
  name: vmName
  location: location
  properties: {
    virtualMachineResourceId: vm.id
    sqlServerLicenseType: 'PAYG'
    sqlManagement: 'Full'
    sqlImageOffer: image.offer
    sqlImageSku: 'Developer'
    serverConfigurationsManagementSettings: {
      sqlConnectivityUpdateSettings: {
        connectivityType: 'PRIVATE'
        port: 1433
        sqlAuthUpdateUserName: adminLogin
        sqlAuthUpdatePassword: adminPassword
      }
    }
    storageConfigurationSettings: {
      diskConfigurationType: 'NEW'
      storageWorkloadType: 'OLTP'
      sqlDataSettings: {
        luns: [
          0
        ]
        defaultFilePath: 'F:\\SQLData'
      }
      sqlLogSettings: {
        luns: [
          1
        ]
        defaultFilePath: 'G:\\SQLLog'
      }
    }
  }
  tags: tags
  dependsOn: [
    vm
  ]
}

output vmName string = vm.name
output address string = address
