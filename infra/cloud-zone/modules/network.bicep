targetScope = 'resourceGroup'

param location string
param namePrefix string
param suffix string
param addressSpace string
param appGatewaySubnetPrefix string
param apiManagementSubnetPrefix string
param containerAppsSubnetPrefix string
param privateEndpointSubnetPrefix string
param platformVnetId string
param resolverInboundIp string
param tags object

var vnetName = 'vnet-${namePrefix}-cloud-${suffix}'
var subnetNames = [
  'appgw'
  'apim'
  'container-apps'
  'private-endpoints'
]

var securityRules = [
  [
    {
      name: 'allow-https-internet'
      properties: {
        priority: 100
        direction: 'Inbound'
        access: 'Allow'
        protocol: 'Tcp'
        sourceAddressPrefix: 'Internet'
        sourcePortRange: '*'
        destinationAddressPrefix: '*'
        destinationPortRange: '443'
      }
    }
    {
      name: 'allow-https-vnet'
      properties: {
        priority: 110
        direction: 'Inbound'
        access: 'Allow'
        protocol: 'Tcp'
        sourceAddressPrefix: 'VirtualNetwork'
        sourcePortRange: '*'
        destinationAddressPrefix: '*'
        destinationPortRange: '443'
      }
    }
    {
      name: 'allow-gateway-manager'
      properties: {
        priority: 120
        direction: 'Inbound'
        access: 'Allow'
        protocol: 'Tcp'
        sourceAddressPrefix: 'GatewayManager'
        sourcePortRange: '*'
        destinationAddressPrefix: '*'
        destinationPortRange: '65200-65535'
      }
    }
    {
      name: 'allow-load-balancer'
      properties: {
        priority: 130
        direction: 'Inbound'
        access: 'Allow'
        protocol: '*'
        sourceAddressPrefix: 'AzureLoadBalancer'
        sourcePortRange: '*'
        destinationAddressPrefix: '*'
        destinationPortRange: '*'
      }
    }
    {
      name: 'deny-virtual-network'
      properties: {
        priority: 200
        direction: 'Inbound'
        access: 'Deny'
        protocol: '*'
        sourceAddressPrefix: 'VirtualNetwork'
        sourcePortRange: '*'
        destinationAddressPrefix: '*'
        destinationPortRange: '*'
      }
    }
    {
      name: 'deny-internet'
      properties: {
        priority: 210
        direction: 'Inbound'
        access: 'Deny'
        protocol: '*'
        sourceAddressPrefix: 'Internet'
        sourcePortRange: '*'
        destinationAddressPrefix: '*'
        destinationPortRange: '*'
      }
    }
  ]
  [
    {
      name: 'allow-key-vault-egress'
      properties: {
        priority: 100
        direction: 'Outbound'
        access: 'Allow'
        protocol: 'Tcp'
        sourceAddressPrefix: '*'
        sourcePortRange: '*'
        destinationAddressPrefix: 'AzureKeyVault'
        destinationPortRange: '443'
      }
    }
  ]
  [
    {
      name: 'allow-apim-http'
      properties: {
        priority: 100
        direction: 'Inbound'
        access: 'Allow'
        protocol: 'Tcp'
        sourceAddressPrefix: apiManagementSubnetPrefix
        sourcePortRange: '*'
        destinationAddressPrefix: '*'
        destinationPortRange: '80'
      }
    }
    {
      name: 'allow-apim-https'
      properties: {
        priority: 110
        direction: 'Inbound'
        access: 'Allow'
        protocol: 'Tcp'
        sourceAddressPrefix: apiManagementSubnetPrefix
        sourcePortRange: '*'
        destinationAddressPrefix: '*'
        destinationPortRange: '443'
      }
    }
    {
      name: 'allow-container-apps-internal'
      properties: {
        priority: 120
        direction: 'Inbound'
        access: 'Allow'
        protocol: '*'
        sourceAddressPrefix: containerAppsSubnetPrefix
        sourcePortRange: '*'
        destinationAddressPrefix: '*'
        destinationPortRange: '*'
      }
    }
    {
      name: 'allow-load-balancer'
      properties: {
        priority: 130
        direction: 'Inbound'
        access: 'Allow'
        protocol: '*'
        sourceAddressPrefix: 'AzureLoadBalancer'
        sourcePortRange: '*'
        destinationAddressPrefix: '*'
        destinationPortRange: '*'
      }
    }
    {
      name: 'deny-virtual-network'
      properties: {
        priority: 200
        direction: 'Inbound'
        access: 'Deny'
        protocol: '*'
        sourceAddressPrefix: 'VirtualNetwork'
        sourcePortRange: '*'
        destinationAddressPrefix: '*'
        destinationPortRange: '*'
      }
    }
    {
      name: 'deny-internet'
      properties: {
        priority: 210
        direction: 'Inbound'
        access: 'Deny'
        protocol: '*'
        sourceAddressPrefix: 'Internet'
        sourcePortRange: '*'
        destinationAddressPrefix: '*'
        destinationPortRange: '*'
      }
    }
  ]
  [
    {
      name: 'allow-private-endpoint-services'
      properties: {
        priority: 100
        direction: 'Inbound'
        access: 'Allow'
        protocol: 'Tcp'
        sourceAddressPrefix: 'VirtualNetwork'
        sourcePortRange: '*'
        destinationAddressPrefix: '*'
        destinationPortRanges: [
          '443'
          '1433'
          '11000-11999'
        ]
      }
    }
  ]
]

module nsg 'br:mcr.microsoft.com/bicep/avm/res/network/network-security-group:0.5.4' = [for (subnet, index) in subnetNames: {
  name: 'nsg-${subnet}'
  params: {
    name: 'nsg-${namePrefix}-cloud-${subnet}-${suffix}'
    location: location
    securityRules: securityRules[index]
    tags: tags
    enableTelemetry: false
  }
}]

module publicIp 'br:mcr.microsoft.com/bicep/avm/res/network/public-ip-address:0.12.0' = {
  name: 'nat-public-ip'
  params: {
    name: 'pip-${namePrefix}-cloud-nat-${suffix}'
    location: location
    skuName: 'Standard'
    publicIPAllocationMethod: 'Static'
    availabilityZones: []
    tags: tags
    enableTelemetry: false
  }
}

module natGateway 'br:mcr.microsoft.com/bicep/avm/res/network/nat-gateway:2.1.1' = {
  name: 'nat-gateway'
  params: {
    name: 'ng-${namePrefix}-cloud-${suffix}'
    location: location
    availabilityZone: -1
    natGatewaySku: 'Standard'
    publicIpResourceIds: [publicIp.outputs.resourceId]
    tags: tags
    enableTelemetry: false
  }
}

module vnetModule 'br:mcr.microsoft.com/bicep/avm/res/network/virtual-network:0.10.2' = {
  name: 'cloud-vnet'
  params: {
    name: vnetName
    location: location
    addressPrefixes: [addressSpace]
    dnsServers: [resolverInboundIp]
    tags: tags
    enableTelemetry: false
    subnets: [
      {
        name: 'snet-appgw'
        addressPrefix: appGatewaySubnetPrefix
        defaultOutboundAccess: true
        networkSecurityGroupResourceId: nsg[0].outputs.resourceId
      }
      {
        name: 'snet-apim'
        addressPrefix: apiManagementSubnetPrefix
        delegation: 'Microsoft.Web/serverFarms'
        defaultOutboundAccess: false
        natGatewayResourceId: natGateway.outputs.resourceId
        networkSecurityGroupResourceId: nsg[1].outputs.resourceId
      }
      {
        name: 'snet-container-apps'
        addressPrefix: containerAppsSubnetPrefix
        delegation: 'Microsoft.App/environments'
        defaultOutboundAccess: false
        natGatewayResourceId: natGateway.outputs.resourceId
        networkSecurityGroupResourceId: nsg[2].outputs.resourceId
      }
      {
        name: 'snet-private-endpoints'
        addressPrefix: privateEndpointSubnetPrefix
        defaultOutboundAccess: false
        privateEndpointNetworkPolicies: 'Enabled'
        networkSecurityGroupResourceId: nsg[3].outputs.resourceId
      }
    ]
  }
}

resource vnet 'Microsoft.Network/virtualNetworks@2026-03-01' existing = {
  name: vnetName
}

var platformParts = split(platformVnetId, '/')
resource platformVnet 'Microsoft.Network/virtualNetworks@2026-03-01' existing = {
  scope: resourceGroup(platformParts[2], platformParts[4])
  name: platformParts[8]
}

resource peerCloudToPlatform 'Microsoft.Network/virtualNetworks/virtualNetworkPeerings@2026-03-01' = {
  parent: vnet
  name: 'peer-cloud-${suffix}-to-platform'
  properties: {
    remoteVirtualNetwork: {
      id: platformVnetId
    }
    allowVirtualNetworkAccess: true
    allowForwardedTraffic: true
    allowGatewayTransit: false
    useRemoteGateways: false
  }
  dependsOn: [vnetModule]
}

resource peerPlatformToCloud 'Microsoft.Network/virtualNetworks/virtualNetworkPeerings@2026-03-01' = {
  parent: platformVnet
  name: 'peer-platform-to-cloud-${suffix}'
  properties: {
    remoteVirtualNetwork: {
      id: vnet.id
    }
    allowVirtualNetworkAccess: true
    allowForwardedTraffic: true
    allowGatewayTransit: false
    useRemoteGateways: false
  }
  dependsOn: [vnetModule]
}

output cloudVnetId string = vnet.id
output cloudVnetName string = vnet.name
output appGatewaySubnetId string = '${vnet.id}/subnets/snet-appgw'
output apiManagementSubnetId string = '${vnet.id}/subnets/snet-apim'
output containerAppsSubnetId string = '${vnet.id}/subnets/snet-container-apps'
output privateEndpointSubnetId string = '${vnet.id}/subnets/snet-private-endpoints'
