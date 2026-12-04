@export()
@description('Selects nodes in a site node pool using a Kubernetes label.')
type nodeLabel = {
  @description('The label key.')
  @minLength(1)
  key: string
  @description('The label value.')
  @minLength(1)
  value: string
}

@export()
@description('Egress settings supplied by a local-zone site.')
type egressSettings = {
  @description('Whether egress is direct or uses an explicit proxy.')
  mode: 'direct' | 'proxy'
  @description('The explicit proxy URL, or an empty string when mode is direct.')
  proxy: string
  @description('CIDR range of proxy addresses, required in proxy mode and empty in direct mode.')
  proxyAddressPrefix: string
  @description('Addresses and names that bypass the proxy.')
  @minLength(1)
  noProxy: string[]
}

@export()
@description('A signed OCI artefact identified by a tag or digest.')
type artefactReference = {
  @description('The artefact tag used when no digest is supplied.')
  @minLength(1)
  tag: string
  @description('Optional SHA-256 digest that takes precedence over the tag.')
  @minLength(1)
  digest: string?
}

@export()
@description('Values provided by a local-zone site adapter to the shared layers.')
type siteContract = {
  @description('Resource ID of the Arc-connected Kubernetes cluster.')
  @minLength(1)
  clusterResourceId: string
  @description('Node-pool labels for system, application and GPU workloads.')
  nodePoolLabels: {
    system: nodeLabel
    app: nodeLabel
    gpu: nodeLabel
  }
  @description('The Kubernetes storage class.')
  @minLength(1)
  storageClass: string
  @description('The Kubernetes Gateway API class.')
  @minLength(1)
  gatewayClass: string
  @description('The load-balancer class, or empty to use the cluster default.')
  loadBalancerClass: string
  @description('SQL Server endpoint in ODBC Server form: host,port.')
  @minLength(1)
  sqlEndpoint: string
  @description('CIDR range of SQL Server instances reached outside the cluster.')
  @minLength(1)
  sqlServerPrefix: string
  @description('The only currently supported SQL authentication mode.')
  sqlAuthentication: 'sql-login'
  @description('Namespace of the in-cluster model service.')
  @minLength(1)
  modelServingNamespace: string
  @description('HTTPS OpenAI-compatible endpoints keyed by model role.')
  modelEndpoints: {
    @minLength(1)
    reasoning: string
    @minLength(1)
    embedding: string
    @minLength(1)
    *: string
  }
  @description('Registry hostname, optionally with a port, without a scheme.')
  @minLength(1)
  registry: string
  @description('The site egress mode, proxy and bypass list.')
  egress: egressSettings
  @description('IPv4 addresses of the site DNS servers.')
  @minLength(1)
  dnsServers: string[]
  @description('CIDR range of private endpoints reached by the site.')
  @minLength(1)
  privateEndpointPrefix: string
  @description('CIDR range of the Kubernetes API server.')
  @minLength(1)
  apiServerPrefix: string
  @description('CIDR range of the operator network allowed to reach the Decision API through the local-zone ingress gateway.')
  @minLength(1)
  operatorNetworkPrefix: string
  @description('Fully qualified host name of the Service Bus namespace of the zone exchange.')
  @minLength(1)
  exchangeNamespace: string
  @description('Credential mode used by the boundary gateway.')
  identityMode: 'certificate' | 'workload-identity'
  @description('Tenant ID of the boundary gateway identity.')
  @minLength(1)
  gatewayTenantId: string
  @description('Client ID of the boundary gateway identity.')
  @minLength(1)
  gatewayClientId: string
}

@export()
@description('Maps site contract values to Flux post-build substitution variables. SITE_QUOTE is a double quote, which manifests put around a value that YAML could otherwise read as a boolean, a number or empty.')
func siteVariables(site siteContract) object => {
  SITE_QUOTE: '"'
  SITE_NODE_POOL_LABELS_SYSTEM_KEY: site.nodePoolLabels.system.key
  SITE_NODE_POOL_LABELS_SYSTEM_VALUE: site.nodePoolLabels.system.value
  SITE_NODE_POOL_LABELS_APP_KEY: site.nodePoolLabels.app.key
  SITE_NODE_POOL_LABELS_APP_VALUE: site.nodePoolLabels.app.value
  SITE_NODE_POOL_LABELS_GPU_KEY: site.nodePoolLabels.gpu.key
  SITE_NODE_POOL_LABELS_GPU_VALUE: site.nodePoolLabels.gpu.value
  SITE_STORAGE_CLASS: site.storageClass
  SITE_GATEWAY_CLASS: site.gatewayClass
  SITE_LOAD_BALANCER_CLASS: site.loadBalancerClass
  SITE_SQL_ENDPOINT: site.sqlEndpoint
  SITE_SQL_SERVER_PREFIX: site.sqlServerPrefix
  SITE_SQL_AUTHENTICATION: site.sqlAuthentication
  SITE_MODEL_SERVING_NAMESPACE: site.modelServingNamespace
  SITE_MODEL_ENDPOINTS_REASONING: site.modelEndpoints.reasoning
  SITE_MODEL_ENDPOINTS_EMBEDDING: site.modelEndpoints.embedding
  SITE_REGISTRY: site.registry
  SITE_EGRESS_MODE: site.egress.mode
  SITE_EGRESS_PROXY: site.egress.proxy
  SITE_EGRESS_PROXY_PREFIX: site.egress.proxyAddressPrefix
  SITE_EGRESS_PROXY_PORT: site.egress.mode == 'proxy' ? last(split(site.egress.proxy, ':')) : ''
  SITE_EGRESS_NO_PROXY: join(site.egress.noProxy, ',')
  SITE_DNS_SERVERS: join(site.dnsServers, ',')
  SITE_PRIVATE_ENDPOINT_PREFIX: site.privateEndpointPrefix
  SITE_API_SERVER_PREFIX: site.apiServerPrefix
  SITE_OPERATOR_NETWORK_PREFIX: site.operatorNetworkPrefix
  SITE_EXCHANGE_NAMESPACE: site.exchangeNamespace
  SITE_IDENTITY_MODE: site.identityMode
  SITE_GATEWAY_TENANT_ID: site.gatewayTenantId
  SITE_GATEWAY_CLIENT_ID: site.gatewayClientId
}
