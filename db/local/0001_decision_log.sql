IF SCHEMA_ID(N'log') IS NULL
    EXEC(N'CREATE SCHEMA log');
GO

IF OBJECT_ID(N'log.audit_record', N'U') IS NULL
BEGIN
    CREATE TABLE log.audit_record (
        record_sequence bigint IDENTITY(1, 1) NOT NULL
            CONSTRAINT PK_audit_record PRIMARY KEY,
        record_id nvarchar(36) NOT NULL,
        chain_id nvarchar(70) NOT NULL,
        recorded_at nvarchar(28) NOT NULL,
        occurred_at nvarchar(28) NULL,
        late_entry bit NULL,
        event_type nvarchar(100) NOT NULL,
        zone nvarchar(8) NOT NULL,
        correlation_id nvarchar(36) NOT NULL,
        case_id nvarchar(36) NULL,
        run_id nvarchar(36) NULL,
        decision_id nvarchar(36) NULL,
        version int NULL,
        action_id nvarchar(36) NULL,
        message_id nvarchar(36) NULL,
        subject_ref nvarchar(30) NULL,
        actor nvarchar(max) NOT NULL,
        from_state nvarchar(max) NULL,
        to_state nvarchar(max) NULL,
        versions nvarchar(max) NOT NULL,
        evidence nvarchar(max) NOT NULL,
        outcome nvarchar(max) NOT NULL,
        report_sequence bigint NULL,
        previous_hash nvarchar(71) NULL,
        record_hash nvarchar(71) NOT NULL
    ) WITH (LEDGER = ON (APPEND_ONLY = ON));
END
GO

IF NOT EXISTS (
    SELECT 1 FROM sys.indexes
    WHERE object_id = OBJECT_ID(N'log.audit_record')
      AND name = N'UX_audit_record_chain_previous'
)
    CREATE UNIQUE INDEX UX_audit_record_chain_previous
        ON log.audit_record (chain_id, previous_hash);
GO

IF NOT EXISTS (
    SELECT 1 FROM sys.indexes
    WHERE object_id = OBJECT_ID(N'log.audit_record')
      AND name = N'UX_audit_record_id'
)
    CREATE UNIQUE INDEX UX_audit_record_id ON log.audit_record (record_id);
GO

IF OBJECT_ID(N'log.event_type_writer', N'U') IS NULL
BEGIN
    CREATE TABLE log.event_type_writer (
        event_type nvarchar(100) NOT NULL,
        unit nvarchar(63) NOT NULL,
        CONSTRAINT PK_event_type_writer PRIMARY KEY (event_type, unit)
    ) WITH (
        SYSTEM_VERSIONING = ON (HISTORY_TABLE = log.event_type_writer_history),
        LEDGER = ON
    );
END
GO

INSERT INTO log.event_type_writer (event_type, unit)
SELECT source.event_type, source.unit
FROM (VALUES
    (N'signal.received', N'workflow-host'),
    (N'screening.completed', N'workflow-host'),
    (N'candidate.created', N'workflow-host'),
    (N'candidate.validated', N'workflow-host'),
    (N'candidate.rejected', N'workflow-host'),
    (N'case.opened', N'workflow-host'),
    (N'case.updated', N'workflow-host'),
    (N'case.escalated', N'workflow-host'),
    (N'case.escalated', N'decision-service'),
    (N'case.closed', N'workflow-host'),
    (N'case.closed', N'decision-service'),
    (N'run.started', N'decision-service'),
    (N'run.completed', N'workflow-host'),
    (N'run.stopped', N'workflow-host'),
    (N'run.fallback', N'workflow-host'),
    (N'model.called', N'workflow-host'),
    (N'tool.called', N'tool-gateway'),
    (N'tool.refused', N'tool-gateway'),
    (N'budget.exhausted', N'workflow-host'),
    (N'budget.exhausted', N'tool-gateway'),
    (N'output.invalid', N'workflow-host'),
    (N'citations.failed', N'workflow-host'),
    (N'rules.evaluated', N'tool-gateway'),
    (N'calculation.completed', N'tool-gateway'),
    (N'calculation.not-assessed', N'tool-gateway'),
    (N'proposal.versioned', N'decision-service'),
    (N'proposal.superseded', N'decision-service'),
    (N'decision.queued', N'decision-service'),
    (N'decision.approved', N'decision-service'),
    (N'decision.consented', N'decision-service'),
    (N'decision.rejected', N'decision-service'),
    (N'decision.rechecked', N'decision-service'),
    (N'decision.expired', N'decision-service'),
    (N'decision.escalated', N'decision-service'),
    (N'decision.closed', N'decision-service'),
    (N'handoff.issued', N'decision-service'),
    (N'handoff.invalidated', N'decision-service'),
    (N'readback.observed', N'decision-service'),
    (N'reconciliation.recorded', N'decision-service'),
    (N'reconciliation.reason-recorded', N'decision-service'),
    (N'reconciliation.confirmed', N'decision-service'),
    (N'deviation.disposed', N'decision-service'),
    (N'action.requested', N'action-executor'),
    (N'action.requested', N'workflow-host'),
    (N'action.accepted', N'action-executor'),
    (N'action.refused', N'action-executor'),
    (N'action.unknown', N'action-executor'),
    (N'action.status-queried', N'action-executor'),
    (N'action.cancel-requested', N'action-executor'),
    (N'action.cancel-requested', N'decision-service'),
    (N'action.cancel-requested', N'workflow-host'),
    (N'action.cancelled', N'action-executor'),
    (N'action.expired', N'action-executor'),
    (N'action.converted', N'action-executor'),
    (N'exchange.sent', N'boundary-gateway'),
    (N'exchange.received', N'boundary-gateway'),
    (N'exchange.refused', N'boundary-gateway'),
    (N'exchange.duplicate', N'boundary-gateway'),
    (N'exchange.expired', N'boundary-gateway'),
    (N'exchange.dead-lettered', N'boundary-gateway'),
    (N'exchange.dead-lettered', N'workflow-host'),
    (N'config.released', N'decision-service'),
    (N'config.switched', N'decision-service'),
    (N'model.changed', N'workflow-host'),
    (N'fallback.switched', N'workflow-host'),
    (N'evidence.deleted', N'retention-job'),
    (N'legal-hold.set', N'decision-service'),
    (N'legal-hold.released', N'decision-service'),
    (N'actor-reference.erased', N'decision-service'),
    (N'access.denied', N'decision-service'),
    (N'release.refused', N'boundary-gateway'),
    (N'release.refused', N'decision-service'),
    (N'release.refused', N'workflow-host'),
    (N'self-approval.refused', N'decision-service'),
    (N'actor-reference.resolved', N'decision-service')
) AS source(event_type, unit)
WHERE NOT EXISTS (
    SELECT 1 FROM log.event_type_writer AS target
    WHERE target.event_type = source.event_type AND target.unit = source.unit
);
GO

IF OBJECT_ID(N'log.unit_principal', N'U') IS NULL
BEGIN
    CREATE TABLE log.unit_principal (
        login_name sysname NOT NULL
            CONSTRAINT PK_unit_principal PRIMARY KEY,
        unit nvarchar(63) NOT NULL
    ) WITH (
        SYSTEM_VERSIONING = ON (HISTORY_TABLE = log.unit_principal_history),
        LEDGER = ON
    );
END
GO

CREATE OR ALTER PROCEDURE log.chain_head
    @chain_id nvarchar(70)
AS
BEGIN
    SET NOCOUNT ON;
    DECLARE @record_hash nvarchar(71);
    SELECT TOP (1) @record_hash = record_hash
    FROM log.audit_record WITH (
        UPDLOCK,
        HOLDLOCK,
        INDEX(UX_audit_record_chain_previous)
    )
    WHERE chain_id = @chain_id
    ORDER BY record_sequence DESC;
    SELECT @record_hash AS record_hash;
END;
GO

CREATE OR ALTER PROCEDURE log.append_audit_record
    @record_id nvarchar(36),
    @chain_id nvarchar(70),
    @recorded_at nvarchar(28),
    @occurred_at nvarchar(28),
    @late_entry bit,
    @event_type nvarchar(100),
    @zone nvarchar(8),
    @correlation_id nvarchar(36),
    @case_id nvarchar(36),
    @run_id nvarchar(36),
    @decision_id nvarchar(36),
    @version int,
    @action_id nvarchar(36),
    @message_id nvarchar(36),
    @subject_ref nvarchar(30),
    @actor nvarchar(max),
    @from_state nvarchar(max),
    @to_state nvarchar(max),
    @versions nvarchar(max),
    @evidence nvarchar(max),
    @outcome nvarchar(max),
    @report_sequence bigint,
    @previous_hash nvarchar(71),
    @record_hash nvarchar(71)
AS
BEGIN
    SET NOCOUNT ON;
    DECLARE @unit nvarchar(63);
    DECLARE @current_head nvarchar(71);
    DECLARE @actor_type nvarchar(max);
    DECLARE @actor_ref nvarchar(max);
    SELECT @unit = unit
    FROM log.unit_principal
    WHERE login_name = ORIGINAL_LOGIN();

    IF @unit IS NULL
        THROW 51001, 'refused:unmapped-login', 1;
    IF @zone IS NULL OR @zone NOT IN (N'local', N'cloud')
        THROW 51007, 'refused:invalid-record', 1;
    IF @event_type IS NULL OR @record_id IS NULL OR @recorded_at IS NULL
       OR @correlation_id IS NULL OR @outcome IS NULL OR @record_hash IS NULL
        THROW 51007, 'refused:invalid-record', 1;
    IF DATALENGTH(@event_type) <> 2 * LEN(@event_type)
       OR DATALENGTH(@zone) <> 2 * LEN(@zone)
       OR DATALENGTH(@chain_id) <> 2 * LEN(@chain_id)
       OR (@case_id IS NOT NULL AND DATALENGTH(@case_id) <> 2 * LEN(@case_id))
       OR (@decision_id IS NOT NULL AND DATALENGTH(@decision_id) <> 2 * LEN(@decision_id))
       OR (@action_id IS NOT NULL AND DATALENGTH(@action_id) <> 2 * LEN(@action_id))
        THROW 51007, 'refused:invalid-record', 1;
    IF @zone = N'local' AND NOT EXISTS (
        SELECT 1 FROM log.event_type_writer
        WHERE event_type = @event_type AND unit = @unit
    )
        THROW 51002, 'refused:event-type', 1;
    IF @zone = N'cloud' AND @unit <> N'boundary-gateway'
        THROW 51003, 'refused:cloud-writer', 1;
    IF @chain_id IS NULL
       OR @chain_id <> COALESCE(@action_id, @decision_id, @case_id, CONCAT(N'unit:', @unit))
        THROW 51004, 'refused:chain-id', 1;
    IF ISNULL(ISJSON(@actor, OBJECT), 0) <> 1
       OR ISNULL(ISJSON(@versions, OBJECT), 0) <> 1
       OR ISNULL(ISJSON(@evidence, ARRAY), 0) <> 1
        THROW 51007, 'refused:invalid-record', 1;
    IF (SELECT COUNT(*) FROM OPENJSON(@actor)) <> 2
       OR (SELECT COUNT(*) FROM OPENJSON(@actor)
           WHERE [key] = N'type' AND [type] = 1) <> 1
       OR (SELECT COUNT(*) FROM OPENJSON(@actor)
           WHERE [key] = N'ref' AND [type] = 1) <> 1
        THROW 51007, 'refused:invalid-record', 1;
    SELECT @actor_type = [value]
    FROM OPENJSON(@actor)
    WHERE [key] = N'type';
    SELECT @actor_ref = CONVERT(nvarchar(max), [value])
    FROM OPENJSON(@actor)
    WHERE [key] = N'ref';
    IF @actor_type IS NULL OR @actor_ref IS NULL
       OR @actor_type NOT IN (N'person', N'workload', N'system')
        THROW 51007, 'refused:invalid-record', 1;
    IF DATALENGTH(@actor_type) <> 2 * LEN(@actor_type)
        THROW 51007, 'refused:invalid-record', 1;
    IF @actor_type = N'person'
       AND (
           DATALENGTH(@actor_ref) <> 60
           OR @actor_ref COLLATE Latin1_General_100_BIN2 NOT LIKE
              (N'per-' + REPLICATE(N'[0-9A-HJKMNP-TV-Z]', 26))
              COLLATE Latin1_General_100_BIN2
       )
        THROW 51007, 'refused:invalid-record', 1;
    IF @actor_type <> N'person'
       AND (
           DATALENGTH(@actor_ref) NOT BETWEEN 4 AND 126
           OR LEN(@actor_ref) <> DATALENGTH(@actor_ref) / 2
           OR @actor_ref COLLATE Latin1_General_100_BIN2 NOT LIKE N'[a-z]%'
           OR @actor_ref COLLATE Latin1_General_100_BIN2 LIKE N'%[^a-z0-9-]%'
       )
        THROW 51007, 'refused:invalid-record', 1;

    IF @actor_type = N'person'
       AND (@unit <> N'decision-service' OR @zone <> N'local')
        THROW 51005, 'refused:person-actor', 1;
    IF @actor_type IN (N'workload', N'system')
       AND @zone = N'local'
       AND @actor_ref <> @unit
        THROW 51006, 'refused:workload-actor', 1;
    IF @event_type IN (N'actor-reference.resolved', N'actor-reference.erased')
       AND (
           @subject_ref IS NULL
           OR DATALENGTH(@subject_ref) <> 60
           OR @subject_ref COLLATE Latin1_General_100_BIN2 NOT LIKE
              (N'per-' + REPLICATE(N'[0-9A-HJKMNP-TV-Z]', 26))
              COLLATE Latin1_General_100_BIN2
       )
        THROW 51007, 'refused:invalid-record', 1;
    IF @event_type NOT IN (N'actor-reference.resolved', N'actor-reference.erased')
       AND @subject_ref IS NOT NULL
        THROW 51007, 'refused:invalid-record', 1;

    SELECT TOP (1) @current_head = record_hash
    FROM log.audit_record WITH (
        UPDLOCK,
        HOLDLOCK,
        INDEX(UX_audit_record_chain_previous)
    )
    WHERE chain_id = @chain_id
    ORDER BY record_sequence DESC;
    IF (@current_head IS NULL AND @previous_hash IS NOT NULL)
       OR (@current_head IS NOT NULL
           AND (@previous_hash IS NULL OR @current_head <> @previous_hash))
        THROW 51008, 'chain-conflict', 1;

    INSERT INTO log.audit_record (
        record_id,
        chain_id,
        recorded_at,
        occurred_at,
        late_entry,
        event_type,
        zone,
        correlation_id,
        case_id,
        run_id,
        decision_id,
        version,
        action_id,
        message_id,
        subject_ref,
        actor,
        from_state,
        to_state,
        versions,
        evidence,
        outcome,
        report_sequence,
        previous_hash,
        record_hash
    )
    VALUES (
        @record_id,
        @chain_id,
        @recorded_at,
        @occurred_at,
        @late_entry,
        @event_type,
        @zone,
        @correlation_id,
        @case_id,
        @run_id,
        @decision_id,
        @version,
        @action_id,
        @message_id,
        @subject_ref,
        @actor,
        @from_state,
        @to_state,
        @versions,
        @evidence,
        @outcome,
        @report_sequence,
        @previous_hash,
        @record_hash
    );
    SELECT CONVERT(bigint, SCOPE_IDENTITY()) AS record_sequence;
END;
GO

IF DATABASE_PRINCIPAL_ID(N'workflow-host') IS NULL CREATE ROLE [workflow-host];
IF DATABASE_PRINCIPAL_ID(N'tool-gateway') IS NULL CREATE ROLE [tool-gateway];
IF DATABASE_PRINCIPAL_ID(N'decision-service') IS NULL CREATE ROLE [decision-service];
IF DATABASE_PRINCIPAL_ID(N'action-executor') IS NULL CREATE ROLE [action-executor];
IF DATABASE_PRINCIPAL_ID(N'boundary-gateway') IS NULL CREATE ROLE [boundary-gateway];
IF DATABASE_PRINCIPAL_ID(N'retention-job') IS NULL CREATE ROLE [retention-job];
GO

GRANT EXECUTE ON OBJECT::log.chain_head TO [workflow-host];
GRANT EXECUTE ON OBJECT::log.append_audit_record TO [workflow-host];
GRANT EXECUTE ON OBJECT::log.chain_head TO [tool-gateway];
GRANT EXECUTE ON OBJECT::log.append_audit_record TO [tool-gateway];
GRANT EXECUTE ON OBJECT::log.chain_head TO [decision-service];
GRANT EXECUTE ON OBJECT::log.append_audit_record TO [decision-service];
GRANT EXECUTE ON OBJECT::log.chain_head TO [action-executor];
GRANT EXECUTE ON OBJECT::log.append_audit_record TO [action-executor];
GRANT EXECUTE ON OBJECT::log.chain_head TO [boundary-gateway];
GRANT EXECUTE ON OBJECT::log.append_audit_record TO [boundary-gateway];
GRANT EXECUTE ON OBJECT::log.chain_head TO [retention-job];
GRANT EXECUTE ON OBJECT::log.append_audit_record TO [retention-job];
GO
