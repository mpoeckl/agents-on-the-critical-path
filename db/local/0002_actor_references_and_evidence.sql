IF OBJECT_ID(N'log.actor_mapping', N'U') IS NULL
BEGIN
    CREATE TABLE log.actor_mapping (
        actor_ref nvarchar(30) NOT NULL CONSTRAINT PK_actor_mapping PRIMARY KEY,
        directory_object_id nvarchar(255) NOT NULL
            CONSTRAINT UQ_actor_mapping_directory UNIQUE,
        issued_at datetimeoffset(7) NOT NULL
            CONSTRAINT DF_actor_mapping_issued_at DEFAULT SYSUTCDATETIME()
    );
END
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
                N'input-snapshot', N'tool-result', N'model-interaction',
                N'cited-excerpt', N'rule-evaluation', N'handoff-record',
                N'readback', N'exchange-message'
            ) AND DATALENGTH(kind) = 2 * LEN(kind)
        ),
        CONSTRAINT CK_evidence_item_data_class CHECK (
            data_class COLLATE Latin1_General_100_BIN2 IN (N'DC1', N'DC2', N'DC3', N'DC4')
            AND DATALENGTH(data_class) = 2 * LEN(data_class)
        )
    );
END
GO

IF OBJECT_ID(N'log.legal_hold', N'U') IS NULL
BEGIN
    CREATE TABLE log.legal_hold (
        hold_id nvarchar(36) NOT NULL CONSTRAINT PK_legal_hold PRIMARY KEY,
        scope_type nvarchar(20) NOT NULL,
        scope_value nvarchar(255) NOT NULL,
        set_at datetimeoffset(7) NOT NULL
            CONSTRAINT DF_legal_hold_set_at DEFAULT SYSUTCDATETIME(),
        released_at datetimeoffset(7) NULL,
        CONSTRAINT CK_legal_hold_scope_type CHECK (scope_type IN (N'case', N'decision-type'))
    ) WITH (
        SYSTEM_VERSIONING = ON (HISTORY_TABLE = log.legal_hold_history),
        LEDGER = ON
    );
END
GO

-- This row serialises hold changes with checks and remains locked until the
-- caller commits the state change and its audit record together.
IF OBJECT_ID(N'log.retention_guard', N'U') IS NULL
BEGIN
    CREATE TABLE log.retention_guard (
        guard_id bit NOT NULL CONSTRAINT PK_retention_guard PRIMARY KEY,
        CONSTRAINT CK_retention_guard_singleton CHECK (guard_id = 1)
    );
    INSERT INTO log.retention_guard (guard_id) VALUES (1);
END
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

CREATE OR ALTER PROCEDURE log.issue_actor_reference
    @directory_object_id nvarchar(255),
    @candidate nvarchar(30)
AS
BEGIN
    SET NOCOUNT ON;
    IF @@TRANCOUNT = 0
        THROW 51012, 'refused:transaction-required', 1;
    IF @candidate IS NULL OR DATALENGTH(@candidate) <> 60
       OR @candidate COLLATE Latin1_General_100_BIN2 NOT LIKE
          (N'per-' + REPLICATE(N'[0-9A-HJKMNP-TV-Z]', 26)) COLLATE Latin1_General_100_BIN2
        THROW 51013, 'refused:invalid-arguments', 1;
    DECLARE @actor_ref nvarchar(30);
    SELECT @actor_ref = actor_ref
    FROM log.actor_mapping WITH (UPDLOCK, HOLDLOCK)
    WHERE directory_object_id = @directory_object_id;
    IF @actor_ref IS NULL
    BEGIN
        INSERT INTO log.actor_mapping (actor_ref, directory_object_id)
        VALUES (@candidate, @directory_object_id);
        SET @actor_ref = @candidate;
    END
    ELSE
    BEGIN
        -- The directory lookup may lock a different index from erasure.
        SELECT @actor_ref = actor_ref
        FROM log.actor_mapping WITH (UPDLOCK, HOLDLOCK, INDEX(PK_actor_mapping))
        WHERE actor_ref = @actor_ref;
    END
    SELECT @actor_ref AS actor_ref;
END;
GO

CREATE OR ALTER PROCEDURE log.resolve_actor_reference
    @actor_ref nvarchar(30)
AS
BEGIN
    SET NOCOUNT ON;
    SELECT directory_object_id FROM log.actor_mapping WHERE actor_ref = @actor_ref;
END;
GO

CREATE OR ALTER PROCEDURE log.erase_actor_reference
    @actor_ref nvarchar(30)
AS
BEGIN
    SET NOCOUNT ON;
    IF @@TRANCOUNT = 0
        THROW 51012, 'refused:transaction-required', 1;
    DECLARE @guard bit;
    SELECT @guard = guard_id FROM log.retention_guard WITH (UPDLOCK, HOLDLOCK);

    DECLARE @existing_ref nvarchar(30);
    SELECT @existing_ref = actor_ref
    FROM log.actor_mapping WITH (UPDLOCK, HOLDLOCK, INDEX(PK_actor_mapping))
    WHERE actor_ref = @actor_ref;

    IF EXISTS (
        SELECT 1
        FROM log.audit_record AS a
        JOIN log.legal_hold AS h ON h.released_at IS NULL
        WHERE (JSON_VALUE(a.actor, '$.ref') = @actor_ref OR a.subject_ref = @actor_ref)
          AND (
              (h.scope_type = N'case' AND a.case_id = h.scope_value
               AND DATALENGTH(a.case_id) = DATALENGTH(h.scope_value))
              OR
              (h.scope_type = N'decision-type'
               AND (
                   (JSON_VALUE(a.versions, '$.decisionType') COLLATE Latin1_General_100_BIN2 =
                       h.scope_value COLLATE Latin1_General_100_BIN2
                    AND DATALENGTH(JSON_VALUE(a.versions, '$.decisionType'))
                        = DATALENGTH(h.scope_value))
                   OR
                   (LEFT(JSON_VALUE(a.versions, '$.decisionType'), LEN(h.scope_value) + 1)
                       COLLATE Latin1_General_100_BIN2 =
                       (h.scope_value + N'@') COLLATE Latin1_General_100_BIN2
                    AND DATALENGTH(JSON_VALUE(a.versions, '$.decisionType'))
                        > DATALENGTH(h.scope_value + N'@'))
               ))
          )
    )
        THROW 51010, 'refused:legal-hold', 1;

    DELETE FROM log.actor_mapping
    OUTPUT deleted.actor_ref
    WHERE actor_ref = @actor_ref;
END;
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

CREATE OR ALTER PROCEDURE log.read_evidence
    @hash nvarchar(71)
AS
BEGIN
    SET NOCOUNT ON;
    SELECT hash, salt, kind, data_class, access_attributes, content,
           case_id, decision_type, retention_rule, retain_until, stored_at
    FROM log.evidence_item WHERE hash = @hash;
END;
GO

CREATE OR ALTER PROCEDURE log.extend_evidence_retention
    @hash nvarchar(71),
    @retain_until datetimeoffset(7)
AS
BEGIN
    SET NOCOUNT ON;
    IF @retain_until IS NULL
        THROW 51015, 'refused:invalid-arguments', 1;
    UPDATE log.evidence_item
    SET retain_until = CASE WHEN retain_until < @retain_until THEN @retain_until ELSE retain_until END
    OUTPUT inserted.hash, inserted.retain_until
    WHERE hash = @hash;
END;
GO

CREATE OR ALTER PROCEDURE log.list_due_evidence
    @now datetimeoffset(7),
    @limit int
AS
BEGIN
    SET NOCOUNT ON;
    IF @now IS NULL OR @limit IS NULL OR @limit <= 0
        THROW 51015, 'refused:invalid-arguments', 1;
    SELECT TOP (@limit) e.hash, e.retention_rule
    FROM log.evidence_item AS e
    WHERE e.retain_until <= @now
      AND NOT EXISTS (
          SELECT 1 FROM log.legal_hold AS h
          WHERE h.released_at IS NULL
            AND (
                (h.scope_type = N'case' AND e.case_id = h.scope_value
                 AND DATALENGTH(e.case_id) = DATALENGTH(h.scope_value))
                OR
                (h.scope_type = N'decision-type'
                 AND e.decision_type COLLATE Latin1_General_100_BIN2 =
                     h.scope_value COLLATE Latin1_General_100_BIN2
                 AND DATALENGTH(e.decision_type) = DATALENGTH(h.scope_value))
            )
      )
    ORDER BY e.retain_until, e.hash;
END;
GO

CREATE OR ALTER PROCEDURE log.delete_evidence
    @hash nvarchar(71),
    @now datetimeoffset(7)
AS
BEGIN
    SET NOCOUNT ON;
    IF @@TRANCOUNT = 0
        THROW 51012, 'refused:transaction-required', 1;
    IF @now IS NULL
        THROW 51015, 'refused:invalid-arguments', 1;
    DECLARE @guard bit;
    SELECT @guard = guard_id FROM log.retention_guard WITH (UPDLOCK, HOLDLOCK);

    DECLARE @retain_until datetimeoffset(7);
    SELECT @retain_until = retain_until
    FROM log.evidence_item WITH (UPDLOCK, HOLDLOCK)
    WHERE hash = @hash;
    IF @retain_until > @now
        THROW 51011, 'refused:retention', 1;
    IF EXISTS (
        SELECT 1 FROM log.evidence_item AS e
        JOIN log.legal_hold AS h ON h.released_at IS NULL
        WHERE e.hash = @hash
          AND (
              (h.scope_type = N'case' AND e.case_id = h.scope_value
               AND DATALENGTH(e.case_id) = DATALENGTH(h.scope_value))
              OR
              (h.scope_type = N'decision-type'
               AND e.decision_type COLLATE Latin1_General_100_BIN2 =
                   h.scope_value COLLATE Latin1_General_100_BIN2
               AND DATALENGTH(e.decision_type) = DATALENGTH(h.scope_value))
          )
    )
        THROW 51010, 'refused:legal-hold', 1;

    DELETE FROM log.evidence_item
    OUTPUT deleted.hash, deleted.retention_rule, deleted.case_id
    WHERE hash = @hash;
END;
GO

CREATE OR ALTER PROCEDURE log.set_legal_hold
    @hold_id nvarchar(36),
    @scope_type nvarchar(20),
    @scope_value nvarchar(255)
AS
BEGIN
    SET NOCOUNT ON;
    IF @@TRANCOUNT = 0
        THROW 51012, 'refused:transaction-required', 1;
    IF @hold_id IS NULL OR DATALENGTH(@hold_id) <> 58
       OR @hold_id COLLATE Latin1_General_100_BIN2 NOT LIKE
          (N'lh-' + REPLICATE(N'[0-9A-HJKMNP-TV-Z]', 26)) COLLATE Latin1_General_100_BIN2
       OR @scope_type IS NULL OR @scope_type NOT IN (N'case', N'decision-type')
       OR @scope_value IS NULL OR LEN(@scope_value) = 0
       OR DATALENGTH(@scope_value) <> 2 * LEN(@scope_value)
       OR (@scope_type = N'decision-type' AND CHARINDEX(N'@', @scope_value) > 0)
        THROW 51013, 'refused:invalid-arguments', 1;
    DECLARE @guard bit;
    SELECT @guard = guard_id FROM log.retention_guard WITH (UPDLOCK, HOLDLOCK);
    INSERT INTO log.legal_hold (hold_id, scope_type, scope_value)
    VALUES (@hold_id, @scope_type, @scope_value);
END;
GO

CREATE OR ALTER PROCEDURE log.release_legal_hold
    @hold_id nvarchar(36)
AS
BEGIN
    SET NOCOUNT ON;
    IF @@TRANCOUNT = 0
        THROW 51012, 'refused:transaction-required', 1;
    DECLARE @guard bit;
    SELECT @guard = guard_id FROM log.retention_guard WITH (UPDLOCK, HOLDLOCK);
    UPDATE log.legal_hold SET released_at = SYSUTCDATETIME()
    OUTPUT inserted.hold_id, inserted.scope_type, inserted.scope_value
    WHERE hold_id = @hold_id AND released_at IS NULL;
END;
GO

GRANT EXECUTE ON OBJECT::log.issue_actor_reference TO [decision-service];
GRANT EXECUTE ON OBJECT::log.resolve_actor_reference TO [decision-service];
GRANT EXECUTE ON OBJECT::log.erase_actor_reference TO [decision-service];
GRANT EXECUTE ON OBJECT::log.read_evidence TO [decision-service];
GRANT EXECUTE ON OBJECT::log.set_legal_hold TO [decision-service];
GRANT EXECUTE ON OBJECT::log.release_legal_hold TO [decision-service];
GRANT EXECUTE ON OBJECT::log.store_evidence TO [workflow-host];
GRANT EXECUTE ON OBJECT::log.store_evidence TO [tool-gateway];
GRANT EXECUTE ON OBJECT::log.store_evidence TO [decision-service];
GRANT EXECUTE ON OBJECT::log.store_evidence TO [action-executor];
GRANT EXECUTE ON OBJECT::log.store_evidence TO [boundary-gateway];
GRANT EXECUTE ON OBJECT::log.extend_evidence_retention TO [workflow-host];
GRANT EXECUTE ON OBJECT::log.extend_evidence_retention TO [tool-gateway];
GRANT EXECUTE ON OBJECT::log.extend_evidence_retention TO [decision-service];
GRANT EXECUTE ON OBJECT::log.extend_evidence_retention TO [action-executor];
GRANT EXECUTE ON OBJECT::log.extend_evidence_retention TO [boundary-gateway];
GRANT EXECUTE ON OBJECT::log.list_due_evidence TO [retention-job];
GRANT EXECUTE ON OBJECT::log.delete_evidence TO [retention-job];
GO
