targetScope = 'resourceGroup'

@description('Azure region for the fidelity edge resources.')
param location string

@description('Platform resource name prefix.')
param namePrefix string

@description('Generation-specific resource suffix.')
param suffix string

@description('Platform virtual network resource ID.')
param platformVnetId string

@description('Address space of the fidelity site networks.')
param fidelitySiteAddressSpace string

@description('Availability zones for Azure Firewall.')
param firewallAvailabilityZones int[]

@description('Resource tags.')
param tags object

var azureEnvironment = environment()
var resourceManagerFqdn = replace(replace(azureEnvironment.resourceManager, 'https://', ''), '/', '')
var entraLoginFqdn = replace(replace(azureEnvironment.authentication.loginEndpoint, 'https://', ''), '/', '')
var storageDomain = azureEnvironment.suffixes.storage

var allowedFqdns = [
  resourceManagerFqdn
  entraLoginFqdn
  'login.windows.net'
  '${location}.login.microsoft.com'
  '${location}.dp.kubernetesconfiguration.azure.com'
  'guestnotificationservice.azure.com'
  '*.his.arc.azure.com'
  '*.guestnotificationservice.azure.com'
  '*.servicebus.windows.net'
  'sts.windows.net'
  'mcr.microsoft.com'
  '*.data.mcr.microsoft.com'
  'linuxgeneva-microsoft.azurecr.io'
  'dl.k8s.io'
  'cdn.dl.k8s.io'
  'github.com'
  'release-assets.githubusercontent.com'
  'raw.githubusercontent.com'
  'get.helm.sh'
  'archive.ubuntu.com'
  'azure.archive.ubuntu.com'
  'security.ubuntu.com'
  'packages.microsoft.com'
  // https://huggingface.co/docs/hub/models-downloading#downloading-behind-a-proxy-or-firewall
  // cas-bridge.xethub.hf.co serves the downloads of clients without the Xet protocol, such as fetch.py:
  // https://discuss.huggingface.co/t/how-to-get-a-list-of-all-huggingface-download-redirections-to-whitelist/30486/16
  'huggingface.co'
  'cas-bridge.xethub.hf.co'
  'cas-server.xethub.hf.co'
  'cas-server.xethub-eu.hf.co'
  'transfer.xethub.hf.co'
  'transfer.xethub-eu.hf.co'
  'us.aws.cdn.hf.co'
  'us.gcp.cdn.hf.co'
  'cdn-lfs-us-1.hf.co'
  'cdn-lfs-eu-1.hf.co'
  'azcliprod.blob.${storageDomain}'
  'global.handler.control.monitor.azure.com'
  '${location}.handler.control.monitor.azure.com'
  '${location}.ingest.monitor.azure.com'
  '*.ods.opinsights.azure.com'
  '*.oms.opinsights.azure.com'
  '*.monitoring.azure.com'
]

module firewallPolicy 'br/public:avm/res/network/firewall-policy:0.4.0' = {
  name: 'fidelity-firewall-policy-${suffix}'
  params: {
    enableProxy: true
    enableTelemetry: false
    explicitProxy: {
      enableExplicitProxy: true
      enablePacFile: false
      httpPort: 8080
      httpsPort: 8443
    }
    location: location
    name: 'fwpol-${namePrefix}-fidelity-${suffix}'
    ruleCollectionGroups: [
      {
        name: 'fidelity-site-egress'
        priority: 100
        ruleCollections: [
          {
            action: {
              type: 'Allow'
            }
            name: 'fidelity-site-https'
            priority: 100
            ruleCollectionType: 'FirewallPolicyFilterRuleCollection'
            rules: [
              {
                name: 'fidelity-bootstrap-and-arc'
                ruleType: 'ApplicationRule'
                sourceAddresses: [
                  fidelitySiteAddressSpace
                ]
                targetFqdns: allowedFqdns
                protocols: [
                  {
                    protocolType: 'Http'
                    port: 80
                  }
                  {
                    protocolType: 'Https'
                    port: 443
                  }
                ]
              }
            ]
          }
        ]
      }
    ]
    tags: tags
    threatIntelMode: 'Deny'
    tier: 'Standard'
  }
}

module firewall 'br/public:avm/res/network/azure-firewall:0.11.1' = {
  name: 'fidelity-firewall-${suffix}'
  params: {
    applicationRuleCollections: []
    availabilityZones: firewallAvailabilityZones
    azureSkuTier: 'Standard'
    enableTelemetry: false
    firewallPolicyId: firewallPolicy.outputs.resourceId
    location: location
    name: 'fw-${namePrefix}-fidelity-${suffix}'
    networkRuleCollections: []
    publicIPAddressObject: {
      name: 'pip-${namePrefix}-fidelity-fw-${suffix}'
      publicIPAllocationMethod: 'Static'
      skuName: 'Standard'
      skuTier: 'Regional'
    }
    tags: tags
    threatIntelMode: 'Deny'
    virtualNetworkResourceId: platformVnetId
  }
}

module vpnGateway 'br/public:avm/res/network/virtual-network-gateway:0.12.0' = {
  name: 'fidelity-vpn-gateway-${suffix}'
  params: {
    clusterSettings: {
      clusterMode: 'activePassiveNoBgp'
    }
    enableTelemetry: false
    gatewayType: 'Vpn'
    location: location
    name: 'vpngw-${namePrefix}-fidelity-${suffix}'
    skuName: 'VpnGw1AZ'
    tags: tags
    virtualNetworkResourceId: platformVnetId
    vpnGatewayGeneration: 'Generation2'
    vpnType: 'RouteBased'
  }
}

@description('Private IP address of the Azure Firewall.')
output firewallPrivateIp string = firewall.outputs.privateIp

@description('Explicit proxy URL used by fidelity sites.')
output explicitProxyUrl string = 'http://${firewall.outputs.privateIp}:8080'

@description('Resource ID of the platform VPN gateway.')
output vpnGatewayId string = vpnGateway.outputs.resourceId
