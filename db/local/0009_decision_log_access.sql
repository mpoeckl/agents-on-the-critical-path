GRANT SELECT ON OBJECT::log.audit_record TO [decision-service];
GRANT VIEW LEDGER CONTENT TO [decision-service];
GO

IF OBJECT_ID(N'log.verification_result', N'U') IS NULL
BEGIN
    CREATE TABLE log.verification_result (
        verification_id bigint IDENTITY(1, 1) NOT NULL
            CONSTRAINT PK_verification_result PRIMARY KEY,
        verified_at datetimeoffset(7) NOT NULL,
        passed bit NOT NULL,
        record_count bigint NOT NULL,
        chain_count bigint NOT NULL,
        failure_codes nvarchar(max) NOT NULL,
        failed_chains nvarchar(max) NOT NULL,
        CONSTRAINT CK_verification_failure_codes CHECK (ISJSON(failure_codes) = 1),
        CONSTRAINT CK_verification_failed_chains CHECK (ISJSON(failed_chains) = 1)
    );
END
GO

GRANT INSERT ON OBJECT::log.verification_result TO [log-verifier];
GRANT SELECT ON OBJECT::log.verification_result TO [decision-service];
GO

IF OBJECT_ID(N'ops.audit_export', N'U') IS NULL
BEGIN
    CREATE TABLE ops.audit_export (
        export_id nvarchar(36) NOT NULL CONSTRAINT PK_ops_audit_export PRIMARY KEY,
        scope nvarchar(max) NOT NULL,
        as_of datetimeoffset(7) NOT NULL,
        status nvarchar(10) NOT NULL,
        failure_code nvarchar(255) NULL,
        bundle nvarchar(max) NULL,
        requester_actor_ref nvarchar(30) NOT NULL,
        created_at datetimeoffset(7) NOT NULL,
        updated_at datetimeoffset(7) NOT NULL,
        completed_at datetimeoffset(7) NULL,
        CONSTRAINT CK_ops_audit_export_scope CHECK (ISJSON(scope) = 1),
        CONSTRAINT CK_ops_audit_export_status CHECK (
            status IN (N'pending', N'completed', N'failed')
        ),
        CONSTRAINT CK_ops_audit_export_result CHECK (
            (status = N'pending' AND failure_code IS NULL AND bundle IS NULL
                AND completed_at IS NULL)
            OR (status = N'completed' AND failure_code IS NULL AND ISJSON(bundle) = 1
                AND completed_at IS NOT NULL)
            OR (status = N'failed' AND failure_code IS NOT NULL AND bundle IS NULL
                AND completed_at IS NOT NULL)
        )
    );
END
GO

GRANT SELECT, INSERT, UPDATE ON OBJECT::ops.audit_export TO [decision-service];
GO
