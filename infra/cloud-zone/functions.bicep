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

@export()
func imageValid(repository string, registry string, references object) bool =>
  !empty(registry) && startsWith(references[?repository] ?? '', '${registry}/${repository}@sha256:') && length(references[?repository] ?? '') == length('${registry}/${repository}@sha256:') + 64 && empty(filter(
      range(0, length(last(split(references[?repository] ?? '', '@sha256:')))),
      index =>
        !contains('0123456789abcdefABCDEF', substring(last(split(references[?repository] ?? '', '@sha256:')), index, 1))
    ))
