targetScope = 'resourceGroup'

import { imageValid, provisioningSpec } from '../functions.bicep'

param location string
param namePrefix string
param environmentName string
param environmentDefaultDomain string
param unitIdentities object
param telemetryCollectorIdentity object
param telemetryCollectorImage string
param telemetryTracesEndpoint string
param telemetryLogsEndpoint string
param telemetryMetricsEndpoint string
param deploymentEnvironment string
param sqlAdminIdentityId string
param sqlAdminClientId string
param images object
param workerImages object = images
param deployApps bool
param deployTelemetryCanary bool
param registryLoginServer string
param sqlServerFqdn string
param sqlDatabaseName string
param serviceBusHost string
param cloudModelEnvironment string
param openAiEndpoint string
param contentSafetyEndpoint string
param notificationLinkBase string
param deployPartnerPath bool
param apiManagementGatewayHost string
param partnerTokenIssuer string
param partnerTokenAudience string
param apiManagementSubnetPrefix string
param tags object

// Validate the images only when a phase uses them: without images and apps, nothing is checked.
var noImages = {
  'workflow-host': ''
  'exchange-relay': ''
  'notification-service': ''
  'partner-exchange': ''
}
var validatedImages = empty(images) && !deployApps ? noImages : {
  'workflow-host': imageValid('workflow-host', registryLoginServer, images) ? images['workflow-host'] : fail('Invalid workflow-host image digest.')
  'exchange-relay': imageValid('exchange-relay', registryLoginServer, images) ? images['exchange-relay'] : fail('Invalid exchange-relay image digest.')
  'notification-service': imageValid('notification-service', registryLoginServer, images) ? images['notification-service'] : fail('Invalid notification-service image digest.')
  'partner-exchange': imageValid('partner-exchange', registryLoginServer, images) ? images['partner-exchange'] : fail('Invalid partner-exchange image digest.')
}
var validatedWorkerImages = !deployApps ? noImages : {
  'workflow-host': imageValid('workflow-host', registryLoginServer, workerImages) ? workerImages['workflow-host'] : fail('Invalid worker workflow-host image digest.')
  'exchange-relay': imageValid('exchange-relay', registryLoginServer, workerImages) ? workerImages['exchange-relay'] : fail('Invalid worker exchange-relay image digest.')
  'notification-service': imageValid('notification-service', registryLoginServer, workerImages) ? workerImages['notification-service'] : fail('Invalid worker notification-service image digest.')
  'partner-exchange': imageValid('partner-exchange', registryLoginServer, workerImages) ? workerImages['partner-exchange'] : fail('Invalid worker partner-exchange image digest.')
}
var validatedTelemetryCollectorImage = !deployApps ? '' : imageValid(
  'thirdparty/opentelemetry-collector-contrib',
  registryLoginServer,
  {
    'thirdparty/opentelemetry-collector-contrib': telemetryCollectorImage
  }
) ? telemetryCollectorImage : fail('Invalid telemetry collector image digest.')
var workflowHostIdentityId = unitIdentities['workflow-host'].id
var telemetryCollectorEndpoint = 'https://${namePrefix}-telemetry-collector.internal.${environmentDefaultDomain}'

var generatedCollectorConfig = loadYamlContent('../../../config/telemetry/collector.yaml')
var cloudCollectorConfig = loadTextContent('../collector-cloud.yaml')
var catalogue = loadTextContent('../../../config/exchange/message-types.yaml')
var partners = loadTextContent('../../../config/exchange/partners.yaml')
var model = loadTextContent('../../../config/models/cloud-inner-loop.yaml')
var tierAModel = loadTextContent('../../../config/models/cloud-tier-a.yaml')
var chatProfile = loadTextContent('../../../config/models/profiles/chat-tools-structured-v1.yaml')
var chatCompletionProfile = loadTextContent('../../../config/models/profiles/chat-tools-structured-completion-v1.yaml')
var embeddingsProfile = loadTextContent('../../../config/models/profiles/embeddings-v1.yaml')
var agent = loadTextContent('../../../config/agents/hello-intake-1.yaml')
var prompt = loadTextContent('../../../config/agents/prompts/hello-intake-v1.txt')

var workers = [
  {
    name: 'workflow-host'
    secrets: [
      { name: 'exchange-message-types-yaml', value: catalogue }
      { name: 'models-cloud-inner-loop-yaml', value: model }
      { name: 'models-cloud-tier-a-yaml', value: tierAModel }
      { name: 'models-profiles-chat-tools-structured-v1-yaml', value: chatProfile }
      { name: 'models-profiles-chat-tools-structured-completion-v1-yaml', value: chatCompletionProfile }
      { name: 'models-profiles-embeddings-v1-yaml', value: embeddingsProfile }
      { name: 'agents-hello-intake-1-yaml', value: agent }
      { name: 'agents-prompts-hello-intake-v1-txt', value: prompt }
    ]
    volumes: [
      { name: 'exchange', secrets: [{ secretRef: 'exchange-message-types-yaml', path: 'message-types.yaml' }] }
      {
        name: 'models'
        secrets: [
          { secretRef: 'models-cloud-inner-loop-yaml', path: 'cloud-inner-loop.yaml' }
          { secretRef: 'models-cloud-tier-a-yaml', path: 'cloud-tier-a.yaml' }
        ]
      }
      {
        name: 'profiles'
        secrets: [
          { secretRef: 'models-profiles-chat-tools-structured-v1-yaml', path: 'chat-tools-structured-v1.yaml' }
          { secretRef: 'models-profiles-chat-tools-structured-completion-v1-yaml', path: 'chat-tools-structured-completion-v1.yaml' }
          { secretRef: 'models-profiles-embeddings-v1-yaml', path: 'embeddings-v1.yaml' }
        ]
      }
      { name: 'agents', secrets: [{ secretRef: 'agents-hello-intake-1-yaml', path: 'hello-intake-1.yaml' }] }
      { name: 'prompts', secrets: [{ secretRef: 'agents-prompts-hello-intake-v1-txt', path: 'hello-intake-v1.txt' }] }
    ]
    mounts: [
      { volumeName: 'exchange', mountPath: '/app/config/exchange' }
      { volumeName: 'models', mountPath: '/app/config/models' }
      { volumeName: 'profiles', mountPath: '/app/config/models/profiles' }
      { volumeName: 'agents', mountPath: '/app/config/agents' }
      { volumeName: 'prompts', mountPath: '/app/config/agents/prompts' }
    ]
    extraEnvironment: [
      { name: 'ZONE', value: 'cloud' }
      { name: 'MODEL_ENVIRONMENT', value: cloudModelEnvironment }
      { name: 'MODEL_ENDPOINT_EXTRACTION', value: '${openAiEndpoint}openai/v1' }
      { name: 'MODEL_CLIENT_ID', value: unitIdentities['workflow-host'].clientId }
      { name: 'SCREENING', value: 'prompt-shields' }
      { name: 'CONTENT_SAFETY_ENDPOINT', value: contentSafetyEndpoint }
      { name: 'SCREENING_CLIENT_ID', value: unitIdentities['workflow-host'].clientId }
    ]
  }
  {
    name: 'exchange-relay'
    secrets: [{ name: 'exchange-message-types-yaml', value: catalogue }]
    volumes: [
      { name: 'exchange', secrets: [{ secretRef: 'exchange-message-types-yaml', path: 'message-types.yaml' }] }
    ]
    mounts: [{ volumeName: 'exchange', mountPath: '/app/config/exchange' }]
    extraEnvironment: [
      { name: 'SERVICEBUS_NAMESPACE', value: serviceBusHost }
      { name: 'EXCHANGE_CLIENT_ID', value: unitIdentities['exchange-relay'].clientId }
    ]
  }
  {
    name: 'notification-service'
    secrets: []
    volumes: []
    mounts: []
    extraEnvironment: [
      { name: 'NOTIFICATION_LINK_BASE', value: notificationLinkBase }
      { name: 'NOTIFICATION_CHANNEL', value: 'log' }
    ]
  }
  {
    name: 'partner-exchange'
    secrets: [
      { name: 'exchange-message-types-yaml', value: catalogue }
      { name: 'exchange-partners-yaml', value: partners }
    ]
    volumes: [
      {
        name: 'exchange'
        secrets: [
          { secretRef: 'exchange-message-types-yaml', path: 'message-types.yaml' }
          { secretRef: 'exchange-partners-yaml', path: 'partners.yaml' }
        ]
      }
    ]
    mounts: [{ volumeName: 'exchange', mountPath: '/app/config/exchange' }]
    extraEnvironment: [
      { name: 'PARTNER_DIRECTORY_FILE', value: '/app/config/exchange/partners.yaml' }
      { name: 'PARTNER_TOKEN_ISSUER', value: partnerTokenIssuer }
      { name: 'PARTNER_TOKEN_AUDIENCE', value: partnerTokenAudience }
      { name: 'PARTNER_JWKS_URL', value: 'https://${apiManagementGatewayHost}/test-issuer/jwks.json' }
    ]
  }
]

var probes = [
  {
    type: 'Liveness'
    httpGet: { path: '/healthz', port: 8000, scheme: 'HTTP' }
  }
  {
    type: 'Readiness'
    httpGet: { path: '/readyz', port: 8000, scheme: 'HTTP' }
  }
  {
    type: 'Startup'
    httpGet: { path: '/healthz', port: 8000, scheme: 'HTTP' }
    periodSeconds: 10
    failureThreshold: 30
  }
]

resource apps 'Microsoft.App/containerApps@2025-01-01' = [
  for worker in workers: if (deployApps && (worker.name != 'partner-exchange' || deployPartnerPath)) {
    name: '${namePrefix}-${worker.name}'
    location: location
    tags: tags
    identity: {
      type: 'UserAssigned'
      userAssignedIdentities: {
        '${unitIdentities[worker.name].id}': {}
      }
    }
    properties: {
      managedEnvironmentId: resourceId('Microsoft.App/managedEnvironments', environmentName)
      workloadProfileName: 'Consumption'
      configuration: {
        activeRevisionsMode: 'Single'
        ingress: worker.name == 'partner-exchange' ? {
          external: true
          targetPort: 8000
          transport: 'auto'
          allowInsecure: false
          ipSecurityRestrictions: [
            {
              name: 'api-management-only'
              ipAddressRange: apiManagementSubnetPrefix
              action: 'Allow'
            }
          ]
        } : null
        registries: [{ server: registryLoginServer, identity: unitIdentities[worker.name].id }]
        secrets: worker.secrets
      }
      template: {
        scale: { minReplicas: 1, maxReplicas: 1 }
        volumes: [
          for volume in worker.volumes: {
            name: volume.name
            storageType: 'Secret'
            secrets: volume.secrets
          }
        ]
        containers: [
          {
            name: worker.name
            image: validatedWorkerImages[worker.name]
            resources: { cpu: json('0.5'), memory: '1Gi' }
            probes: probes
            volumeMounts: worker.mounts
            env: concat(
              [
                {
                  name: 'DATABASE_CONNECTION_STRING'
                  value: 'Server=tcp:${sqlServerFqdn},1433;Database=${sqlDatabaseName};Encrypt=yes;Authentication=ActiveDirectoryMSI;UID=${unitIdentities[worker.name].clientId}'
                }
                { name: 'CONFIG_DIRECTORY', value: '/app/config' }
                { name: 'OTEL_EXPORTER_OTLP_ENDPOINT', value: telemetryCollectorEndpoint }
                { name: 'DEPLOYMENT_ZONE', value: 'cloud' }
                { name: 'DEPLOYMENT_ENVIRONMENT', value: deploymentEnvironment }
              ],
              worker.extraEnvironment
            )
          }
        ]
      }
    }
  }
]

resource telemetryCollector 'Microsoft.App/containerApps@2025-01-01' = if (deployApps) {
  name: '${namePrefix}-telemetry-collector'
  location: location
  tags: tags
  identity: {
    type: 'UserAssigned'
    userAssignedIdentities: {
      '${telemetryCollectorIdentity.id}': {}
    }
  }
  properties: {
    managedEnvironmentId: resourceId('Microsoft.App/managedEnvironments', environmentName)
    workloadProfileName: 'Consumption'
    configuration: {
      activeRevisionsMode: 'Single'
      ingress: {
        external: false
        targetPort: 4318
        transport: 'http'
      }
      registries: [{ server: registryLoginServer, identity: telemetryCollectorIdentity.id }]
      secrets: [
        #disable-next-line use-secure-value-for-secure-inputs
        { name: 'collector-generated-yaml', value: string(generatedCollectorConfig) }
        #disable-next-line use-secure-value-for-secure-inputs
        { name: 'collector-cloud-yaml', value: cloudCollectorConfig }
      ]
    }
    template: {
      scale: { minReplicas: 1, maxReplicas: 1 }
      volumes: [
        {
          name: 'collector-config'
          storageType: 'Secret'
          secrets: [
            { secretRef: 'collector-generated-yaml', path: 'collector.yaml' }
            { secretRef: 'collector-cloud-yaml', path: 'collector-cloud.yaml' }
          ]
        }
      ]
      containers: [
        {
          name: 'telemetry-collector'
          image: validatedTelemetryCollectorImage
          args: [
            '--config=/app/config/telemetry/collector.yaml'
            '--config=/app/config/telemetry/collector-cloud.yaml'
          ]
          resources: { cpu: json('0.5'), memory: '1Gi' }
          volumeMounts: [{ volumeName: 'collector-config', mountPath: '/app/config/telemetry' }]
          probes: [
            {
              type: 'Liveness'
              httpGet: { path: '/', port: 13133, scheme: 'HTTP' }
            }
            {
              type: 'Readiness'
              httpGet: { path: '/', port: 13133, scheme: 'HTTP' }
            }
          ]
          env: [
            { name: 'TELEMETRY_CLIENT_ID', value: telemetryCollectorIdentity.clientId }
            { name: 'TELEMETRY_TRACES_ENDPOINT', value: telemetryTracesEndpoint }
            { name: 'TELEMETRY_LOGS_ENDPOINT', value: telemetryLogsEndpoint }
            { name: 'TELEMETRY_METRICS_ENDPOINT', value: telemetryMetricsEndpoint }
            { name: 'DEPLOYMENT_ZONE', value: 'cloud' }
            { name: 'DEPLOYMENT_ENVIRONMENT', value: deploymentEnvironment }
          ]
        }
      ]
    }
  }
}

resource provisioning 'Microsoft.App/jobs@2025-01-01' = if (!empty(images)) {
  name: '${namePrefix}-provision-cloud'
  location: location
  tags: tags
  identity: {
    type: 'UserAssigned'
    userAssignedIdentities: {
      '${sqlAdminIdentityId}': {}
    }
  }
  properties: {
    environmentId: resourceId('Microsoft.App/managedEnvironments', environmentName)
    workloadProfileName: 'Consumption'
    configuration: {
      triggerType: 'Manual'
      replicaTimeout: 1800
      replicaRetryLimit: 0
      manualTriggerConfig: { replicaCompletionCount: 1, parallelism: 1 }
      registries: [{ server: registryLoginServer, identity: sqlAdminIdentityId }]
      secrets: [
        {
          name: 'provisioning-cloud-json'
          #disable-next-line use-secure-value-for-secure-inputs
          value: string(provisioningSpec(sqlDatabaseName, unitIdentities, tenant().tenantId))
        }
      ]
    }
    template: {
      volumes: [
        {
          name: 'provisioning'
          storageType: 'Secret'
          secrets: [{ secretRef: 'provisioning-cloud-json', path: 'cloud.json' }]
        }
      ]
      containers: [
        {
          name: 'provision'
          image: validatedImages['exchange-relay']
          command: ['python', '-m', 'critical_path.core.provisioning', '--spec', '/app/config/provisioning/cloud.json']
          resources: { cpu: json('0.5'), memory: '1Gi' }
          volumeMounts: [{ volumeName: 'provisioning', mountPath: '/app/config/provisioning' }]
          env: [
            {
              name: 'PROVISIONING_ADMIN_CONNECTION_STRING'
              value: 'Server=tcp:${sqlServerFqdn},1433;Database=${sqlDatabaseName};Encrypt=yes;Authentication=ActiveDirectoryMSI;UID=${sqlAdminClientId}'
            }
            { name: 'OTEL_SDK_DISABLED', value: 'true' }
          ]
        }
      ]
    }
  }

}

resource modelSmoke 'Microsoft.App/jobs@2025-01-01' = if (!empty(images)) {
  name: '${namePrefix}-model-smoke'
  location: location
  tags: tags
  identity: {
    type: 'UserAssigned'
    userAssignedIdentities: {
      '${workflowHostIdentityId}': {}
    }
  }
  properties: {
    environmentId: resourceId('Microsoft.App/managedEnvironments', environmentName)
    workloadProfileName: 'Consumption'
    configuration: {
      triggerType: 'Manual'
      replicaTimeout: 300
      replicaRetryLimit: 0
      manualTriggerConfig: { replicaCompletionCount: 1, parallelism: 1 }
      registries: [{ server: registryLoginServer, identity: workflowHostIdentityId }]
      secrets: workers[0].secrets
    }
    template: {
      volumes: [for volume in workers[0].volumes: {
        name: volume.name
        storageType: 'Secret'
        secrets: volume.secrets
      }]
      containers: [
        {
          name: 'model-smoke'
          image: validatedImages['workflow-host']
          command: ['python', '-m', 'critical_path.models.smoke', '--zone', 'cloud']
          resources: { cpu: json('0.5'), memory: '1Gi' }
          volumeMounts: workers[0].mounts
          env: [
            { name: 'CONFIG_DIRECTORY', value: '/app/config' }
            { name: 'MODEL_ENVIRONMENT', value: 'tier-a' }
            { name: 'MODEL_ENDPOINT_EXTRACTION', value: '${openAiEndpoint}openai/v1' }
            { name: 'MODEL_CLIENT_ID', value: unitIdentities['workflow-host'].clientId }
            { name: 'OTEL_SDK_DISABLED', value: 'true' }
          ]
        }
      ]
    }
  }
}

resource siteProbe 'Microsoft.App/jobs@2025-01-01' = if (!empty(images)) {
  name: '${namePrefix}-site-probe'
  location: location
  tags: tags
  identity: {
    type: 'UserAssigned'
    userAssignedIdentities: {
      '${workflowHostIdentityId}': {}
    }
  }

  properties: {
    environmentId: resourceId('Microsoft.App/managedEnvironments', environmentName)
    workloadProfileName: 'Consumption'
    configuration: {
      triggerType: 'Manual'
      replicaTimeout: 300
      replicaRetryLimit: 0
      manualTriggerConfig: { replicaCompletionCount: 1, parallelism: 1 }
      registries: [{ server: registryLoginServer, identity: workflowHostIdentityId }]
      secrets: []
    }
    template: {
      volumes: []
      containers: [
        {
          name: 'site-probe'
          image: validatedImages['workflow-host']
          command: ['python', '-m', 'critical_path.security.reachability']
          resources: { cpu: json('0.25'), memory: '0.5Gi' }
          env: [
            { name: 'PROBE_TARGETS', value: 'placeholder.invalid:22' }
            { name: 'PROBE_CONTROL', value: 'placeholder.invalid:1433' }
          ]
        }
      ]
    }
  }
}

resource telemetryCanary 'Microsoft.App/jobs@2025-01-01' = if (deployApps && deployTelemetryCanary) {
  name: '${namePrefix}-telemetry-canary'
  location: location
  tags: tags
  identity: {
    type: 'UserAssigned'
    userAssignedIdentities: {
      '${workflowHostIdentityId}': {}
    }
  }
  properties: {
    environmentId: resourceId('Microsoft.App/managedEnvironments', environmentName)
    workloadProfileName: 'Consumption'
    configuration: {
      triggerType: 'Manual'
      replicaTimeout: 300
      replicaRetryLimit: 0
      manualTriggerConfig: { replicaCompletionCount: 1, parallelism: 1 }
      registries: [{ server: registryLoginServer, identity: workflowHostIdentityId }]
      secrets: []
    }
    template: {
      containers: [
        {
          name: 'telemetry-canary'
          image: validatedWorkerImages['workflow-host']
          command: ['python', '-m', 'critical_path.telemetry.canary']
          resources: { cpu: json('0.25'), memory: '0.5Gi' }
          env: [
            { name: 'DEPLOYMENT_ENVIRONMENT', value: 'tier-a' }
            { name: 'DEPLOYMENT_ZONE', value: 'cloud' }
            { name: 'OTEL_EXPORTER_OTLP_ENDPOINT', value: telemetryCollectorEndpoint }
          ]
        }
      ]
    }
  }
}
