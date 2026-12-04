using none

import { imageValid } from './functions.bicep'

param valid = imageValid('workflow-host', 'registry.example.test', {
  'workflow-host': readEnvironmentVariable('TEST_CLOUD_IMAGE', '')
})

param collectorValid = imageValid('thirdparty/opentelemetry-collector-contrib', 'registry.example.test', {
  'thirdparty/opentelemetry-collector-contrib': readEnvironmentVariable('TEST_TELEMETRY_COLLECTOR_IMAGE', '')
})
