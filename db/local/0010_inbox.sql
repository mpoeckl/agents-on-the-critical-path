IF OBJECT_ID(N'ops.inbox_entry', N'U') IS NULL
BEGIN
    CREATE TABLE ops.inbox_entry (
        source nvarchar(255) COLLATE Latin1_General_100_BIN2 NOT NULL,
        message_id nvarchar(255) COLLATE Latin1_General_100_BIN2 NOT NULL,
        message_hash nvarchar(71) COLLATE Latin1_General_100_BIN2 NOT NULL,
        message_type nvarchar(255) NOT NULL,
        data_class nvarchar(3) COLLATE Latin1_General_100_BIN2 NOT NULL,
        restrictions nvarchar(max) NOT NULL,
        session_id nvarchar(255) COLLATE Latin1_General_100_BIN2 NULL,
        message nvarchar(max) NOT NULL,
        status nvarchar(20) COLLATE Latin1_General_100_BIN2 NOT NULL,
        attempts int NOT NULL,
        next_attempt_at datetimeoffset(7) NOT NULL,
        received_at datetimeoffset(7) NOT NULL,
        updated_at datetimeoffset(7) NOT NULL,
        CONSTRAINT PK_ops_inbox_entry PRIMARY KEY NONCLUSTERED (source, message_id),
        CONSTRAINT CK_ops_inbox_entry_hash CHECK (
            DATALENGTH(message_hash) = 142
            AND LEFT(message_hash, 7) = N'sha256:'
            AND SUBSTRING(message_hash, 8, 64) NOT LIKE N'%[^0-9a-f]%'
        ),
        CONSTRAINT CK_ops_inbox_entry_data_class CHECK (
            data_class IN (N'DC1', N'DC2', N'DC3', N'DC4')
        ),
        CONSTRAINT CK_ops_inbox_entry_restrictions CHECK (
            ISJSON(restrictions, ARRAY) = 1
        ),
        CONSTRAINT CK_ops_inbox_entry_message CHECK (ISJSON(message) = 1),
        CONSTRAINT CK_ops_inbox_entry_status CHECK (
            status IN (N'received', N'applied', N'rejected', N'dead-lettered')
        ),
        CONSTRAINT CK_ops_inbox_entry_attempts CHECK (attempts >= 0)
    );
    CREATE INDEX IX_ops_inbox_entry_due
        ON ops.inbox_entry(status, next_attempt_at, received_at, source, message_id);
    CREATE INDEX IX_ops_inbox_entry_session
        ON ops.inbox_entry(session_id, received_at, source, message_id);
END
GO

CREATE OR ALTER TRIGGER ops.check_inbox_entry_restrictions ON ops.inbox_entry
AFTER INSERT, UPDATE
AS
BEGIN
    SET NOCOUNT ON;
    IF EXISTS (
        SELECT 1 FROM inserted AS i WHERE ISJSON(i.restrictions, ARRAY) <> 1
    )
        THROW 51000, 'refused:inbox-restrictions', 1;
    IF EXISTS (
        SELECT 1
        FROM inserted AS i
        CROSS APPLY OPENJSON(i.restrictions) AS restriction
        WHERE restriction.[type] <> 1
           OR DATALENGTH(restriction.[value]) = 0
    )
        THROW 51000, 'refused:inbox-restrictions', 1;
END
GO

IF OBJECT_ID(N'ops.inbox_lease', N'U') IS NULL
BEGIN
    CREATE TABLE ops.inbox_lease (
        session_key nvarchar(511) COLLATE Latin1_General_100_BIN2 NOT NULL
            CONSTRAINT PK_ops_inbox_lease PRIMARY KEY NONCLUSTERED,
        holder nvarchar(255) COLLATE Latin1_General_100_BIN2 NOT NULL,
        expires_at datetimeoffset(7) NOT NULL
    );
END
GO

GRANT SELECT, INSERT ON OBJECT::ops.inbox_entry TO [workflow-host];
GRANT UPDATE (status, attempts, next_attempt_at, updated_at)
    ON OBJECT::ops.inbox_entry TO [workflow-host];
GRANT SELECT, INSERT, UPDATE, DELETE ON OBJECT::ops.inbox_lease TO [workflow-host];
GRANT SELECT, INSERT ON OBJECT::ops.inbox_entry TO [boundary-gateway];
GO
