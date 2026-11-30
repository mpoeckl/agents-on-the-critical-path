IF DATABASE_PRINCIPAL_ID(N'log-verifier') IS NULL
    CREATE ROLE [log-verifier];
GO

GRANT VIEW LEDGER CONTENT TO [log-verifier];
GRANT SELECT ON OBJECT::log.audit_record TO [log-verifier];
GRANT SELECT ON OBJECT::log.event_type_writer TO [log-verifier];
GRANT SELECT ON OBJECT::log.unit_principal TO [log-verifier];
GO
