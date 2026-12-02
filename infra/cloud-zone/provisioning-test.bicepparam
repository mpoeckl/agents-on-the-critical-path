using none

import { provisioningSpec } from './functions.bicep'

param spec = provisioningSpec('exchange', {
  'workflow-host': {
    name: 'id-workflow-host'
    principalId: '00000000-0000-0000-0000-000000000001'
    clientId: '00000000-0000-0000-0000-000000000011'
  }
  'exchange-relay': {
    name: 'id-exchange-relay'
    principalId: '00000000-0000-0000-0000-000000000002'
    clientId: '00000000-0000-0000-0000-000000000012'
  }
  'partner-exchange': {
    name: 'id-partner-exchange'
    principalId: '00000000-0000-0000-0000-000000000003'
    clientId: '00000000-0000-0000-0000-000000000013'
  }
  'notification-service': {
    name: 'id-notification-service'
    principalId: '00000000-0000-0000-0000-000000000004'
    clientId: '00000000-0000-0000-0000-000000000014'
  }
}, '00000000-0000-0000-0000-000000000099')
