@description('Required. Azure region for the Service Bus namespace.')
param location string

@description('Required. Platform resource name prefix.')
param namePrefix string

@description('Required. Generation-specific resource suffix.')
@minLength(3)
param suffix string

@description('Required. Resource tags.')
param tags object

@description('Required. Private endpoint subnet resource ID.')
param privateEndpointSubnetId string

@description('Required. Private DNS zone resource ID for Service Bus.')
param privateDnsZoneId string

@description('Required. Number of Premium messaging units.')
param serviceBusCapacity int

var queues = loadJsonContent('../queues.json')
var namespaceName = 'sb-${namePrefix}-${suffix}'
var queueIds = reduce(queues, {}, (current, queue) => union(current, {
  '${queue.name}': resourceId(
    'Microsoft.ServiceBus/namespaces/queues',
    'sb-${namePrefix}-${suffix}',
    queue.name
  )
}))

module serviceBus 'br/public:avm/res/service-bus/namespace:0.17.2' = {
  name: 'platform-servicebus-namespace-${suffix}'
  params: {
    disableLocalAuth: true
    enableTelemetry: false
    location: location
    minimumTlsVersion: '1.2'
    name: namespaceName
    privateEndpoints: [
      {
        name: 'pe-sb-${namePrefix}-${suffix}'
        privateDnsZoneGroup: {
          privateDnsZoneGroupConfigs: [
            {
              privateDnsZoneResourceId: privateDnsZoneId
            }
          ]
        }
        service: 'namespace'
        subnetResourceId: privateEndpointSubnetId
      }
    ]
    publicNetworkAccess: 'Disabled'
    queues: [
      for queue in queues: {
        name: queue.name
        defaultMessageTimeToLive: queue.defaultMessageTimeToLive
        duplicateDetectionHistoryTimeWindow: 'PT10M'
        deadLetteringOnMessageExpiration: true
        enablePartitioning: false
        lockDuration: 'PT1M'
        maxDeliveryCount: 5
        requiresDuplicateDetection: true
        requiresSession: queue.requiresSession
      }
    ]
    skuObject: {
      capacity: serviceBusCapacity
      name: 'Premium'
    }
    tags: tags
    zoneRedundant: false
  }
}

// This existing resource is used only as a parent, so its API version makes no request.
#disable-next-line use-recent-api-versions
resource namespaceResource 'Microsoft.ServiceBus/namespaces@2024-01-01' existing = {
  name: namespaceName
}

// The AVM omits these network rule properties when public access is disabled.
resource networkRuleSet 'Microsoft.ServiceBus/namespaces/networkRuleSets@2026-01-01' = {
  parent: namespaceResource
  name: 'default'
  properties: {
    defaultAction: 'Deny'
    ipRules: []
    publicNetworkAccess: 'Disabled'
    trustedServiceAccessEnabled: false
    virtualNetworkRules: []
  }
  dependsOn: [
    serviceBus
  ]
}

output namespaceId string = serviceBus.outputs.resourceId
output host string = '${serviceBus.outputs.name}.servicebus.windows.net'
output queueIds object = queueIds
