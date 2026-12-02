using none

import { imageValid } from './functions.bicep'

param valid = imageValid('workflow-host', 'registry.example.test', {
  'workflow-host': readEnvironmentVariable('TEST_CLOUD_IMAGE', '')
})
