IF COL_LENGTH(N'ops.inbox_entry', N'received_by') IS NULL
BEGIN
    ALTER TABLE ops.inbox_entry ADD received_by nvarchar(128)
        COLLATE Latin1_General_100_BIN2 NOT NULL
        CONSTRAINT DF_ops_inbox_entry_received_by DEFAULT ORIGINAL_LOGIN();
END
GO

CREATE OR ALTER TRIGGER ops.check_inbox_entry_receiver ON ops.inbox_entry
AFTER INSERT
AS
BEGIN
    SET NOCOUNT ON;
    IF EXISTS (
        SELECT 1 FROM inserted
        WHERE received_by COLLATE Latin1_General_100_BIN2
                  <> ORIGINAL_LOGIN() COLLATE Latin1_General_100_BIN2
           OR DATALENGTH(received_by) <> DATALENGTH(ORIGINAL_LOGIN())
    )
        THROW 51000, 'refused:inbox-receiver', 1;
END
GO

IF OBJECT_ID(N'ops.case_trigger', N'U') IS NULL
BEGIN
    CREATE TABLE ops.case_trigger (
        case_id nvarchar(36) NOT NULL CONSTRAINT PK_ops_case_trigger PRIMARY KEY,
        source nvarchar(255) COLLATE Latin1_General_100_BIN2 NOT NULL,
        message_id nvarchar(255) COLLATE Latin1_General_100_BIN2 NOT NULL,
        data_class nvarchar(3) COLLATE Latin1_General_100_BIN2 NULL,
        restrictions nvarchar(max) NULL,
        CONSTRAINT FK_ops_case_trigger_case FOREIGN KEY (case_id) REFERENCES ops.[case](case_id),
        CONSTRAINT CK_ops_case_trigger_label CHECK (
            data_class IS NOT NULL AND restrictions IS NOT NULL
            AND data_class IN (N'DC1', N'DC2', N'DC3', N'DC4')
            AND ISJSON(restrictions, ARRAY) = 1
        )
    );
END
GO

-- Run insertion and trigger insertion serialise on the case, including direct SQL inserts.
CREATE OR ALTER TRIGGER ops.insert_run ON ops.run
WITH EXECUTE AS OWNER
INSTEAD OF INSERT
AS
BEGIN
    SET NOCOUNT ON;
    DECLARE @locked bigint;
    SELECT @locked = COUNT_BIG(*)
    FROM ops.[case] AS c WITH (UPDLOCK, HOLDLOCK)
    INNER JOIN inserted AS i ON i.case_id = c.case_id;

    INSERT INTO ops.run (
        run_id, case_id, decision_type, decision_id, workflow, agent, access_scope, budgets,
        run_request_id, input_snapshot_hash, started_at
    )
    SELECT run_id, case_id, decision_type, decision_id, workflow, agent, access_scope, budgets,
           run_request_id, input_snapshot_hash, started_at
    FROM inserted;
END
GO

CREATE OR ALTER TRIGGER ops.insert_case_trigger ON ops.case_trigger
WITH EXECUTE AS OWNER
INSTEAD OF INSERT
AS
BEGIN
    SET NOCOUNT ON;
    IF EXISTS (
        SELECT 1 FROM inserted WHERE data_class IS NOT NULL OR restrictions IS NOT NULL
    )
        THROW 51022, 'refused:trigger-label', 1;

    DECLARE @locked bigint;
    SELECT @locked = COUNT_BIG(*)
    FROM ops.[case] AS c WITH (UPDLOCK, HOLDLOCK)
    INNER JOIN inserted AS i ON i.case_id = c.case_id;

    IF EXISTS (
        SELECT 1 FROM inserted AS i
        WHERE NOT EXISTS (
            SELECT 1
            FROM ops.inbox_entry AS e
            INNER JOIN log.unit_principal AS p
                ON p.login_name COLLATE Latin1_General_100_BIN2 = e.received_by
                AND DATALENGTH(p.login_name) = DATALENGTH(e.received_by)
            WHERE e.source = i.source AND DATALENGTH(e.source) = DATALENGTH(i.source)
              AND e.message_id = i.message_id
              AND DATALENGTH(e.message_id) = DATALENGTH(i.message_id)
              AND p.unit COLLATE Latin1_General_100_BIN2 = N'boundary-gateway'
              AND DATALENGTH(p.unit) = DATALENGTH(N'boundary-gateway')
        )
    )
        THROW 51020, 'refused:unknown-trigger', 1;

    IF EXISTS (
        SELECT 1 FROM inserted AS i
        INNER JOIN ops.run AS r ON r.case_id = i.case_id
    )
        THROW 51021, 'refused:case-has-runs', 1;

    INSERT INTO ops.case_trigger (case_id, source, message_id, data_class, restrictions)
    SELECT i.case_id, i.source, i.message_id, e.data_class, e.restrictions
    FROM inserted AS i
    INNER JOIN ops.inbox_entry AS e
        ON e.source = i.source AND DATALENGTH(e.source) = DATALENGTH(i.source)
        AND e.message_id = i.message_id AND DATALENGTH(e.message_id) = DATALENGTH(i.message_id);
END
GO

GRANT INSERT ON OBJECT::ops.case_trigger TO [workflow-host];
GRANT SELECT ON OBJECT::ops.case_trigger TO [decision-service];
GO
