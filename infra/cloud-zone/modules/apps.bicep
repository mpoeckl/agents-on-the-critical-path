targetScope = 'resourceGroup'

param location string
param namePrefix string
param environmentName string
param unitIdentities object
param images object
param deployApps bool
param registryLoginServer string
param sqlServerFqdn string
param sqlDatabaseName string
param serviceBusHost string
param cloudModelEnvironment string
param contentSafetyEndpoint string
param notificationLinkBase string
param tags object

func imageReference(repository string, registry string, references object) string => startsWith(references[?repository] ?? '', '${registry}/${repository}@sha256:') && length(references[?repository] ?? '') == length('${registry}/${repository}@sha256:') + 64 && empty(filter(range(0, length(last(split(references[?repository] ?? '', '@sha256:')))), index => !contains('0123456789abcdef', substring(last(split(references[?repository] ?? '', '@sha256:')), index, 1)))) ? references[repository] : fail('A release image must use the configured registry and a lowercase SHA-256 digest.')

var catalogue = loadTextContent('../../../config/exchange/message-types.yaml')
var model = loadTextContent('../../../config/models/cloud-inner-loop.yaml')
var chatProfile = loadTextContent('../../../config/models/profiles/chat-tools-structured-v1.yaml')
var embeddingsProfile = loadTextContent('../../../config/models/profiles/embeddings-v1.yaml')
var agent = loadTextContent('../../../config/agents/hello-intake-1.yaml')
var prompt = loadTextContent('../../../config/agents/prompts/hello-intake-v1.txt')

var workers = [
  {
    name: 'workflow-host'
    secrets: [
      { name: 'exchange-message-types-yaml', value: catalogue }
      { name: 'models-cloud-inner-loop-yaml', value: model }
      { name: 'models-profiles-chat-tools-structured-v1-yaml', value: chatProfile }
      { name: 'models-profiles-embeddings-v1-yaml', value: embeddingsProfile }
      { name: 'agents-hello-intake-1-yaml', value: agent }
      { name: 'agents-prompts-hello-intake-v1-txt', value: prompt }
    ]
    volumes: [
      { name: 'exchange', secrets: [{ secretRef: 'exchange-message-types-yaml', path: 'message-types.yaml' }] }
      { name: 'models', secrets: [{ secretRef: 'models-cloud-inner-loop-yaml', path: 'cloud-inner-loop.yaml' }] }
      {
        name: 'profiles'
        secrets: [
          { secretRef: 'models-profiles-chat-tools-structured-v1-yaml', path: 'chat-tools-structured-v1.yaml' }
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
  for worker in workers: if (deployApps) {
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
            image: imageReference(worker.name, registryLoginServer, images)
            resources: { cpu: json('0.5'), memory: '1Gi' }
            probes: probes
            volumeMounts: worker.mounts
            env: concat([
              {
                name: 'DATABASE_CONNECTION_STRING'
                value: 'Server=tcp:${sqlServerFqdn},1433;Database=${sqlDatabaseName};Encrypt=yes;Authentication=ActiveDirectoryMSI;UID=${unitIdentities[worker.name].clientId}'
              }
              { name: 'CONFIG_DIRECTORY', value: '/app/config' }
              { name: 'OTEL_SDK_DISABLED', value: 'true' }
            ], worker.extraEnvironment)
          }
        ]
      }
    }
  }
]
