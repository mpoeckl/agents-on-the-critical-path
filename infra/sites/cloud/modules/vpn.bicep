targetScope = 'resourceGroup'

param location string
param namePrefix string
param run string
param siteVnetId string
param platformVpnGatewayId string
@secure()
param vpnSharedKey string
param tags object

module gateway 'br/public:avm/res/network/virtual-network-gateway:0.12.0' = {
  name: 'site-vpn-gateway-${run}'
  params: {
    clusterSettings: {
      clusterMode: 'activePassiveNoBgp'
    }
    enableTelemetry: false
    gatewayType: 'Vpn'
    location: location
    name: 'vpngw-${namePrefix}-site-${run}'
    skuName: 'VpnGw1AZ'
    tags: tags
    virtualNetworkResourceId: siteVnetId
    vpnGatewayGeneration: 'Generation2'
    vpnType: 'RouteBased'
  }
}

resource siteToPlatform 'Microsoft.Network/connections@2025-01-01' = {
  name: 'cn-${namePrefix}-site-${run}-to-platform'
  location: location
  properties: {
    connectionType: 'Vnet2Vnet'
    #disable-next-line BCP035
    virtualNetworkGateway1: { id: gateway.outputs.resourceId }
    #disable-next-line BCP035
    virtualNetworkGateway2: { id: platformVpnGatewayId }
    sharedKey: vpnSharedKey
    enableBgp: false
    connectionProtocol: 'IKEv2'
  }
  tags: tags
}

resource platformToSite 'Microsoft.Network/connections@2025-01-01' = {
  name: 'cn-${namePrefix}-platform-to-site-${run}'
  location: location
  properties: {
    connectionType: 'Vnet2Vnet'
    #disable-next-line BCP035
    virtualNetworkGateway1: { id: platformVpnGatewayId }
    #disable-next-line BCP035
    virtualNetworkGateway2: { id: gateway.outputs.resourceId }
    sharedKey: vpnSharedKey
    enableBgp: false
    connectionProtocol: 'IKEv2'
  }
  tags: tags
}
