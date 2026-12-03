targetScope = 'resourceGroup'

param location string
param namePrefix string
param run string
param addressSpace string
param nodeSubnetPrefix string
param gatewaySubnetPrefix string
param sqlSubnetPrefix string
param profile string
param resolverInboundIp string
param privateEndpointPrefix string
param tags object

var vnetName = 'vnet-${namePrefix}-site-${run}'

func ipv4Number(address string) int => reduce(split(address, '.'), 0, (total, octet) => total * 256 + int(octet))
func prefixStart(prefix string) int => ipv4Number(parseCidr(prefix).network)
func prefixEnd(prefix string) int => ipv4Number(parseCidr(prefix).broadcast)
func prefixIsCanonicalIpv4(prefix string) bool =>
  length(split(prefix, '/')) == 2 && length(split(parseCidr(prefix).network, '.')) == 4 && split(prefix, '/')[0] == parseCidr(prefix).network

var validGatewaySubnet = profile == 'fidelity'
  ? prefixIsCanonicalIpv4(gatewaySubnetPrefix) && parseCidr(gatewaySubnetPrefix).cidr <= 27 && prefixStart(gatewaySubnetPrefix) >= prefixStart(addressSpace) && prefixEnd(gatewaySubnetPrefix) <= prefixEnd(addressSpace) && (prefixEnd(gatewaySubnetPrefix) < prefixStart(nodeSubnetPrefix) || prefixStart(gatewaySubnetPrefix) > prefixEnd(nodeSubnetPrefix))
  : empty(gatewaySubnetPrefix)
var checkedGatewaySubnet = validGatewaySubnet ? gatewaySubnetPrefix : fail('GatewaySubnet must be a canonical IPv4 range of /27 or larger inside addressSpace without overlapping the node subnet, and empty outside fidelity')
var validSqlSubnet = profile == 'fidelity'
  ? prefixIsCanonicalIpv4(sqlSubnetPrefix) && parseCidr(sqlSubnetPrefix).cidr <= 28 && prefixStart(sqlSubnetPrefix) >= prefixStart(addressSpace) && prefixEnd(sqlSubnetPrefix) <= prefixEnd(addressSpace) && (prefixEnd(sqlSubnetPrefix) < prefixStart(nodeSubnetPrefix) || prefixStart(sqlSubnetPrefix) > prefixEnd(nodeSubnetPrefix)) && (prefixEnd(sqlSubnetPrefix) < prefixStart(gatewaySubnetPrefix) || prefixStart(sqlSubnetPrefix) > prefixEnd(gatewaySubnetPrefix))
  : empty(sqlSubnetPrefix)
var checkedSqlSubnet = validSqlSubnet ? sqlSubnetPrefix : fail('sqlSubnetPrefix must be a canonical IPv4 range of /28 or larger inside addressSpace without overlapping the node or GatewaySubnet, and empty outside fidelity')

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

module sqlNsg 'br:mcr.microsoft.com/bicep/avm/res/network/network-security-group:0.5.4' = if (profile == 'fidelity') {
  name: 'site-sql-nsg-${run}'
  params: {
    name: 'nsg-${namePrefix}-site-${run}-sql'
    location: location
    securityRules: [
      {
        name: 'allow-node-sql'
        properties: {
          priority: 100
          direction: 'Inbound'
          access: 'Allow'
          protocol: 'Tcp'
          sourceAddressPrefix: nodeSubnetPrefix
          sourcePortRange: '*'
          destinationAddressPrefix: '*'
          destinationPortRange: '1433'
        }
      }
      {
        name: 'deny-site-inbound'
        properties: {
          priority: 110
          direction: 'Inbound'
          access: 'Deny'
          protocol: '*'
          sourceAddressPrefix: 'VirtualNetwork'
          sourcePortRange: '*'
          destinationAddressPrefix: '*'
          destinationPortRange: '*'
        }
      }
    ]
    tags: tags
    enableTelemetry: false
  }
}

module publicIp 'br:mcr.microsoft.com/bicep/avm/res/network/public-ip-address:0.12.0' = if (profile != 'fidelity') {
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

module natGateway 'br:mcr.microsoft.com/bicep/avm/res/network/nat-gateway:2.1.1' = if (profile != 'fidelity') {
  name: 'site-nat-gateway-${run}'
  params: {
    name: 'ng-${namePrefix}-site-${run}'
    location: location
    availabilityZone: -1
    natGatewaySku: 'Standard'
    publicIpResourceIds: [
      publicIp!.outputs.resourceId
    ]
    tags: tags
    enableTelemetry: false
  }
}

// Fidelity needs no default route because egress uses the explicit proxy.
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
    subnets: concat(
      [
        union({
          name: 'snet-nodes'
          addressPrefix: nodeSubnetPrefix
          defaultOutboundAccess: false
          networkSecurityGroupResourceId: nsg.outputs.resourceId
          routeTableResourceId: routeTable.id
        }, profile == 'fidelity' ? {} : { natGatewayResourceId: natGateway!.outputs.resourceId })
      ],
      profile == 'fidelity' ? [
        {
          name: 'GatewaySubnet'
          addressPrefix: checkedGatewaySubnet
          defaultOutboundAccess: false
        }
        {
          name: 'snet-sql'
          addressPrefix: checkedSqlSubnet
          defaultOutboundAccess: false
          networkSecurityGroupResourceId: sqlNsg!.outputs.resourceId
        }
      ] : (empty(checkedGatewaySubnet) && empty(checkedSqlSubnet) ? [] : fail('gatewaySubnetPrefix and sqlSubnetPrefix must be empty outside fidelity'))
    )
  }
}

resource vnet 'Microsoft.Network/virtualNetworks@2025-01-01' existing = {
  name: vnetName
}

output vnetName string = vnetName
output vnetId string = vnet.id
output nodeSubnetId string = '${vnet.id}/subnets/snet-nodes'
output sqlSubnetId string = '${vnet.id}/subnets/snet-sql'
