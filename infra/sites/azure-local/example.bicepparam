using './main.bicep'

param location = 'example-region'
param customLocationId = '/subscriptions/00000000-0000-0000-0000-000000000000/resourceGroups/example-rg/providers/Microsoft.ExtendedLocation/customLocations/example'
param namePrefix = 'example'
param tags = {
  purpose: 'example-only'
}
param vmSwitchName = 'example-switch'
param addressPrefix = '192.0.2.0/24'
param defaultGateway = '192.0.2.1'
param ipPoolStart = '192.0.2.20'
param ipPoolEnd = '192.0.2.99'
param vlan = 100
param dnsServers = [
  '192.0.2.2'
]
param kubernetesVersion = '1.34.4'
param controlPlaneIp = '192.0.2.10'
param controlPlaneCount = 1
param controlPlaneVmSize = 'Standard_A4_v2'
param sshPublicKey = 'ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIExampleOnlyNotARealPublicKey example'
param adminGroupObjectIds = [
  '00000000-0000-0000-0000-000000000000'
]
param podCidr = '198.51.100.0/24'
param systemVmSize = 'Standard_A4_v2'
param systemNodeCount = 1
param appVmSize = 'Standard_A4_v2'
param appNodeCount = 1
param gpuVmSize = 'Standard_A4_v2'
param gpuNodeCount = 0
param nodePoolLabels = {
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
param arcNetworkingExtensionVersion = '0.2.15'
param k8sRuntimeFpaObjectId = '00000000-0000-0000-0000-000000000000'
param identityMode = 'certificate'
param configureCluster = true
param kubernetesAuditEvents = true
param auditExtensionVersion = ''
param loadBalancerAddresses = [
  '192.0.2.110-192.0.2.119'
]
param advertiseMode = 'ARP'
param sqlImageId = '/subscriptions/00000000-0000-0000-0000-000000000000/resourceGroups/example-rg/providers/Microsoft.AzureStackHCI/galleryImages/sql2025-windows-server2025'
param sqlIpAddress = '192.0.2.11'
param sqlAdminUsername = 'operator'
param sqlAdminPassword = az.getSecret('00000000-0000-0000-0000-000000000000', 'example-rg', 'example-vault', 'sql-admin-password')
param sqlProcessors = 4
param sqlMemoryMb = 8192
param sqlLicenseType = 'PAYG'
param sqlExtensionVersion = '1.1'
param storageClass = 'default'
param loadBalancerClass = ''
param sqlHostName = 'sql.example.invalid'
param modelServingNamespace = 'foundry-local'
param modelEndpoints = {
  reasoning: 'https://reasoning.example.invalid/v1'
  embedding: 'https://embedding.example.invalid/v1'
}
param registry = 'registry.example.invalid'
param egress = {
  mode: 'proxy'
  proxy: 'http://proxy.example.invalid:3128'
  proxyAddressPrefix: '192.0.2.0/24'
  noProxy: [
    '192.0.2.0/24'
    '198.51.100.0/24'
    '203.0.113.0/24'
    '.svc'
    '.cluster.local'
    'sql.example.invalid'
    'servicebus.example.invalid'
  ]
}
param privateEndpointPrefix = '203.0.113.0/24'
param operatorNetworkPrefix = '198.51.100.0/24'
param exchangeNamespace = 'servicebus.example.invalid'
param gatewayTenantId = '00000000-0000-0000-0000-000000000000'
param gatewayClientId = '00000000-0000-0000-0000-000000000000'
param platformRepository = 'oci://registry.example.invalid/releases/platform'
param releaseRepository = 'oci://registry.example.invalid/releases/local-zone'
param platformArtefact = {
  tag: 'test-only'
  digest: null
}
param releaseArtefact = {
  tag: 'test-only'
  digest: null
}
// TEST-ONLY public key. No corresponding private key is stored in this repository.
param platformPublicKey = '''
-----BEGIN PUBLIC KEY-----
MCowBQYDK2VwAyEAZchJTe+jW+HVx43/WWDrVKCaE3hDbqfD9bj3zm0M7TI=
-----END PUBLIC KEY-----
'''
// TEST-ONLY public key. No corresponding private key is stored in this repository.
param releasePublicKey = '''
-----BEGIN PUBLIC KEY-----
MCowBQYDK2VwAyEA89djeA09jFDN5Gii95fIJlHuMDZnOsBG0T/usZX/FRo=
-----END PUBLIC KEY-----
'''
param modelServingReleasePath = './model-serving'
param localDataReleasePath = './local-data'
param releasesSuspended = false
param applicationNamespaces = [
  'decision-service'
  'workflow-host'
  'tool-gateway'
  'connector-host'
  'action-executor'
  'boundary-gateway'
  'evaluation-runner'
]
param containerLogNamespaces = []
param logAnalyticsWorkspaceId = '/subscriptions/00000000-0000-0000-0000-000000000000/resourceGroups/example-rg/providers/Microsoft.OperationalInsights/workspaces/example'
param fluxExtensionVersion = '1.26.6'
param policyExtensionVersion = '1.21.0'
// Empty until a site reports the published version to pin (./deploy.sh extension-versions --site <run>);
// meanwhile the Azure Monitor extension follows the stable release train.
param monitorExtensionVersion = ''
