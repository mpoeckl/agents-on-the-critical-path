targetScope = 'resourceGroup'

param localVnetId string
param remoteVnetId string
param peeringName string

resource remoteVnet 'Microsoft.Network/virtualNetworks@2025-01-01' existing = {
  name: last(split(remoteVnetId, '/'))
}

resource remotePeering 'Microsoft.Network/virtualNetworks/virtualNetworkPeerings@2025-01-01' = {
  parent: remoteVnet
  name: peeringName
  properties: {
    remoteVirtualNetwork: {
      id: localVnetId
    }
    allowVirtualNetworkAccess: true
    allowForwardedTraffic: true
    allowGatewayTransit: false
    useRemoteGateways: false
  }
}

output peeringId string = remotePeering.id
