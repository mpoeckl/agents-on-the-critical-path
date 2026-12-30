using './main.bicep'

param site = {
  clusterResourceId: '/subscriptions/00000000-0000-0000-0000-000000000000/resourceGroups/example-rg/providers/Microsoft.Kubernetes/connectedClusters/example-cluster'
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
  storageClass: 'local-path'
  gatewayClass: 'istio'
  loadBalancerClass: ''
  sqlEndpoint: 'sql.example.invalid,1433'
  sqlServerPrefix: '10.50.0.0/24'
  sqlAuthentication: 'sql-login'
  modelServingNamespace: 'foundry-local'
  modelEndpoints: {
    reasoning: 'https://reasoning.example.invalid/v1'
    embedding: 'https://embedding.example.invalid/v1'
  }
  registry: 'example.azurecr.io'
  egress: {
    mode: 'direct'
    proxy: ''
    proxyAddressPrefix: ''
    noProxy: [
      '10.0.0.0/8'
      '10.96.0.0/12'
      '10.20.0.0/24'
      '10.30.0.0/16'
      '.svc'
      '.cluster.local'
      'servicebus.example.invalid'
      'sql.example.invalid'
    ]
  }
  dnsServers: [
    '10.0.0.4'
  ]
  privateEndpointPrefix: '10.30.0.0/16'
  apiServerPrefix: '10.20.0.0/24'
  operatorNetworkPrefix: '10.40.0.0/16'
  exchangeNamespace: 'servicebus.example.invalid'
  identityMode: 'workload-identity'
  gatewayTenantId: '00000000-0000-0000-0000-000000000001'
  gatewayClientId: '00000000-0000-0000-0000-000000000002'
}
param platformRepository = 'oci://example.azurecr.io/releases/platform'
param releaseRepository = 'oci://example.azurecr.io/releases/local-zone'
param platformArtefact = {
  tag: 'test-only'
  digest: 'sha256:0000000000000000000000000000000000000000000000000000000000000000'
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
param releasesSuspended = false
param applicationNamespaces = [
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
param containerLogNamespaces = [
  'tier-a-tests'
]
param logAnalyticsWorkspaceId = '/subscriptions/00000000-0000-0000-0000-000000000000/resourceGroups/example-rg/providers/Microsoft.OperationalInsights/workspaces/example'
param fluxExtensionVersion = '1.26.6'
param policyExtensionVersion = '1.21.0'
// Empty until a site reports the published version to pin (./deploy.sh extension-versions --site <run>);
// meanwhile the Azure Monitor extension follows the stable release train.
param monitorExtensionVersion = ''
param tags = {
  purpose: 'example-only'
}
