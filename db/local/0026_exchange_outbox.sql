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

IF OBJECT_ID(N'ops.released_reference', N'U') IS NULL
BEGIN
    CREATE TABLE ops.released_reference (
        reference nvarchar(255) COLLATE Latin1_General_100_BIN2 NOT NULL
            CONSTRAINT PK_ops_released_reference PRIMARY KEY,
        local_object nvarchar(255) COLLATE Latin1_General_100_BIN2 NOT NULL,
        recipient nvarchar(255) COLLATE Latin1_General_100_BIN2 NOT NULL,
        message_type nvarchar(255) COLLATE Latin1_General_100_BIN2 NOT NULL,
        issued_at datetimeoffset(7) NOT NULL
    );
    CREATE INDEX IX_ops_released_reference_object
        ON ops.released_reference(local_object, recipient, message_type);
END
GO

GRANT SELECT, INSERT ON OBJECT::ops.outbox_entry TO [workflow-host];
GRANT SELECT, INSERT ON OBJECT::ops.released_reference TO [workflow-host];
GRANT SELECT, INSERT ON OBJECT::ops.outbox_entry TO [decision-service];
GRANT SELECT, INSERT ON OBJECT::ops.released_reference TO [decision-service];
GRANT SELECT ON OBJECT::ops.outbox_entry TO [boundary-gateway];
GRANT UPDATE (status, outcome, attempts, next_attempt_at, sent_at, updated_at)
    ON OBJECT::ops.outbox_entry TO [boundary-gateway];
GRANT SELECT ON OBJECT::ops.released_reference TO [boundary-gateway];
GRANT SELECT, INSERT, UPDATE, DELETE ON OBJECT::ops.outbox_lease TO [boundary-gateway];
GO
