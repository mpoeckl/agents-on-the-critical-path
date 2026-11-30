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
            CONSTRAINT DF_evidence_item_stored_at DEFAULT SYSUTCDATETIME()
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

CREATE OR ALTER PROCEDURE log.issue_actor_reference
    @directory_object_id nvarchar(255),
    @candidate nvarchar(30)
AS
BEGIN
    SET NOCOUNT ON;
    IF @@TRANCOUNT = 0
        THROW 51012, 'refused:transaction-required', 1;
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
               AND LEFT(JSON_VALUE(a.versions, '$.decisionType'), LEN(h.scope_value) + 1)
                   COLLATE Latin1_General_100_BIN2 =
                   (h.scope_value + N'@') COLLATE Latin1_General_100_BIN2
               AND DATALENGTH(JSON_VALUE(a.versions, '$.decisionType'))
                   > DATALENGTH(h.scope_value + N'@'))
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
        THROW 51014, 'refused:invalid-decision-type', 1;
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

CREATE OR ALTER PROCEDURE log.list_due_evidence
    @now datetimeoffset(7),
    @limit int
AS
BEGIN
    SET NOCOUNT ON;
    IF @now IS NULL OR @limit IS NULL OR @limit <= 0
        THROW 51015, 'refused:invalid-retention-query', 1;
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
        THROW 51015, 'refused:invalid-retention-query', 1;
    DECLARE @guard bit;
    SELECT @guard = guard_id FROM log.retention_guard WITH (UPDLOCK, HOLDLOCK);

    IF EXISTS (
        SELECT 1 FROM log.evidence_item
        WHERE hash = @hash AND retain_until > @now
    )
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
    OUTPUT deleted.hash, deleted.retention_rule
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
    IF @scope_type IS NULL OR @scope_type NOT IN (N'case', N'decision-type')
       OR @scope_value IS NULL OR LEN(@scope_value) = 0
       OR DATALENGTH(@scope_value) <> 2 * LEN(@scope_value)
       OR (@scope_type = N'decision-type' AND CHARINDEX(N'@', @scope_value) > 0)
        THROW 51013, 'refused:invalid-hold', 1;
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
GRANT EXECUTE ON OBJECT::log.list_due_evidence TO [retention-job];
GRANT EXECUTE ON OBJECT::log.delete_evidence TO [retention-job];
GO
