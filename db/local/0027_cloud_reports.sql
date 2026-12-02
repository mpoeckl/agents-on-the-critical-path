IF OBJECT_ID(N'log.cloud_event_type', N'U') IS NULL
BEGIN
    CREATE TABLE log.cloud_event_type (
        event_type nvarchar(100) NOT NULL
            CONSTRAINT PK_cloud_event_type PRIMARY KEY
    ) WITH (
        SYSTEM_VERSIONING = ON (HISTORY_TABLE = log.cloud_event_type_history),
        LEDGER = ON
    );
END
GO

INSERT INTO log.cloud_event_type (event_type)
SELECT source.event_type
FROM (VALUES
    (N'action.accepted'),
    (N'action.refused'),
    (N'action.expired'),
    (N'screening.completed'),
    (N'candidate.created'),
    (N'injection.detected')
) AS source(event_type)
WHERE NOT EXISTS (
    SELECT 1
    FROM log.cloud_event_type AS existing
    WHERE existing.event_type = source.event_type
);
GO

INSERT INTO log.event_type_writer (event_type, unit)
SELECT N'action.unknown', N'boundary-gateway'
WHERE NOT EXISTS (
    SELECT 1 FROM log.event_type_writer
    WHERE event_type = N'action.unknown' AND unit = N'boundary-gateway'
);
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
    IF @zone = N'cloud' AND NOT EXISTS (
        SELECT 1 FROM log.cloud_event_type
        WHERE event_type = @event_type
    )
        THROW 51002, 'refused:event-type', 1;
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
    IF @event_type IN (N'legal-hold.set', N'legal-hold.released')
       AND (
           @subject_ref IS NULL
           OR DATALENGTH(@subject_ref) <> 58
           OR @subject_ref COLLATE Latin1_General_100_BIN2 NOT LIKE
              (N'lh-' + REPLICATE(N'[0-9A-HJKMNP-TV-Z]', 26))
              COLLATE Latin1_General_100_BIN2
       )
        THROW 51007, 'refused:invalid-record', 1;
    IF @event_type NOT IN (
        N'actor-reference.resolved', N'actor-reference.erased',
        N'legal-hold.set', N'legal-hold.released'
    ) AND @subject_ref IS NOT NULL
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

IF OBJECT_ID(N'ops.partner_request', N'U') IS NULL
BEGIN
    CREATE TABLE ops.partner_request (
        action_id nvarchar(36) COLLATE Latin1_General_100_BIN2 NOT NULL
            CONSTRAINT PK_ops_partner_request PRIMARY KEY,
        request_ref nvarchar(36) COLLATE Latin1_General_100_BIN2 NOT NULL
            CONSTRAINT UQ_ops_partner_request_request_ref UNIQUE,
        idempotency_key nvarchar(255) COLLATE Latin1_General_100_BIN2 NOT NULL
            CONSTRAINT UQ_ops_partner_request_idempotency_key UNIQUE,
        case_id nvarchar(36) COLLATE Latin1_General_100_BIN2 NOT NULL,
        correlation_id nvarchar(36) COLLATE Latin1_General_100_BIN2 NOT NULL,
        partner nvarchar(255) COLLATE Latin1_General_100_BIN2 NOT NULL,
        code nvarchar(255) COLLATE Latin1_General_100_BIN2 NOT NULL,
        quantity int NOT NULL,
        due_date date NOT NULL,
        expires_at datetimeoffset(7) NOT NULL,
        state nvarchar(20) COLLATE Latin1_General_100_BIN2 NOT NULL,
        last_sequence bigint NOT NULL CONSTRAINT DF_ops_partner_request_last_sequence DEFAULT 0,
        message_id nvarchar(255) COLLATE Latin1_General_100_BIN2 NOT NULL,
        created_at datetimeoffset(7) NOT NULL,
        updated_at datetimeoffset(7) NOT NULL,
        CONSTRAINT CK_ops_partner_request_state CHECK (
            state IN (
                N'Requested', N'Accepted', N'Refused', N'Expired', N'OutcomeUnknown'
            )
        ),
        CONSTRAINT CK_ops_partner_request_quantity CHECK (quantity BETWEEN 1 AND 100),
        CONSTRAINT CK_ops_partner_request_sequence CHECK (last_sequence >= 0)
    );
    CREATE INDEX IX_ops_partner_request_expiry
        ON ops.partner_request(state, expires_at);
END
GO

IF OBJECT_ID(N'ops.cloud_report', N'U') IS NULL
BEGIN
    CREATE TABLE ops.cloud_report (
        idempotency_key nvarchar(255) COLLATE Latin1_General_100_BIN2 NOT NULL,
        report_sequence bigint NOT NULL,
        record_id nvarchar(36) COLLATE Latin1_General_100_BIN2 NOT NULL,
        applied_at datetimeoffset(7) NOT NULL,
        CONSTRAINT PK_ops_cloud_report PRIMARY KEY (idempotency_key, report_sequence),
        CONSTRAINT CK_ops_cloud_report_sequence CHECK (report_sequence > 0)
    );
END
GO

GRANT SELECT, INSERT ON OBJECT::ops.partner_request TO [workflow-host];
GRANT SELECT ON OBJECT::ops.partner_request TO [boundary-gateway];
GRANT UPDATE (state, last_sequence, updated_at)
    ON OBJECT::ops.partner_request TO [boundary-gateway];
GRANT SELECT, INSERT ON OBJECT::ops.cloud_report TO [boundary-gateway];
GRANT UPDATE (status, attempts, next_attempt_at, updated_at)
    ON OBJECT::ops.inbox_entry TO [boundary-gateway];
GRANT SELECT, INSERT, UPDATE, DELETE ON OBJECT::ops.inbox_lease TO [boundary-gateway];
GO
