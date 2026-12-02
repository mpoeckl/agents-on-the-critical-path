targetScope = 'resourceGroup'

param location string
param namePrefix string
param run string
param addressSpace string
param nodeSubnetPrefix string
param resolverInboundIp string
param privateEndpointPrefix string
param tags object

var vnetName = 'vnet-${namePrefix}-site-${run}'

module nsg 'br:mcr.microsoft.com/bicep/avm/res/network/network-security-group:0.5.4' = {
  name: 'site-node-nsg-${run}'
  params: {
    name: 'nsg-${namePrefix}-site-${run}-nodes'
    location: location
    securityRules: [
      {
        name: 'allow-site-inbound'
        properties: {
          priority: 100
          direction: 'Inbound'
          access: 'Allow'
          protocol: '*'
          sourceAddressPrefix: addressSpace
          sourcePortRange: '*'
          destinationAddressPrefix: '*'
          destinationPortRange: '*'
        }
      }
      {
        name: 'deny-internet'
        properties: {
          priority: 200
          direction: 'Inbound'
          access: 'Deny'
          protocol: '*'
          sourceAddressPrefix: 'Internet'
          sourcePortRange: '*'
          destinationAddressPrefix: '*'
          destinationPortRange: '*'
        }
      }
      {
        name: 'deny-peered-networks'
        properties: {
          priority: 210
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
        name: 'kill-switch'
        properties: {
          priority: 100
          direction: 'Outbound'
          access: 'Allow'
          protocol: '*'
          sourceAddressPrefix: '*'
          sourcePortRange: '*'
          destinationAddressPrefix: privateEndpointPrefix
          destinationPortRange: '*'
        }
      }
    ]
    tags: tags
    enableTelemetry: false
  }
}

module publicIp 'br:mcr.microsoft.com/bicep/avm/res/network/public-ip-address:0.12.0' = {
  name: 'site-nat-public-ip-${run}'
  params: {
    name: 'pip-${namePrefix}-site-${run}-nat'
    location: location
    skuName: 'Standard'
    publicIPAllocationMethod: 'Static'
    availabilityZones: []
    tags: tags
    enableTelemetry: false
  }
}

module natGateway 'br:mcr.microsoft.com/bicep/avm/res/network/nat-gateway:2.1.1' = {
  name: 'site-nat-gateway-${run}'
  params: {
    name: 'ng-${namePrefix}-site-${run}'
    location: location
    availabilityZone: -1
    natGatewaySku: 'Standard'
    publicIpResourceIds: [
      publicIp.outputs.resourceId
    ]
    tags: tags
    enableTelemetry: false
  }
}

// The empty route table is the documented insertion point for the fidelity profile default route.
resource routeTable 'Microsoft.Network/routeTables@2025-01-01' = {
  name: 'rt-${namePrefix}-site-${run}-nodes'
  location: location
  properties: {
    disableBgpRoutePropagation: false
    routes: []
  }
  tags: tags
}

module vnetModule 'br:mcr.microsoft.com/bicep/avm/res/network/virtual-network:0.10.2' = {
  name: 'site-vnet-${run}'
  params: {
    name: vnetName
    location: location
    addressPrefixes: [
      addressSpace
    ]
    dnsServers: [
      resolverInboundIp
    ]
    tags: tags
    enableTelemetry: false
    subnets: [
      {
        name: 'snet-nodes'
        addressPrefix: nodeSubnetPrefix
        defaultOutboundAccess: false
        natGatewayResourceId: natGateway.outputs.resourceId
        networkSecurityGroupResourceId: nsg.outputs.resourceId
        routeTableResourceId: routeTable.id
      }
    ]
  }
}

resource vnet 'Microsoft.Network/virtualNetworks@2025-01-01' existing = {
  name: vnetName
}

output vnetName string = vnetName
output vnetId string = vnet.id
output nodeSubnetId string = '${vnet.id}/subnets/snet-nodes'
