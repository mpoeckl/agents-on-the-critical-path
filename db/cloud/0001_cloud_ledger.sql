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
    (N'exchange.sent', N'exchange-relay'),
    (N'exchange.received', N'exchange-relay'),
    (N'exchange.refused', N'exchange-relay'),
    (N'exchange.duplicate', N'exchange-relay'),
    (N'exchange.expired', N'exchange-relay'),
    (N'exchange.dead-lettered', N'exchange-relay'),
    (N'action.expired', N'exchange-relay'),
    (N'signal.received', N'partner-exchange'),
    (N'action.accepted', N'partner-exchange'),
    (N'action.refused', N'partner-exchange'),
    (N'screening.completed', N'workflow-host'),
    (N'injection.detected', N'workflow-host'),
    (N'model.called', N'workflow-host'),
    (N'output.invalid', N'workflow-host'),
    (N'candidate.created', N'workflow-host')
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
    IF @zone IS NULL OR @zone <> N'cloud'
       OR @event_type IS NULL OR @record_id IS NULL OR @recorded_at IS NULL
       OR @correlation_id IS NULL OR @outcome IS NULL OR @record_hash IS NULL
        THROW 51007, 'refused:invalid-record', 1;
    IF DATALENGTH(@event_type) <> 2 * LEN(@event_type)
       OR DATALENGTH(@zone) <> 2 * LEN(@zone)
       OR DATALENGTH(@chain_id) <> 2 * LEN(@chain_id)
       OR (@case_id IS NOT NULL AND DATALENGTH(@case_id) <> 2 * LEN(@case_id))
       OR (@decision_id IS NOT NULL AND DATALENGTH(@decision_id) <> 2 * LEN(@decision_id))
       OR (@action_id IS NOT NULL AND DATALENGTH(@action_id) <> 2 * LEN(@action_id))
        THROW 51007, 'refused:invalid-record', 1;
    IF NOT EXISTS (
        SELECT 1 FROM log.event_type_writer
        WHERE event_type = @event_type AND unit = @unit
    )
        THROW 51002, 'refused:event-type', 1;
    IF @chain_id IS NULL
       OR @chain_id <> COALESCE(@action_id, @decision_id, @case_id, CONCAT(N'unit:', @unit))
        THROW 51004, 'refused:chain-id', 1;
    IF @subject_ref IS NOT NULL
       OR ISNULL(ISJSON(@actor, OBJECT), 0) <> 1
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
        THROW 51005, 'refused:person-actor', 1;
    IF DATALENGTH(@actor_ref) NOT BETWEEN 4 AND 126
       OR LEN(@actor_ref) <> DATALENGTH(@actor_ref) / 2
       OR @actor_ref COLLATE Latin1_General_100_BIN2 NOT LIKE N'[a-z]%'
       OR @actor_ref COLLATE Latin1_General_100_BIN2 LIKE N'%[^a-z0-9-]%'
        THROW 51007, 'refused:invalid-record', 1;
    IF @actor_type = N'workload' AND @actor_ref <> @unit
        THROW 51006, 'refused:workload-actor', 1;
    IF @actor_type = N'system'
       AND (
           @unit <> N'partner-exchange'
           OR DATALENGTH(@actor_ref) NOT BETWEEN 4 AND 126
           OR LEN(@actor_ref) NOT BETWEEN 2 AND 63
           OR @actor_ref COLLATE Latin1_General_100_BIN2 NOT LIKE N'[a-z][a-z0-9-]%'
       )
        THROW 51006, 'refused:workload-actor', 1;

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

IF OBJECT_ID(N'log.evidence_item', N'U') IS NULL
BEGIN
    CREATE TABLE log.evidence_item (
        hash nvarchar(71) NOT NULL CONSTRAINT PK_evidence_item PRIMARY KEY,
        salt varbinary(16) NOT NULL,
        kind nvarchar(100) NOT NULL,
        data_class nvarchar(100) NOT NULL,
        access_attributes nvarchar(max) NOT NULL,
        content nvarchar(max) NOT NULL,
        case_id nvarchar(36) NULL,
        decision_type nvarchar(255) NULL,
        retention_rule nvarchar(255) NOT NULL,
        retain_until datetimeoffset(7) NOT NULL,
        stored_at datetimeoffset(7) NOT NULL
            CONSTRAINT DF_evidence_item_stored_at DEFAULT SYSUTCDATETIME(),
        CONSTRAINT CK_evidence_item_kind CHECK (
            kind COLLATE Latin1_General_100_BIN2 IN (
                N'exchange-message', N'model-interaction', N'screening-result'
            ) AND DATALENGTH(kind) = 2 * LEN(kind)
        ),
        CONSTRAINT CK_evidence_item_data_class CHECK (
            data_class COLLATE Latin1_General_100_BIN2 IN (N'DC1', N'DC2', N'DC3', N'DC4')
            AND DATALENGTH(data_class) = 2 * LEN(data_class)
        )
    );
END
GO

CREATE OR ALTER PROCEDURE log.store_evidence
    @hash nvarchar(71),
    @salt varbinary(16),
    @kind nvarchar(100),
    @data_class nvarchar(100),
    @access_attributes nvarchar(max),
    @content nvarchar(max),
    @case_id nvarchar(36),
    @decision_type nvarchar(255),
    @retention_rule nvarchar(255),
    @retain_until datetimeoffset(7)
AS
BEGIN
    SET NOCOUNT ON;
    IF @decision_type IS NOT NULL AND CHARINDEX(N'@', @decision_type) > 0
        THROW 51014, 'refused:invalid-arguments', 1;
    INSERT INTO log.evidence_item (
        hash, salt, kind, data_class, access_attributes, content,
        case_id, decision_type, retention_rule, retain_until
    )
    VALUES (
        @hash, @salt, @kind, @data_class, @access_attributes, @content,
        @case_id, @decision_type, @retention_rule, @retain_until
    );
END;
GO

IF DATABASE_PRINCIPAL_ID(N'exchange-relay') IS NULL CREATE ROLE [exchange-relay];
IF DATABASE_PRINCIPAL_ID(N'partner-exchange') IS NULL CREATE ROLE [partner-exchange];
IF DATABASE_PRINCIPAL_ID(N'workflow-host') IS NULL CREATE ROLE [workflow-host];
IF DATABASE_PRINCIPAL_ID(N'notification-service') IS NULL CREATE ROLE [notification-service];
GO

GRANT EXECUTE ON OBJECT::log.chain_head TO [exchange-relay];
GRANT EXECUTE ON OBJECT::log.append_audit_record TO [exchange-relay];
GRANT EXECUTE ON OBJECT::log.chain_head TO [partner-exchange];
GRANT EXECUTE ON OBJECT::log.append_audit_record TO [partner-exchange];
GRANT EXECUTE ON OBJECT::log.chain_head TO [workflow-host];
GRANT EXECUTE ON OBJECT::log.append_audit_record TO [workflow-host];
GRANT EXECUTE ON OBJECT::log.store_evidence TO [exchange-relay];
GRANT EXECUTE ON OBJECT::log.store_evidence TO [workflow-host];
GO
