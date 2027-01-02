targetScope = 'resourceGroup'

@description('Run identifier in the form r followed by six lower-case hexadecimal characters.')
param run string
@description('Azure region for the host and network. Defaults to the resource group region.')
param location string = resourceGroup().location
@description('Azure region in which to register the Azure Local instance.')
@allowed([
  'australiaeast'
  'southcentralus'
  'eastus'
  'westeurope'
  'southeastasia'
  'canadacentral'
  'japaneast'
  'centralindia'
])
param azureLocalInstanceLocation string = 'westeurope'
@allowed([
  'Standard_E32s_v6'
  'Standard_E32s_v5'
])
param vmSize string = 'Standard_E32s_v6'
param adminUsername string = 'cpadmin'
@secure()
param adminPassword string
@description('Object ID of the Azure Local resource provider service principal.')
param azureLocalProviderObjectId string
param platformVnetId string
param resolverInboundIp string
param logAnalyticsWorkspaceName string
@minLength(40)
@maxLength(40)
param localBoxCommit string
param localBoxSourceUrl string
param tags object = {}

var validRun = length(run) == 7 && startsWith(run, 'r') && empty(filter(range(1, 6), index => !contains('0123456789abcdef', substring(run, index, 1))))
var checkedRun = validRun ? run : fail('run must match ^r[0-9a-f]{6}$')
var validCommit = length(localBoxCommit) == 40 && empty(filter(range(0, 40), index => !contains('0123456789abcdef', toLower(substring(localBoxCommit, index, 1)))))
var checkedCommit = validCommit ? toLower(localBoxCommit) : fail('localBoxCommit must be a 40-character hexadecimal commit')
var checkedSourceUrl = localBoxSourceUrl == 'https://raw.githubusercontent.com/microsoft/azure_arc/${checkedCommit}/azure_jumpstart_localbox/artifacts/PowerShell/Bootstrap.ps1' ? localBoxSourceUrl : fail('localBoxSourceUrl must reference the pinned LocalBox bootstrap')
var tierTags = union(tags, {
  layer: 'tier-b'
  run: checkedRun
})
var templateBaseUrl = 'https://raw.githubusercontent.com/microsoft/azure_arc/${checkedCommit}/azure_jumpstart_localbox/'
var roleDefinitions = {
  contributor: 'b24988ac-6180-42a0-ab88-20f7382dd24c'
  azureStackHciAdministrator: 'bda0d508-adf1-4af0-9c28-88919fc3ae06'
  reader: 'acdd72a7-3385-48ef-bd42-f606fba81ae7'
  keyVaultDataAccessAdministrator: '8b54135c-b56d-4d72-a534-26097cfdc8d8'
  keyVaultSecretsOfficer: 'b86a8fe4-44ce-4948-aee5-eccb2c155cd7'
  keyVaultContributor: 'f25e0fa2-a7c8-4377-a976-54943a77a395'
  storageAccountContributor: '17d1049b-9a84-46fb-8f53-869881c3d3ab'
  azureConnectedMachineOnboarding: 'b64e21ea-ac4e-4cdf-9dc9-5b892992bee7'
  azureConnectedMachineResourceAdministrator: 'cd570a14-e51a-42ad-bac8-bafd67325302'
}

// Closely follows azure_jumpstart_localbox/bicep/network/network.bicep at commit 7d50a3e0f50800527909a725b3dcda5d1217178f.
resource networkSecurityGroup 'Microsoft.Network/networkSecurityGroups@2026-05-01' = {
  name: 'nsg-cp-tierb-${checkedRun}'
  location: location
  properties: {
    securityRules: []
  }
  tags: tierTags
}

resource natPublicIp 'Microsoft.Network/publicIPAddresses@2026-05-01' = {
  name: 'pip-cp-tierb-${checkedRun}'
  location: location
  sku: {
    name: 'Standard'
  }
  properties: {
    publicIPAllocationMethod: 'Static'
    publicIPAddressVersion: 'IPv4'
    idleTimeoutInMinutes: 4
  }
  tags: tierTags
}

resource natGateway 'Microsoft.Network/natGateways@2026-05-01' = {
  name: 'nat-cp-tierb-${checkedRun}'
  location: location
  sku: {
    name: 'Standard'
  }
  properties: {
    publicIpAddresses: [
      {
        id: natPublicIp.id
      }
    ]
    idleTimeoutInMinutes: 4
  }
  tags: tierTags
}

resource tierBNetwork 'Microsoft.Network/virtualNetworks@2026-05-01' = {
  name: 'vnet-cp-tierb-${checkedRun}'
  location: location
  properties: {
    addressSpace: {
      addressPrefixes: [
        '172.16.0.0/16'
      ]
    }
    subnets: [
      {
        name: 'LocalBox-Subnet'
        properties: {
          addressPrefix: '172.16.1.0/24'
          privateEndpointNetworkPolicies: 'Enabled'
          privateLinkServiceNetworkPolicies: 'Enabled'
          defaultOutboundAccess: false
          networkSecurityGroup: {
            id: networkSecurityGroup.id
          }
          natGateway: {
            id: natGateway.id
          }
        }
      }
    ]
  }
  tags: tierTags
}

resource tierBPeering 'Microsoft.Network/virtualNetworks/virtualNetworkPeerings@2026-05-01' = {
  parent: tierBNetwork
  name: 'peer-cp-tierb-${checkedRun}-to-platform'
  properties: {
    remoteVirtualNetwork: {
      id: platformVnetId
    }
    allowVirtualNetworkAccess: true
    allowForwardedTraffic: true
    allowGatewayTransit: false
    useRemoteGateways: false
  }
}

module platformRemotePeering '../sites/cloud/modules/remote-peering.bicep' = {
  name: 'platform-tierb-peering-${checkedRun}'
  scope: resourceGroup(split(platformVnetId, '/')[2], split(platformVnetId, '/')[4])
  params: {
    localVnetId: tierBNetwork.id
    remoteVnetId: platformVnetId
    peeringName: 'peer-platform-to-tierb-${checkedRun}'
  }
}

var stagingStorageAccountName = 'localbox${uniqueString(resourceGroup().id, checkedRun)}'
resource stagingStorage 'Microsoft.Storage/storageAccounts@2026-09-01' = {
  name: stagingStorageAccountName
  location: azureLocalInstanceLocation
  sku: {
    name: 'Standard_LRS'
  }
  kind: 'StorageV2'
  properties: {
    supportsHttpsTrafficOnly: true
    minimumTlsVersion: 'TLS1_2'
    allowBlobPublicAccess: false
  }
  tags: tierTags
}

resource tierBNetworkInterface 'Microsoft.Network/networkInterfaces@2026-05-01' = {
  name: 'tierb-${checkedRun}-nic'
  location: location
  properties: {
    ipConfigurations: [
      {
        name: 'ipconfig1'
        properties: {
          subnet: {
            id: resourceId('Microsoft.Network/virtualNetworks/subnets', tierBNetwork.name, 'LocalBox-Subnet')
          }
          privateIPAllocationMethod: 'Dynamic'
        }
      }
    ]
  }
  tags: tierTags
}

// Closely follows azure_jumpstart_localbox/bicep/host/host.bicep at commit 7d50a3e0f50800527909a725b3dcda5d1217178f.
resource tierBVm 'Microsoft.Compute/virtualMachines@2026-04-01' = {
  name: 'tierb-${checkedRun}'
  location: location
  identity: {
    type: 'SystemAssigned'
  }
  properties: {
    hardwareProfile: {
      vmSize: vmSize
    }
    storageProfile: {
      imageReference: {
        publisher: 'MicrosoftWindowsServer'
        offer: 'WindowsServer'
        sku: '2025-datacenter-g2'
        version: 'latest'
      }
      osDisk: {
        name: 'tierb-${checkedRun}-OSDisk'
        caching: 'ReadWrite'
        createOption: 'FromImage'
        deleteOption: 'Delete'
        diskSizeGB: 1024
        managedDisk: {
          storageAccountType: 'Premium_LRS'
        }
      }
      dataDisks: [
        for disk in range(0, 8): {
          name: 'tierb-${checkedRun}-DataDisk_${disk}'
          diskSizeGB: 256
          lun: disk
          caching: 'None'
          createOption: 'Empty'
          deleteOption: 'Delete'
          writeAcceleratorEnabled: false
          managedDisk: {
            storageAccountType: 'Premium_LRS'
          }
        }
      ]
    }
    networkProfile: {
      networkInterfaces: [
        {
          id: tierBNetworkInterface.id
        }
      ]
    }
    osProfile: {
      computerName: 'tierb-${checkedRun}'
      adminUsername: adminUsername
      adminPassword: adminPassword
      windowsConfiguration: {
        provisionVMAgent: true
        enableAutomaticUpdates: false
      }
    }
  }
  tags: tierTags
}

// The role assignment resources are not taggable in the Azure Authorization API.
// The VM identity receives the documented resource-group roles, never Owner or a role administrator.
resource vmContributor 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  name: guid(tierBVm.id, roleDefinitions.contributor)
  properties: {
    principalId: tierBVm.identity.principalId
    principalType: 'ServicePrincipal'
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', roleDefinitions.contributor)
  }
}

// Azure Stack HCI Administrator.
resource vmHciAdministrator 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  name: guid(tierBVm.id, roleDefinitions.azureStackHciAdministrator)
  properties: {
    principalId: tierBVm.identity.principalId
    principalType: 'ServicePrincipal'
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', roleDefinitions.azureStackHciAdministrator)
  }
}

// Reader.
resource vmReader 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  name: guid(tierBVm.id, roleDefinitions.reader)
  properties: {
    principalId: tierBVm.identity.principalId
    principalType: 'ServicePrincipal'
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', roleDefinitions.reader)
  }
}

// Key Vault Data Access Administrator.
resource vmKeyVaultDataAccessAdministrator 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  name: guid(tierBVm.id, roleDefinitions.keyVaultDataAccessAdministrator)
  properties: {
    principalId: tierBVm.identity.principalId
    principalType: 'ServicePrincipal'
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', roleDefinitions.keyVaultDataAccessAdministrator)
  }
}

// Key Vault Secrets Officer.
resource vmKeyVaultSecretsOfficer 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  name: guid(tierBVm.id, roleDefinitions.keyVaultSecretsOfficer)
  properties: {
    principalId: tierBVm.identity.principalId
    principalType: 'ServicePrincipal'
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', roleDefinitions.keyVaultSecretsOfficer)
  }
}

// Key Vault Contributor.
resource vmKeyVaultContributor 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  name: guid(tierBVm.id, roleDefinitions.keyVaultContributor)
  properties: {
    principalId: tierBVm.identity.principalId
    principalType: 'ServicePrincipal'
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', roleDefinitions.keyVaultContributor)
  }
}

// Storage Account Contributor.
resource vmStorageContributor 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  name: guid(tierBVm.id, roleDefinitions.storageAccountContributor)
  properties: {
    principalId: tierBVm.identity.principalId
    principalType: 'ServicePrincipal'
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', roleDefinitions.storageAccountContributor)
  }
}

// Azure Connected Machine Onboarding.
resource vmArcOnboarding 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  name: guid(tierBVm.id, roleDefinitions.azureConnectedMachineOnboarding)
  properties: {
    principalId: tierBVm.identity.principalId
    principalType: 'ServicePrincipal'
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', roleDefinitions.azureConnectedMachineOnboarding)
  }
}

// Azure Connected Machine Resource Administrator.
resource vmArcAdministrator 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  name: guid(tierBVm.id, roleDefinitions.azureConnectedMachineResourceAdministrator)
  properties: {
    principalId: tierBVm.identity.principalId
    principalType: 'ServicePrincipal'
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', roleDefinitions.azureConnectedMachineResourceAdministrator)
  }
}

var templateUrl = checkedSourceUrl
resource bootstrapExtension 'Microsoft.Compute/virtualMachines/extensions@2025-04-01' = {
  parent: tierBVm
  name: 'Bootstrap'
  location: location
  properties: {
    publisher: 'Microsoft.Compute'
    type: 'CustomScriptExtension'
    typeHandlerVersion: '1.10'
    autoUpgradeMinorVersion: true
    settings: {
      fileUris: [
        templateUrl
      ]
    }
    protectedSettings: {
      commandToExecute: 'powershell.exe -ExecutionPolicy Bypass -File Bootstrap.ps1 -adminUsername ${adminUsername} -adminPassword ${base64(adminPassword)} -tenantId ${tenant().tenantId} -subscriptionId ${subscription().subscriptionId} -spnProviderId ${azureLocalProviderObjectId} -resourceGroup ${resourceGroup().name} -azureLocation ${azureLocalInstanceLocation} -stagingStorageAccountName ${stagingStorageAccountName} -workspaceName ${logAnalyticsWorkspaceName} -templateBaseUrl ${templateBaseUrl} -registerCluster true -deployAKSArc false -deployResourceBridge true -natDNS ${resolverInboundIp} -rdpPort 3389 -autoDeployClusterResource true -autoUpgradeClusterResource false -vmAutologon true'
    }
  }
  dependsOn: [
    vmContributor
    vmHciAdministrator
    vmReader
    vmKeyVaultDataAccessAdministrator
    vmKeyVaultSecretsOfficer
    vmKeyVaultContributor
    vmStorageContributor
    vmArcOnboarding
    vmArcAdministrator
  ]
}

output vmName string = tierBVm.name
output vnetId string = tierBNetwork.id
output stagingStorageAccountName string = stagingStorage.name
output azureLocalInstanceLocation string = azureLocalInstanceLocation
output localBoxCommit string = checkedCommit
