IF SCHEMA_ID(N'ops') IS NULL
    EXEC(N'CREATE SCHEMA ops');
GO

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

IF OBJECT_ID(N'ops.outbox_entry', N'U') IS NULL
BEGIN
    CREATE TABLE ops.outbox_entry (
        message_id nvarchar(255) COLLATE Latin1_General_100_BIN2 NOT NULL
            CONSTRAINT PK_ops_outbox_entry PRIMARY KEY,
        source nvarchar(255) COLLATE Latin1_General_100_BIN2 NOT NULL,
        message_type nvarchar(255) COLLATE Latin1_General_100_BIN2 NOT NULL,
        recipient nvarchar(255) COLLATE Latin1_General_100_BIN2 NOT NULL,
        session_id nvarchar(255) COLLATE Latin1_General_100_BIN2 NULL,
        envelope nvarchar(max) NOT NULL,
        message_hash nvarchar(71) COLLATE Latin1_General_100_BIN2 NOT NULL,
        data_class nvarchar(3) COLLATE Latin1_General_100_BIN2 NOT NULL,
        expires_at datetimeoffset(7) NULL,
        status nvarchar(20) COLLATE Latin1_General_100_BIN2 NOT NULL,
        outcome nvarchar(255) NULL,
        attempts int NOT NULL,
        next_attempt_at datetimeoffset(7) NOT NULL,
        created_at datetimeoffset(7) NOT NULL,
        sent_at datetimeoffset(7) NULL,
        updated_at datetimeoffset(7) NOT NULL,
        produced_by nvarchar(128) COLLATE Latin1_General_100_BIN2 NOT NULL
            CONSTRAINT DF_ops_outbox_entry_produced_by DEFAULT ORIGINAL_LOGIN(),
        CONSTRAINT CK_ops_outbox_entry_envelope CHECK (ISJSON(envelope) = 1),
        CONSTRAINT CK_ops_outbox_entry_hash CHECK (
            DATALENGTH(message_hash) = 142
            AND LEFT(message_hash, 7) = N'sha256:'
            AND SUBSTRING(message_hash, 8, 64) NOT LIKE N'%[^0-9a-f]%'
        ),
        CONSTRAINT CK_ops_outbox_entry_data_class CHECK (
            data_class IN (N'DC1', N'DC2', N'DC3', N'DC4')
        ),
        CONSTRAINT CK_ops_outbox_entry_status CHECK (
            status IN (N'pending', N'sent', N'refused', N'expired', N'closed')
        ),
        CONSTRAINT CK_ops_outbox_entry_attempts CHECK (attempts >= 0)
    );
    CREATE INDEX IX_ops_outbox_entry_due
        ON ops.outbox_entry(status, next_attempt_at, created_at, message_id);
    CREATE INDEX IX_ops_outbox_entry_session
        ON ops.outbox_entry(session_id, created_at, message_id);
    CREATE INDEX IX_ops_outbox_entry_volume
        ON ops.outbox_entry(message_type, recipient, created_at);
END
GO

CREATE OR ALTER TRIGGER ops.check_outbox_entry_producer ON ops.outbox_entry
AFTER INSERT
AS
BEGIN
    SET NOCOUNT ON;
    IF EXISTS (
        SELECT 1 FROM inserted
        WHERE produced_by COLLATE Latin1_General_100_BIN2
                  <> ORIGINAL_LOGIN() COLLATE Latin1_General_100_BIN2
           OR DATALENGTH(produced_by) <> DATALENGTH(ORIGINAL_LOGIN())
    )
        THROW 51000, 'refused:outbox-producer', 1;
END
GO

IF OBJECT_ID(N'ops.outbox_lease', N'U') IS NULL
BEGIN
    CREATE TABLE ops.outbox_lease (
        lease_name nvarchar(255) COLLATE Latin1_General_100_BIN2 NOT NULL
            CONSTRAINT PK_ops_outbox_lease PRIMARY KEY,
        holder nvarchar(255) COLLATE Latin1_General_100_BIN2 NOT NULL,
        expires_at datetimeoffset(7) NOT NULL
    );
END
GO

GRANT SELECT, INSERT ON OBJECT::ops.inbox_entry TO [exchange-relay];
GRANT UPDATE (status, attempts, next_attempt_at, updated_at)
    ON OBJECT::ops.inbox_entry TO [exchange-relay];
GRANT SELECT, INSERT, UPDATE, DELETE ON OBJECT::ops.inbox_lease TO [exchange-relay];
GRANT SELECT, INSERT, UPDATE, DELETE ON OBJECT::ops.outbox_lease TO [exchange-relay];
GRANT SELECT, INSERT ON OBJECT::ops.outbox_entry TO [exchange-relay];
GRANT UPDATE (status, outcome, attempts, next_attempt_at, sent_at, updated_at)
    ON OBJECT::ops.outbox_entry TO [exchange-relay];
GRANT SELECT, INSERT ON OBJECT::ops.outbox_entry TO [workflow-host];
GRANT SELECT, INSERT ON OBJECT::ops.outbox_entry TO [partner-exchange];
GO
