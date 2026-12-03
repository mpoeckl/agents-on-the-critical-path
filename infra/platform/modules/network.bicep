@description('Required. Location of the network resources.')
param location string

@description('Required. Platform resource name prefix.')
param namePrefix string

@description('Required. Generation-specific resource suffix.')
param suffix string

@description('Required. Platform virtual network address space.')
param addressSpace string

@description('Required. Private endpoint subnet address prefix.')
param privateEndpointSubnetPrefix string

@description('Required. Build subnet address prefix.')
param buildSubnetPrefix string

@description('Required. DNS resolver inbound subnet address prefix.')
param resolverInboundSubnetPrefix string

@description('Whether to deploy fidelity edge subnets.')
param fidelityEdge bool

@description('Address prefix of AzureFirewallSubnet.')
param firewallSubnetPrefix string

@description('Address prefix of GatewaySubnet.')
param gatewaySubnetPrefix string

@description('Required. Resource tags.')
param tags object

var vnetName = 'vnet-${namePrefix}-platform-${suffix}'
var privateEndpointNsgName = 'nsg-${namePrefix}-private-endpoints-${suffix}'
var buildNsgName = 'nsg-${namePrefix}-build-${suffix}'
var resolverNsgName = 'nsg-${namePrefix}-dns-inbound-${suffix}'
var privateEndpointSubnetName = 'snet-private-endpoints'
var buildSubnetName = 'snet-build'
var resolverSubnetName = 'snet-dns-inbound'
var resolverIp = cidrHost(resolverInboundSubnetPrefix, 4)
var fidelitySubnets = fidelityEdge
  ? [
      {
        addressPrefix: firewallSubnetPrefix
        defaultOutboundAccess: false
        name: 'AzureFirewallSubnet'
      }
      {
        addressPrefix: gatewaySubnetPrefix
        defaultOutboundAccess: false
        name: 'GatewaySubnet'
      }
    ]
  : []

module privateEndpointNsg 'br/public:avm/res/network/network-security-group:0.5.4' = {
  name: 'platform-private-endpoint-nsg-${suffix}'
  params: {
    enableTelemetry: false
    location: location
    name: privateEndpointNsgName
    securityRules: [
      {
        name: 'DenyInternetInbound'
        properties: {
          access: 'Deny'
          destinationAddressPrefix: '*'
          destinationPortRange: '*'
          direction: 'Inbound'
          priority: 100
          protocol: '*'
          sourceAddressPrefix: 'Internet'
          sourcePortRange: '*'
        }
      }
      {
        name: 'AllowHttpsAndAmqpFromVirtualNetwork'
        properties: {
          access: 'Allow'
          destinationAddressPrefix: privateEndpointSubnetPrefix
          destinationPortRanges: [
            '443'
            '5671'
          ]
          direction: 'Inbound'
          priority: 110
          protocol: 'Tcp'
          sourceAddressPrefix: 'VirtualNetwork'
          sourcePortRange: '*'
        }
      }
      {
        name: 'DenyOtherInbound'
        properties: {
          access: 'Deny'
          destinationAddressPrefix: '*'
          destinationPortRange: '*'
          direction: 'Inbound'
          priority: 4090
          protocol: '*'
          sourceAddressPrefix: '*'
          sourcePortRange: '*'
        }
      }
    ]
    tags: tags
  }
}

module buildNsg 'br/public:avm/res/network/network-security-group:0.5.4' = {
  name: 'platform-build-nsg-${suffix}'
  params: {
    enableTelemetry: false
    location: location
    name: buildNsgName
    securityRules: [
      {
        name: 'DenyInternetInbound'
        properties: {
          access: 'Deny'
          destinationAddressPrefix: '*'
          destinationPortRange: '*'
          direction: 'Inbound'
          priority: 100
          protocol: '*'
          sourceAddressPrefix: 'Internet'
          sourcePortRange: '*'
        }
      }
      {
        name: 'DenyOtherInbound'
        properties: {
          access: 'Deny'
          destinationAddressPrefix: '*'
          destinationPortRange: '*'
          direction: 'Inbound'
          priority: 4090
          protocol: '*'
          sourceAddressPrefix: '*'
          sourcePortRange: '*'
        }
      }
    ]
    tags: tags
  }
}

module resolverNsg 'br/public:avm/res/network/network-security-group:0.5.4' = {
  name: 'platform-resolver-nsg-${suffix}'
  params: {
    enableTelemetry: false
    location: location
    name: resolverNsgName
    securityRules: [
      {
        name: 'DenyInternetInbound'
        properties: {
          access: 'Deny'
          destinationAddressPrefix: '*'
          destinationPortRange: '*'
          direction: 'Inbound'
          priority: 100
          protocol: '*'
          sourceAddressPrefix: 'Internet'
          sourcePortRange: '*'
        }
      }
      {
        name: 'AllowDnsFromVirtualNetworkPeers'
        properties: {
          access: 'Allow'
          destinationAddressPrefix: resolverInboundSubnetPrefix
          destinationPortRanges: [
            '53'
          ]
          direction: 'Inbound'
          priority: 110
          protocol: 'Udp'
          sourceAddressPrefix: 'VirtualNetwork'
          sourcePortRange: '*'
        }
      }
      {
        name: 'AllowDnsTcpFromVirtualNetworkPeers'
        properties: {
          access: 'Allow'
          destinationAddressPrefix: resolverInboundSubnetPrefix
          destinationPortRanges: [
            '53'
          ]
          direction: 'Inbound'
          priority: 120
          protocol: 'Tcp'
          sourceAddressPrefix: 'VirtualNetwork'
          sourcePortRange: '*'
        }
      }
      {
        name: 'DenyOtherInbound'
        properties: {
          access: 'Deny'
          destinationAddressPrefix: '*'
          destinationPortRange: '*'
          direction: 'Inbound'
          priority: 4090
          protocol: '*'
          sourceAddressPrefix: '*'
          sourcePortRange: '*'
        }
      }
    ]
    tags: tags
  }
}

module buildPublicIp 'br/public:avm/res/network/public-ip-address:0.9.1' = {
  name: 'platform-build-public-ip-${suffix}'
  params: {
    availabilityZones: []
    enableTelemetry: false
    location: location
    name: 'pip-${namePrefix}-build-${suffix}'
    publicIPAddressVersion: 'IPv4'
    publicIPAllocationMethod: 'Static'
    skuName: 'Standard'
    tags: tags
  }
}

module buildNatGateway 'br/public:avm/res/network/nat-gateway:2.1.1' = {
  name: 'platform-build-nat-${suffix}'
  params: {
    availabilityZone: -1
    enableTelemetry: false
    location: location
    name: 'nat-${namePrefix}-build-${suffix}'
    publicIpResourceIds: [
      buildPublicIp.outputs.resourceId
    ]
    tags: tags
  }
}

module virtualNetwork 'br/public:avm/res/network/virtual-network:0.9.0' = {
  name: 'platform-vnet-${suffix}'
  params: {
    addressPrefixes: [
      addressSpace
    ]
    enableTelemetry: false
    location: location
    name: vnetName
    subnets: concat(
      [
        {
          addressPrefix: privateEndpointSubnetPrefix
          defaultOutboundAccess: false
          name: privateEndpointSubnetName
          networkSecurityGroupResourceId: privateEndpointNsg.outputs.resourceId
          privateEndpointNetworkPolicies: 'Enabled'
        }
        {
          addressPrefix: buildSubnetPrefix
          defaultOutboundAccess: false
          name: buildSubnetName
          natGatewayResourceId: buildNatGateway.outputs.resourceId
          networkSecurityGroupResourceId: buildNsg.outputs.resourceId
        }
        {
          addressPrefix: resolverInboundSubnetPrefix
          defaultOutboundAccess: false
          delegation: 'Microsoft.Network/dnsResolvers'
          name: resolverSubnetName
          networkSecurityGroupResourceId: resolverNsg.outputs.resourceId
        }
      ],
      fidelitySubnets
    )
    tags: tags
  }
}

module dnsResolver 'br/public:avm/res/network/dns-resolver:0.5.8' = {
  name: 'platform-dns-resolver-${suffix}'
  params: {
    enableTelemetry: false
    inboundEndpoints: [
      {
        name: 'in-${namePrefix}-platform-${suffix}'
        privateIpAddress: resolverIp
        privateIpAllocationMethod: 'Static'
        subnetResourceId: virtualNetwork.outputs.subnetResourceIds[2]
      }
    ]
    location: location
    name: 'dnspr-${namePrefix}-${suffix}'
    tags: tags
    virtualNetworkResourceId: virtualNetwork.outputs.resourceId
  }
}

output platformVnetId string = virtualNetwork.outputs.resourceId
output platformVnetName string = virtualNetwork.outputs.name
output privateEndpointSubnetId string = virtualNetwork.outputs.subnetResourceIds[0]
output buildSubnetId string = virtualNetwork.outputs.subnetResourceIds[1]
output resolverInboundIp string = resolverIp
