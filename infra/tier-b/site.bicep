targetScope = 'resourceGroup'

@description('Run identifier in the form r followed by six lower-case hexadecimal characters.')
param run string
@description('Azure region for the site resources.')
param location string
@description('Azure Local instance region for resources deployed to its custom location.')
param azureLocalInstanceLocation string
@description('Resource ID of the Azure Local custom location.')
param customLocationId string
@description('Resource ID of the platform virtual network.')
param platformVnetId string
@description('Private endpoint address prefix of the platform.')
param privateEndpointPrefix string
@description('Resource ID of the platform Log Analytics workspace.')
param logAnalyticsWorkspaceId string
@description('Object ID of the Kubernetes runtime service principal.')
param k8sRuntimeFpaObjectId string
@description('Kubernetes version available on the Azure Local instance.')
param kubernetesVersion string
@description('Published Azure Arc networking extension version.')
param arcNetworkingExtensionVersion string
@description('Published WindowsAgent.SqlServer extension version.')
param sqlExtensionVersion string
@description('Ephemeral SSH public key used by the Azure Local Kubernetes cluster.')
param sshPublicKey string
@description('Resource ID of the SQL Server 2025 Azure Local gallery image.')
param sqlImageId string
@description('Private address of the SQL virtual machine.')
param sqlIpAddress string
@secure()
@description('Local administrator password for the SQL virtual machine.')
param sqlAdminPassword string
@description('Registry hostname used by Flux and workloads.')
param registry string
@description('Service Bus namespace hostname.')
param exchangeNamespace string
@description('Queue resource IDs keyed by queue name.')
param queueIds object
@description('Signed platform and workload release values from the built release.')
param release object
@description('Pinned Flux extension version.')
param fluxExtensionVersion string
@description('Pinned Azure Policy extension version.')
param policyExtensionVersion string
@description('Pinned Azure Monitor extension version.')
param monitorExtensionVersion string
@description('Pinned AKS Arc monitoring extension version; empty follows the stable release train with minor upgrades.')
param auditExtensionVersion string = ''
@description('Suspend reconciliation of workload releases.')
param releasesSuspended bool = true
param extraNamespaceVariables object = {}
@description('Whether the shared cluster configuration is deployed.')
param configureCluster bool = false
@description('OIDC issuer URL reported by the connected cluster after creation.')
param oidcIssuerUrl string = ''
@description('Tags applied to taggable site resources.')
param tags object = {}

var validRun = length(run) == 7 && startsWith(run, 'r') && empty(filter(range(1, 6), index => !contains('0123456789abcdef', substring(run, index, 1))))
var checkedRun = validRun ? run : fail('run must match ^r[0-9a-f]{6}$')
var namePrefix = 'tb${substring(checkedRun, 1, 6)}'
var sqlHostName = 'sql-${checkedRun}.cp-tierb.internal'
var clusterName = 'aks-${namePrefix}'
var siteTags = union(tags, {
  project: 'agents-on-the-critical-path'
  layer: 'tier-b-site'
  run: checkedRun
})
var roleDefinitions = {
  // Azure Arc Enabled Kubernetes Cluster User Role.
  clusterUser: '00493d72-78f6-4148-b6c5-d3ce8e4799dd'
  // Azure Arc Kubernetes Cluster Admin.
  clusterAdmin: '8393591c-06b9-48a2-a542-1bd6b377f6a2'
  serviceBusSender: '69a216fc-b8fb-44d8-bc22-1f3c2cd27a39'
  serviceBusReceiver: '4f6d3b9b-027b-4f4c-9142-0e5a2a2247e0'
}

resource gatewayIdentity 'Microsoft.ManagedIdentity/userAssignedIdentities@2024-11-30' = {
  name: 'id-${namePrefix}-gateway'
  location: location
  tags: siteTags
}

resource gatewayFederatedCredential 'Microsoft.ManagedIdentity/userAssignedIdentities/federatedIdentityCredentials@2024-11-30' = if (!empty(oidcIssuerUrl)) {
  parent: gatewayIdentity
  name: 'boundary-gateway'
  properties: {
    issuer: oidcIssuerUrl
    subject: 'system:serviceaccount:boundary-gateway:boundary-gateway'
    audiences: [
      'api://AzureADTokenExchange'
    ]
  }
}

module gatewayQueueRoles '../sites/cloud/modules/queue-role.bicep' = [for queue in items(queueIds): if (startsWith(queue.key, 'l2c-') || startsWith(queue.key, 'c2l-')) {
  name: guid(checkedRun, queue.key, 'tier-b-site-queue-role')
  scope: resourceGroup(split(queue.value, '/')[2], split(queue.value, '/')[4])
  params: {
    queueId: queue.value
    principalId: gatewayIdentity.properties.principalId
    principalName: gatewayIdentity.name
    roleDefinitionGuid: startsWith(queue.key, 'l2c-') ? roleDefinitions.serviceBusSender : roleDefinitions.serviceBusReceiver
    run: checkedRun
  }
}]

resource dnsZone 'Microsoft.Network/privateDnsZones@2024-06-01' = {
  name: 'cp-tierb.internal'
  location: 'global'
  tags: siteTags
}

resource dnsLink 'Microsoft.Network/privateDnsZones/virtualNetworkLinks@2024-06-01' = {
  parent: dnsZone
  name: 'platform-${checkedRun}'
  location: 'global'
  properties: {
    registrationEnabled: false
    virtualNetwork: {
      id: platformVnetId
    }
  }
  tags: siteTags
}

resource sqlDnsRecord 'Microsoft.Network/privateDnsZones/A@2024-06-01' = {
  parent: dnsZone
  name: 'sql-${checkedRun}'
  properties: {
    ttl: 60
    aRecords: [
      {
        ipv4Address: sqlIpAddress
      }
    ]
  }
}

// This existing resource is used only for its ID and scope, so its API version makes no request.
#disable-next-line use-recent-api-versions
resource connectedCluster 'Microsoft.Kubernetes/connectedClusters@2024-01-01' existing = {
  name: clusterName
}

// Azure Arc Enabled Kubernetes Cluster User Role.
resource clusterUserRole 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  name: guid(connectedCluster.id, deployer().objectId, roleDefinitions.clusterUser)
  scope: connectedCluster
  properties: {
    principalId: deployer().objectId
    principalType: 'ServicePrincipal'
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', '00493d72-78f6-4148-b6c5-d3ce8e4799dd')
  }
  dependsOn: [
    azureLocalSite
  ]
}

// Azure Arc Kubernetes Cluster Admin.
resource clusterAdminRole 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  name: guid(connectedCluster.id, deployer().objectId, roleDefinitions.clusterAdmin)
  scope: connectedCluster
  properties: {
    principalId: deployer().objectId
    principalType: 'ServicePrincipal'
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', '8393591c-06b9-48a2-a542-1bd6b377f6a2')
  }
  dependsOn: [
    azureLocalSite
  ]
}

module azureLocalSite '../sites/azure-local/main.bicep' = {
  name: 'azure-local-${checkedRun}'
  params: {
    location: azureLocalInstanceLocation
    customLocationId: customLocationId
    namePrefix: namePrefix
    tags: siteTags
    vmSwitchName: 'ConvergedSwitch(compute_management)'
    addressPrefix: '10.10.0.0/24'
    defaultGateway: '10.10.0.1'
    ipPoolStart: '10.10.0.101'
    ipPoolEnd: '10.10.0.199'
    vlan: 110
    dnsServers: [
      '192.168.1.254'
    ]
    kubernetesVersion: kubernetesVersion
    controlPlaneIp: '10.10.0.5'
    controlPlaneCount: 1
    controlPlaneVmSize: 'Standard_A4_v2'
    sshPublicKey: sshPublicKey
    adminGroupObjectIds: []
    podCidr: '10.42.0.0/16'
    systemVmSize: 'Standard_A4_v2'
    systemNodeCount: 1
    appVmSize: 'Standard_D8s_v3'
    appNodeCount: 1
    gpuVmSize: 'Standard_D8s_v3'
    gpuNodeCount: 0
    nodePoolLabels: {
      system: {
        key: 'critical-path/pool'
        value: 'system'
      }
      app: {
        key: 'critical-path/pool'
        value: 'app'
      }
      gpu: {
        key: 'critical-path/pool'
        value: 'gpu'
      }
    }
    arcNetworkingExtensionVersion: arcNetworkingExtensionVersion
    k8sRuntimeFpaObjectId: k8sRuntimeFpaObjectId
    loadBalancerAddresses: [
      '10.10.0.20-10.10.0.29'
    ]
    advertiseMode: 'ARP'
    sqlImageId: sqlImageId
    sqlIpAddress: sqlIpAddress
    sqlAdminUsername: 'cpadmin'
    sqlAdminPassword: sqlAdminPassword
    sqlProcessors: 4
    sqlMemoryMb: 16384
    sqlLicenseType: 'PAYG'
    sqlExtensionVersion: sqlExtensionVersion
    storageClass: 'default'
    loadBalancerClass: ''
    sqlHostName: sqlHostName
    modelServingNamespace: 'model-serving'
    modelEndpoints: {
      reasoning: 'https://model-reasoning.model-serving.svc.cluster.local:8443/v1'
      embedding: 'https://model-embedding.model-serving.svc.cluster.local:8443/v1'
    }
    registry: registry
    egress: {
      mode: 'direct'
      proxy: ''
      proxyAddressPrefix: ''
      noProxy: [
        '10.42.0.0/16'
        '10.96.0.0/12'
        '10.10.0.0/24'
        '.svc'
        '.cluster.local'
        privateEndpointPrefix
        sqlHostName
      ]
    }
    privateEndpointPrefix: privateEndpointPrefix
    operatorNetworkPrefix: '10.10.0.0/24'
    exchangeNamespace: exchangeNamespace
    gatewayTenantId: tenant().tenantId
    gatewayClientId: gatewayIdentity.properties.clientId
    platformRepository: release.platformRepository
    releaseRepository: release.releaseRepository
    platformArtefact: release.platformArtefact
    releaseArtefact: release.releaseArtefact
    platformPublicKey: release.platformPublicKey
    releasePublicKey: release.releasePublicKey
    platformPath: './azure-local-test'
    identityMode: 'workload-identity'
    configureCluster: configureCluster
    kubernetesAuditEvents: true
    auditExtensionVersion: auditExtensionVersion
    modelServingReleasePath: './model-serving'
    localDataReleasePath: './local-data-external'
    extraNamespaceVariables: extraNamespaceVariables
    releasesSuspended: releasesSuspended
    applicationNamespaces: [
      'decision-service'
      'workflow-host'
      'tool-gateway'
      'connector-host'
      'action-executor'
      'boundary-gateway'
      'evaluation-runner'
      'model-serving'
      'local-data'
    ]
    containerLogNamespaces: [
      'tier-a-tests'
    ]
    logAnalyticsWorkspaceId: logAnalyticsWorkspaceId
    fluxExtensionVersion: fluxExtensionVersion
    policyExtensionVersion: policyExtensionVersion
    monitorExtensionVersion: monitorExtensionVersion
  }
  dependsOn: [sqlDnsRecord]
}

output clusterName string = clusterName
output clusterConfigurationApplied bool = configureCluster && !empty(oidcIssuerUrl)
