@export()
func provisioningSpec(database string, identities object, tenantId string) object => {
  zone: 'cloud'
  database: database
  createDatabase: false
  units: map(['workflow-host', 'exchange-relay', 'partner-exchange', 'notification-service'], unit => {
    unit: unit
    writesAudit: unit != 'notification-service'
    principal: {
      type: 'managed-identity'
      name: identities[unit].name
      objectId: identities[unit].principalId
      clientId: identities[unit].clientId
      tenantId: tenantId
    }
  })
}
