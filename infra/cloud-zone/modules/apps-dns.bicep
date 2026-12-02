targetScope = 'resourceGroup'

param defaultDomain string
param staticIp string
param platformVnetId string
param tags object

resource domain 'Microsoft.Network/privateDnsZones@2024-06-01' = {
  name: defaultDomain
  location: 'global'
  tags: tags
}

resource records 'Microsoft.Network/privateDnsZones/A@2024-06-01' = [
  for recordName in ['*', '@']: {
    parent: domain
    name: recordName
    properties: {
      ttl: 300
      aRecords: [
        {
          ipv4Address: staticIp
        }
      ]
    }
  }
]

resource platformLink 'Microsoft.Network/privateDnsZones/virtualNetworkLinks@2024-06-01' = {
  parent: domain
  name: 'platform'
  location: 'global'
  properties: {
    registrationEnabled: false
    virtualNetwork: {
      id: platformVnetId
    }
  }
}
