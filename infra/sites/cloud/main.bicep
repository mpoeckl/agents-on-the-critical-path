targetScope = 'resourceGroup'

import { siteContract } from '../../local-zone/contract.bicep'

@description('Azure region for the site resources.')
param location string
@description('Lower-case resource-name prefix.')
@minLength(1)
param namePrefix string
@description('Run identifier in the form r followed by six lower-case hexadecimal characters.')
param run string
@description('Cloud-site profile.')
@allowed([
  'lean'
  'gpu'
  'fidelity'
])
param profile string
param addressSpace string
param nodeSubnetPrefix string
param gatewaySubnetPrefix string = ''
param sqlSubnetPrefix string = ''
param platformVnetId string
param platformVpnGatewayId string = ''
param egressProxyUrl string = ''
param registryDataHost string = ''
@secure()
param vpnSharedKey string = ''
@secure()
param sqlAdminPassword string = ''
param cloudVnetId string
param resolverInboundIp string
param privateEndpointPrefix string
param keyVaultId string
param keyVaultName string
param logAnalyticsWorkspaceId string
@description('Optional resource ID of the data collection endpoint for cluster configuration.')
param dataCollectionEndpointId string = ''
@description('Resource ID of the platform telemetry data collection rule.')
param telemetryDataCollectionRuleId string = ''
@description('Azure Monitor logs ingestion endpoint for the telemetry collector.')
param telemetryLogsEndpoint string = ''
@description('Azure Monitor traces ingestion endpoint for the telemetry collector.')
param telemetryTracesEndpoint string = ''
@description('Azure Monitor metrics ingestion endpoint for the telemetry collector.')
param telemetryMetricsEndpoint string = ''
param serviceBusHost string
param queueIds object
param registryId string
param registryLoginServer string
param pullTokenName string
param nodeSize string
@description('SQL Server VM size for the fidelity profile.')
param sqlVmSize string = 'Standard_E4s_v6'
@description('Marketplace image for the fidelity SQL Server VM.')
param sqlImage {
  publisher: string
  offer: string
  sku: string
  version: string
} = {
  publisher: 'MicrosoftSQLServer'
  offer: 'sql2025-ws2025'
  sku: 'entdev-gen2'
  version: ''
}
var sqlImageBom = loadYamlContent('../../bom.yaml', '$.site[6]')
var sqlImageBomVersion = sqlImageBom.name == 'SQL Server 2025 on Windows Server 2025, Enterprise Developer'
  ? sqlImageBom.version
  : fail('The SQL marketplace image was not found in the bill of materials')
var resolvedSqlImage = union(sqlImage, {
  version: empty(sqlImage.version) ? sqlImageBomVersion : sqlImage.version
})
@description('Agent pools with Kubernetes labels and taints.')
param agentPools {
  name: string
  count: int
  size: string
  labels: string[]
  taints: string[]
}[] = []
@description('Marketplace image reference with an explicit version.')
param nodeImage {
  publisher: string
  offer: string
  sku: string
  version: string
}
@secure()
@description('Cloud-init document used for the node first boot.')
param customData string
@description('Names of node machines that already exist; they keep the custom data they were created with.')
param existingNodeNames array = []
@allowed([
  'workload-identity'
  'certificate'
])
param identityMode string
@description('Gateway application principal ID, used only in certificate mode.')
param gatewayPrincipalId string
@description('Gateway application client ID, or empty in workload identity mode.')
param gatewayClientId string
@description('Gateway tenant ID, or empty in workload identity mode.')
param gatewayTenantId string
@description('OIDC issuer URL from the Arc-connected cluster; empty during phase one.')
param oidcIssuerUrl string
param configureCluster bool
@description('Suspend reconciliation of workload release configurations.')
param releasesSuspended bool = false
param release object
param extraNamespaceVariables object = {}
param releaseArtefactOverrides object = {}
param fluxExtensionVersion string
param policyExtensionVersion string
param monitorExtensionVersion string
param tags object

var validRun = length(run) == 7 && startsWith(run, 'r') && empty(filter(range(1, 6), index => !contains('0123456789abcdef', substring(run, index, 1))))
var checkedRun = validRun ? run : fail('run must match ^r[0-9a-f]{6}$')
var clusterName = 'arc-${namePrefix}-${checkedRun}'
var gatewayIdParts = split(platformVpnGatewayId, '/')
var validPlatformGatewayId = length(gatewayIdParts) == 9
  ? empty(gatewayIdParts[0]) && toLower(gatewayIdParts[1]) == 'subscriptions' && !empty(gatewayIdParts[2]) && toLower(gatewayIdParts[3]) == 'resourcegroups' && !empty(gatewayIdParts[4]) && toLower(gatewayIdParts[5]) == 'providers' && toLower(gatewayIdParts[6]) == 'microsoft.network' && toLower(gatewayIdParts[7]) == 'virtualnetworkgateways' && !empty(gatewayIdParts[8])
  : false
var proxyParts = split(egressProxyUrl, ':')
var proxyHost = length(proxyParts) == 3 && startsWith(proxyParts[1], '//') ? substring(proxyParts[1], 2) : ''
var proxyPort = length(proxyParts) == 3 ? proxyParts[2] : ''
var validProxyPort = !empty(proxyPort) && length(proxyPort) <= 5 && empty(filter(range(0, length(proxyPort)), index => !contains('0123456789', substring(proxyPort, index, 1))))
  ? int(proxyPort) >= 1 && int(proxyPort) <= 65535
  : false
var proxyOctets = split(proxyHost, '.')
var validProxyHost = length(proxyOctets) == 4 && empty(filter(proxyOctets, octet => empty(octet) || length(octet) > 3 || !empty(filter(range(0, length(octet)), index => !contains('0123456789', substring(octet, index, 1)))) || (length(octet) > 1 && startsWith(octet, '0')) || (empty(octet) || length(octet) > 3 || !empty(filter(range(0, length(octet)), index => !contains('0123456789', substring(octet, index, 1)))) ? false : int(octet) > 255)))
var validProxy = length(proxyParts) == 3 && proxyParts[0] == 'http' && validProxyHost && validProxyPort
var checkedProfile = (profile == 'fidelity'
  ? validPlatformGatewayId && validProxy && !empty(registryDataHost) && !empty(sqlSubnetPrefix) && !empty(vpnSharedKey) && !empty(sqlAdminPassword)
  : empty(platformVpnGatewayId) && empty(egressProxyUrl) && empty(sqlSubnetPrefix) && empty(vpnSharedKey) && empty(sqlAdminPassword))
  ? profile
  : fail('fidelity requires sqlSubnetPrefix, vpnSharedKey, sqlAdminPassword, a platform VPN gateway resource ID, an http proxy URL with an IPv4 host and port, and registryDataHost; fidelity-only values must be empty otherwise')
var siteTags = union(tags, {
  profile: checkedProfile
})
var checkedRegistry = !empty(registryId) && !empty(pullTokenName) && !empty(registryLoginServer)
  ? registryLoginServer
  : fail('registryId, pullTokenName and registryLoginServer are required')
var effectiveGatewayClientId = identityMode == 'workload-identity'
  ? identities.outputs.gatewayClientId
  : gatewayClientId
var effectiveGatewayTenantId = identityMode == 'workload-identity'
  ? tenant().tenantId
  : gatewayTenantId
var telemetryNamespaceVariables = identityMode == 'workload-identity' ? {
  'telemetry-collector': {
    SITE_TELEMETRY_CLIENT_ID: identities.outputs.telemetryClientId
    SITE_TELEMETRY_TENANT_ID: effectiveGatewayTenantId
    SITE_TELEMETRY_LOGS_ENDPOINT: telemetryLogsEndpoint
    SITE_TELEMETRY_TRACES_ENDPOINT: telemetryTracesEndpoint
    SITE_TELEMETRY_METRICS_ENDPOINT: telemetryMetricsEndpoint
  }
} : {}
var siteResourceId = resourceId('Microsoft.Kubernetes/connectedClusters', clusterName)
var directEgressNoProxy = [
  '10.42.0.0/16'
  '10.43.0.0/16'
  addressSpace
  '.svc'
  '.cluster.local'
  privateEndpointPrefix
  'sql.local-data.svc.cluster.local'
]
var sqlAddress = profile == 'fidelity' ? cidrHost(sqlSubnetPrefix, 3) : ''
var fidelityNoProxy = concat(directEgressNoProxy, profile == 'fidelity' ? [
  sqlAddress
] : [], union([
  registryLoginServer
  registryDataHost
  serviceBusHost
  '${keyVaultName}${environment().suffixes.keyvaultDns}'
  '169.254.169.254'
], map(filter([
  telemetryLogsEndpoint
  telemetryMetricsEndpoint
], endpoint => !empty(endpoint)), endpoint => split(split(endpoint, '://')[1], '/')[0])))
var validNoProxy = empty(filter(fidelityNoProxy, value => empty(value) || !empty(filter(range(0, length(value)), index => !contains('abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789.-/:', substring(value, index, 1))))))
var checkedNoProxy = validNoProxy ? fidelityNoProxy : fail('fidelity bypass entries must contain only host, port or CIDR characters')
var siteEgress = {
  mode: checkedProfile == 'fidelity' ? 'proxy' : 'direct'
  proxy: checkedProfile == 'fidelity' ? egressProxyUrl : ''
  proxyAddressPrefix: checkedProfile == 'fidelity' ? '${proxyHost}/32' : ''
  noProxy: checkedProfile == 'fidelity' ? checkedNoProxy : directEgressNoProxy
}
var poolNames = map(agentPools, pool => pool.name)
var invalidPoolNames = filter(agentPools, pool => length(pool.name) < 1 || length(pool.name) > 8 || !contains('abcdefghijklmnopqrstuvwxyz', take(pool.name, 1)) || !empty(filter(range(0, length(pool.name)), index => !contains('abcdefghijklmnopqrstuvwxyz0123456789', substring(pool.name, index, 1)))))
var invalidPoolSizes = filter(agentPools, pool => pool.count < 0 || pool.count > 5 || empty(pool.size))
var invalidPoolSettings = filter(agentPools, pool => !empty(filter(concat(pool.labels, pool.taints), value => empty(value) || !empty(filter(range(0, length(value)), index => !contains('abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789/._-=:', substring(value, index, 1)))))))
var validPools = empty(invalidPoolNames) && empty(invalidPoolSizes) && empty(invalidPoolSettings) && length(union(poolNames, poolNames)) == length(poolNames)
var checkedPools = validPools ? agentPools : fail('agentPools require unique names matching ^[a-z][a-z0-9]{0,7}$, counts from 0 to 5 and non-empty sizes')
var profilePoolsValid = profile == 'lean'
  ? empty(checkedPools)
  : length(checkedPools) == 1
      ? profile == 'gpu'
          ? checkedPools[0].name == 'gpu' && checkedPools[0].count == 1 && contains(checkedPools[0].labels, 'critical-path/gpu=true') && empty(filter(checkedPools[0].labels, label => startsWith(label, 'critical-path/gpu=') && label != 'critical-path/gpu=true')) && contains(checkedPools[0].taints, 'nvidia.com/gpu=present:NoSchedule') && empty(filter(checkedPools[0].taints, taint => startsWith(taint, 'nvidia.com/gpu=') && taint != 'nvidia.com/gpu=present:NoSchedule'))
          : checkedPools[0].name == 'app' && checkedPools[0].count >= 2 && checkedPools[0].count <= 5 && contains(checkedPools[0].labels, 'critical-path/app=true') && empty(filter(checkedPools[0].labels, label => startsWith(label, 'critical-path/app=') && label != 'critical-path/app=true')) && empty(checkedPools[0].taints)
      : false
var profilePools = profilePoolsValid ? checkedPools : fail('lean requires no agent pools; gpu requires one gpu agent with the GPU label and taint; fidelity requires one app pool with 2 to 5 app-labelled nodes and no taints')
var agentNodeSpecs = flatten(map(profilePools, pool => map(range(0, pool.count), index => {
  pool: pool.name
  index: index
  size: pool.size
  labels: pool.labels
  taints: pool.taints
})))
var validNodeSubnetPrefix = !empty(nodeSubnetPrefix) && empty(filter(range(0, length(nodeSubnetPrefix)), index => !contains('0123456789./', substring(nodeSubnetPrefix, index, 1))))
var checkedNodeSubnetPrefix = validNodeSubnetPrefix ? nodeSubnetPrefix : fail('nodeSubnetPrefix must be an IPv4 CIDR')
var serverAddress = cidrHost(checkedNodeSubnetPrefix, 4)
var nodeCount = 1 + length(agentNodeSpecs)
var joinSecretName = 'site-${checkedRun}-join'

module network 'modules/network.bicep' = {
  name: 'site-network-${checkedRun}'
  params: {
    location: location
    namePrefix: namePrefix
    run: checkedRun
    addressSpace: addressSpace
    nodeSubnetPrefix: checkedNodeSubnetPrefix
    gatewaySubnetPrefix: gatewaySubnetPrefix
    sqlSubnetPrefix: sqlSubnetPrefix
    profile: profile
    resolverInboundIp: resolverInboundIp
    privateEndpointPrefix: privateEndpointPrefix
    tags: siteTags
  }
}

module sqlVm 'modules/sql-vm.bicep' = if (checkedProfile == 'fidelity') {
  name: 'site-sql-vm-${checkedRun}'
  params: {
    location: location
    namePrefix: namePrefix
    run: checkedRun
    subnetId: network.outputs.sqlSubnetId
    address: sqlAddress
    vmSize: sqlVmSize
    image: resolvedSqlImage
    adminPassword: sqlAdminPassword
    tags: siteTags
  }
}

module vpn 'modules/vpn.bicep' = if (checkedProfile == 'fidelity') {
  name: 'site-vpn-${checkedRun}'
  params: {
    location: location
    namePrefix: namePrefix
    run: checkedRun
    siteVnetId: network.outputs.vnetId
    platformVpnGatewayId: platformVpnGatewayId
    vpnSharedKey: vpnSharedKey
    tags: siteTags
  }
}

module identities 'modules/identities.bicep' = {
  name: 'site-identities-${checkedRun}'
  params: {
    location: location
    namePrefix: namePrefix
    run: checkedRun
    identityMode: identityMode
    gatewayPrincipalId: gatewayPrincipalId
    oidcIssuerUrl: oidcIssuerUrl
    keyVaultId: keyVaultId
    keyVaultName: keyVaultName
    profile: checkedProfile
    queueIds: queueIds
    tags: siteTags
  }
}

module telemetryRole 'modules/telemetry-role.bicep' = if (identityMode == 'workload-identity' && !empty(telemetryDataCollectionRuleId)) {
  name: 'site-telemetry-role-${checkedRun}'
  scope: resourceGroup(split(telemetryDataCollectionRuleId, '/')[2], split(telemetryDataCollectionRuleId, '/')[4])
  params: {
    dataCollectionRuleId: telemetryDataCollectionRuleId
    principalId: identities.outputs.telemetryPrincipalId
    run: checkedRun
  }
}

module node 'modules/node.bicep' = {
  name: 'site-node-${checkedRun}'
  params: {
    location: location
    namePrefix: namePrefix
    run: checkedRun
    subnetId: network.outputs.nodeSubnetId
    identityResourceId: identities.outputs.bootstrapIdentityResourceId
    nodeSize: nodeSize
    nodeImage: nodeImage
    role: 'server'
    pool: ''
    index: 0
    serverAddress: serverAddress
    nodeSubnetPrefix: checkedNodeSubnetPrefix
    nodeCount: nodeCount
    nodeLabels: 'critical-path/system=true,critical-path/app=true'
    nodeTaints: ''
    egressProxy: siteEgress.proxy
    egressNoProxy: checkedProfile == 'fidelity' ? join(siteEgress.noProxy, ',') : ''
    joinSecretName: joinSecretName
    customData: customData
    existingNodeNames: existingNodeNames
    tags: siteTags
  }
  dependsOn: [
    vpn
  ]
}

module agentNodes 'modules/node.bicep' = [for spec in agentNodeSpecs: {
  name: 'site-node-${checkedRun}-${spec.pool}-${spec.index}'
  params: {
    location: location
    namePrefix: namePrefix
    run: checkedRun
    subnetId: network.outputs.nodeSubnetId
    identityResourceId: identities.outputs.bootstrapIdentityResourceId
    nodeSize: spec.size
    nodeImage: nodeImage
    role: 'agent'
    pool: spec.pool
    index: spec.index
    serverAddress: serverAddress
    nodeSubnetPrefix: checkedNodeSubnetPrefix
    nodeCount: nodeCount
    nodeLabels: join(spec.labels, ',')
    nodeTaints: join(spec.taints, ',')
    egressProxy: siteEgress.proxy
    egressNoProxy: checkedProfile == 'fidelity' ? join(siteEgress.noProxy, ',') : ''
    joinSecretName: joinSecretName
    customData: customData
    existingNodeNames: existingNodeNames
    tags: siteTags
  }
  dependsOn: [
    node
  ]
}]

resource siteVnet 'Microsoft.Network/virtualNetworks@2026-05-01' existing = {
  name: 'vnet-${namePrefix}-site-${checkedRun}'
}

resource platformPeering 'Microsoft.Network/virtualNetworks/virtualNetworkPeerings@2026-05-01' = if (checkedProfile != 'fidelity') {
  parent: siteVnet
  name: 'peer-${namePrefix}-site-${checkedRun}-to-platform'
  properties: {
    remoteVirtualNetwork: {
      id: platformVnetId
    }
    allowVirtualNetworkAccess: true
    allowForwardedTraffic: true
    allowGatewayTransit: false
    useRemoteGateways: false
  }
  dependsOn: [
    network
  ]
}

resource cloudPeering 'Microsoft.Network/virtualNetworks/virtualNetworkPeerings@2026-05-01' = {
  parent: siteVnet
  name: 'peer-${namePrefix}-site-${checkedRun}-to-cloud'
  properties: {
    remoteVirtualNetwork: {
      id: cloudVnetId
    }
    allowVirtualNetworkAccess: true
    allowForwardedTraffic: true
    allowGatewayTransit: false
    useRemoteGateways: false
  }
  dependsOn: [
    network
  ]
}

module platformRemotePeering 'modules/remote-peering.bicep' = if (checkedProfile != 'fidelity') {
  name: 'platform-site-peering-${checkedRun}'
  scope: resourceGroup(split(platformVnetId, '/')[2], split(platformVnetId, '/')[4])
  params: {
    localVnetId: network.outputs.vnetId
    remoteVnetId: platformVnetId
    peeringName: 'peer-platform-to-site-${checkedRun}'
  }
}

module cloudRemotePeering 'modules/remote-peering.bicep' = {
  name: 'cloud-site-peering-${checkedRun}'
  scope: resourceGroup(split(cloudVnetId, '/')[2], split(cloudVnetId, '/')[4])
  params: {
    localVnetId: network.outputs.vnetId
    remoteVnetId: cloudVnetId
    peeringName: 'peer-cloud-to-site-${checkedRun}'
  }
}

module clusterConfiguration '../../local-zone/main.bicep' = if (configureCluster) {
  name: 'site-cluster-configuration-${checkedRun}'
  params: {
    site: {
      clusterResourceId: siteResourceId
      nodePoolLabels: {
        system: {
          key: 'critical-path/system'
          value: 'true'
        }
        app: {
          key: 'critical-path/app'
          value: 'true'
        }
        gpu: {
          key: 'critical-path/gpu'
          value: 'true'
        }
      }
      storageClass: 'local-path'
      gatewayClass: 'istio'
      loadBalancerClass: ''
      sqlEndpoint: checkedProfile == 'fidelity' ? '${sqlAddress},1433' : 'sql.local-data.svc.cluster.local,1433'
      sqlServerPrefix: checkedProfile == 'fidelity' ? sqlSubnetPrefix : nodeSubnetPrefix
      sqlAuthentication: 'sql-login'
      modelServingNamespace: 'model-serving'
      modelEndpoints: {
        reasoning: 'https://model-reasoning.model-serving.svc.cluster.local:8443/v1'
        embedding: 'https://model-embedding.model-serving.svc.cluster.local:8443/v1'
      }
      registry: checkedRegistry
      egress: siteEgress
      dnsServers: [
        resolverInboundIp
      ]
      privateEndpointPrefix: privateEndpointPrefix
      apiServerPrefix: nodeSubnetPrefix
      operatorNetworkPrefix: addressSpace
      exchangeNamespace: serviceBusHost
      identityMode: identityMode
      gatewayTenantId: effectiveGatewayTenantId
      gatewayClientId: effectiveGatewayClientId
    }
    platformRepository: release.?platformRepository ?? ''
    releaseRepository: release.?releaseRepository ?? ''
    platformArtefact: release.?platformArtefact ?? {
      tag: 'unconfigured'
    }
    releaseArtefact: release.?releaseArtefact ?? {
      tag: 'unconfigured'
    }
    platformPublicKey: release.?platformPublicKey ?? ''
    releasePublicKey: release.?releasePublicKey ?? ''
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
      'release-check'
    ]
    extraNamespaceVariables: union(extraNamespaceVariables, telemetryNamespaceVariables)
    releaseArtefactOverrides: releaseArtefactOverrides
    modelServingReleasePath: profile == 'gpu' ? './model-serving-gpu' : './model-serving'
    localDataReleasePath: profile == 'fidelity' ? './local-data-external' : './local-data'
    containerLogNamespaces: [
      'tier-a-tests'
    ]
    logAnalyticsWorkspaceId: logAnalyticsWorkspaceId
    dataCollectionEndpointId: dataCollectionEndpointId
    fluxExtensionVersion: fluxExtensionVersion
    policyExtensionVersion: policyExtensionVersion
    monitorExtensionVersion: monitorExtensionVersion
    tags: siteTags
  }
  dependsOn: [
    platformPeering
    cloudPeering
    platformRemotePeering
    cloudRemotePeering
    vpn
    sqlVm
  ]
}

output clusterName string = clusterName
output nodeName string = node.outputs.nodeName
output agentNodeNames array = [for (spec, index) in agentNodeSpecs: agentNodes[index].outputs.nodeName]
output serverAddress string = serverAddress
output bootstrapIdentityName string = identities.outputs.bootstrapIdentityName
output gatewayIdentityName string = identityMode == 'workload-identity' ? identities.outputs.gatewayIdentityName : ''
output gatewayClientId string = effectiveGatewayClientId
output clusterConfigurationApplied bool = configureCluster
output identityMode string = identityMode
output oidcIssuerUrl string = oidcIssuerUrl
output siteContract siteContract = {
  clusterResourceId: siteResourceId
  nodePoolLabels: {
    system: {
      key: 'critical-path/system'
      value: 'true'
    }
    app: {
      key: 'critical-path/app'
      value: 'true'
    }
    gpu: {
      key: 'critical-path/gpu'
      value: 'true'
    }
  }
  storageClass: 'local-path'
  gatewayClass: 'istio'
  loadBalancerClass: ''
  sqlEndpoint: checkedProfile == 'fidelity' ? '${sqlAddress},1433' : 'sql.local-data.svc.cluster.local,1433'
  sqlServerPrefix: checkedProfile == 'fidelity' ? sqlSubnetPrefix : nodeSubnetPrefix
  sqlAuthentication: 'sql-login'
  modelServingNamespace: 'model-serving'
  modelEndpoints: {
    reasoning: 'https://model-reasoning.model-serving.svc.cluster.local:8443/v1'
    embedding: 'https://model-embedding.model-serving.svc.cluster.local:8443/v1'
  }
  registry: checkedRegistry
  egress: siteEgress
  dnsServers: [
    resolverInboundIp
  ]
  privateEndpointPrefix: privateEndpointPrefix
  apiServerPrefix: nodeSubnetPrefix
  operatorNetworkPrefix: addressSpace
  exchangeNamespace: serviceBusHost
  identityMode: identityMode
  gatewayTenantId: effectiveGatewayTenantId
  gatewayClientId: effectiveGatewayClientId
}
