IF SCHEMA_ID(N'xs') IS NULL
    EXEC(N'CREATE SCHEMA xs');
GO

IF OBJECT_ID(N'xs.partner_message', N'U') IS NULL
BEGIN
    CREATE TABLE xs.partner_message (
        message_id nvarchar(255) COLLATE Latin1_General_100_BIN2 NOT NULL
            CONSTRAINT PK_xs_partner_message PRIMARY KEY,
        partner nvarchar(63) COLLATE Latin1_General_100_BIN2 NOT NULL,
        message_type nvarchar(255) COLLATE Latin1_General_100_BIN2 NOT NULL,
        content nvarchar(max) NOT NULL,
        content_hash nvarchar(71) COLLATE Latin1_General_100_BIN2 NOT NULL,
        status nvarchar(20) COLLATE Latin1_General_100_BIN2 NOT NULL,
        candidate_message_id nvarchar(255) COLLATE Latin1_General_100_BIN2 NULL,
        attempts int NOT NULL,
        next_attempt_at datetimeoffset(7) NOT NULL,
        lease_holder nvarchar(255) COLLATE Latin1_General_100_BIN2 NULL,
        lease_expires_at datetimeoffset(7) NULL,
        received_at datetimeoffset(7) NOT NULL,
        updated_at datetimeoffset(7) NOT NULL,
        CONSTRAINT CK_xs_partner_message_content CHECK (ISJSON(content) = 1),
        CONSTRAINT CK_xs_partner_message_hash CHECK (
            DATALENGTH(content_hash) = 142
            AND LEFT(content_hash, 7) = N'sha256:'
            AND SUBSTRING(content_hash, 8, 64) NOT LIKE N'%[^0-9a-f]%'
        ),
        CONSTRAINT CK_xs_partner_message_status CHECK (
            status IN (N'received', N'held', N'forwarded')
        ),
        CONSTRAINT CK_xs_partner_message_attempts CHECK (attempts >= 0)
    );
END
GO

IF OBJECT_ID(N'xs.partner_request', N'U') IS NULL
BEGIN
    CREATE TABLE xs.partner_request (
        request_ref nvarchar(255) COLLATE Latin1_General_100_BIN2 NOT NULL
            CONSTRAINT PK_xs_partner_request PRIMARY KEY,
        partner nvarchar(63) COLLATE Latin1_General_100_BIN2 NOT NULL,
        idempotency_key nvarchar(255) COLLATE Latin1_General_100_BIN2 NOT NULL
            CONSTRAINT UQ_xs_partner_request_idempotency UNIQUE,
        code nvarchar(32) COLLATE Latin1_General_100_BIN2 NOT NULL,
        value bigint NOT NULL,
        due_date date NOT NULL,
        expires_at datetimeoffset(7) NOT NULL,
        state nvarchar(20) COLLATE Latin1_General_100_BIN2 NOT NULL,
        last_sequence int NOT NULL,
        correlation_id nvarchar(255) COLLATE Latin1_General_100_BIN2 NOT NULL,
        message_id nvarchar(255) COLLATE Latin1_General_100_BIN2 NOT NULL,
        received_at datetimeoffset(7) NOT NULL,
        updated_at datetimeoffset(7) NOT NULL,
        CONSTRAINT UQ_xs_partner_request_ref_partner UNIQUE (request_ref, partner),
        CONSTRAINT CK_xs_partner_request_value CHECK (value >= 0),
        CONSTRAINT CK_xs_partner_request_sequence CHECK (last_sequence >= 0),
        CONSTRAINT CK_xs_partner_request_state CHECK (
            state IN (N'Requested', N'Accepted', N'Refused', N'Expired')
        )
    );
END
GO

IF OBJECT_ID(N'xs.partner_request_transition', N'U') IS NULL
BEGIN
    CREATE TABLE xs.partner_request_transition (
        request_ref nvarchar(255) COLLATE Latin1_General_100_BIN2 NOT NULL,
        report_sequence int NOT NULL,
        to_state nvarchar(20) COLLATE Latin1_General_100_BIN2 NOT NULL,
        occurred_at datetimeoffset(7) NOT NULL,
        actor nvarchar(63) COLLATE Latin1_General_100_BIN2 NOT NULL,
        partner nvarchar(63) COLLATE Latin1_General_100_BIN2 NOT NULL,
        CONSTRAINT PK_xs_partner_request_transition PRIMARY KEY (request_ref, report_sequence),
        CONSTRAINT FK_xs_transition_request FOREIGN KEY (request_ref, partner)
            REFERENCES xs.partner_request(request_ref, partner),
        CONSTRAINT CK_xs_transition_sequence CHECK (report_sequence > 0),
        CONSTRAINT CK_xs_transition_state CHECK (
            to_state IN (N'Accepted', N'Refused', N'Expired')
        )
    );
END
GO

IF OBJECT_ID(N'xs.notification_request', N'U') IS NULL
BEGIN
    CREATE TABLE xs.notification_request (
        message_id nvarchar(255) COLLATE Latin1_General_100_BIN2 NOT NULL
            CONSTRAINT PK_xs_notification_request PRIMARY KEY,
        recipient nvarchar(63) COLLATE Latin1_General_100_BIN2 NOT NULL,
        decision_id nvarchar(255) COLLATE Latin1_General_100_BIN2 NOT NULL,
        deadline datetimeoffset(7) NOT NULL,
        expires_at datetimeoffset(7) NOT NULL,
        status nvarchar(20) COLLATE Latin1_General_100_BIN2 NOT NULL,
        attempts int NOT NULL,
        next_attempt_at datetimeoffset(7) NOT NULL,
        received_at datetimeoffset(7) NOT NULL,
        delivered_at datetimeoffset(7) NULL,
        CONSTRAINT CK_xs_notification_request_status CHECK (
            status IN (N'pending', N'delivered', N'expired', N'failed')
        ),
        CONSTRAINT CK_xs_notification_request_attempts CHECK (attempts >= 0)
    );
END
GO

IF OBJECT_ID(N'xs.partner_filter', N'IF') IS NULL
    EXEC(N'CREATE FUNCTION xs.partner_filter(@partner nvarchar(63))
    RETURNS TABLE
    WITH SCHEMABINDING
    AS
    RETURN SELECT 1 AS permitted
    WHERE (
        @partner = CONVERT(nvarchar(4000), SESSION_CONTEXT(N''partner''))
            COLLATE Latin1_General_100_BIN2
        AND DATALENGTH(@partner) = DATALENGTH(CONVERT(nvarchar(4000), SESSION_CONTEXT(N''partner'')))
    ) OR IS_ROLEMEMBER(N''exchange-relay'') = 1 OR IS_ROLEMEMBER(N''workflow-host'') = 1');
GO

IF NOT EXISTS (SELECT 1 FROM sys.security_policies WHERE name = N'partner_partition'
               AND schema_id = SCHEMA_ID(N'xs'))
BEGIN
    CREATE SECURITY POLICY xs.partner_partition
        ADD FILTER PREDICATE xs.partner_filter(partner) ON xs.partner_message,
        ADD BLOCK PREDICATE xs.partner_filter(partner) ON xs.partner_message AFTER INSERT,
        ADD BLOCK PREDICATE xs.partner_filter(partner) ON xs.partner_message AFTER UPDATE,
        ADD BLOCK PREDICATE xs.partner_filter(partner) ON xs.partner_message BEFORE UPDATE,
        ADD BLOCK PREDICATE xs.partner_filter(partner) ON xs.partner_message BEFORE DELETE,
        ADD FILTER PREDICATE xs.partner_filter(partner) ON xs.partner_request,
        ADD BLOCK PREDICATE xs.partner_filter(partner) ON xs.partner_request AFTER INSERT,
        ADD BLOCK PREDICATE xs.partner_filter(partner) ON xs.partner_request AFTER UPDATE,
        ADD BLOCK PREDICATE xs.partner_filter(partner) ON xs.partner_request BEFORE UPDATE,
        ADD BLOCK PREDICATE xs.partner_filter(partner) ON xs.partner_request BEFORE DELETE,
        ADD FILTER PREDICATE xs.partner_filter(partner) ON xs.partner_request_transition,
        ADD BLOCK PREDICATE xs.partner_filter(partner) ON xs.partner_request_transition AFTER INSERT,
        ADD BLOCK PREDICATE xs.partner_filter(partner) ON xs.partner_request_transition AFTER UPDATE,
        ADD BLOCK PREDICATE xs.partner_filter(partner) ON xs.partner_request_transition BEFORE UPDATE,
        ADD BLOCK PREDICATE xs.partner_filter(partner) ON xs.partner_request_transition BEFORE DELETE
        WITH (STATE = ON);
END
GO

GRANT SELECT, INSERT ON OBJECT::xs.partner_message TO [partner-exchange];
GRANT SELECT, INSERT ON OBJECT::xs.partner_request_transition TO [partner-exchange];
GRANT SELECT ON OBJECT::xs.partner_request TO [partner-exchange];
GRANT UPDATE (state, last_sequence, updated_at) ON OBJECT::xs.partner_request TO [partner-exchange];
GRANT SELECT ON OBJECT::xs.partner_message TO [exchange-relay];
GRANT SELECT, INSERT ON OBJECT::xs.partner_request TO [exchange-relay];
GRANT UPDATE (state, last_sequence, updated_at) ON OBJECT::xs.partner_request TO [exchange-relay];
GRANT SELECT, INSERT ON OBJECT::xs.partner_request_transition TO [exchange-relay];
GRANT SELECT, INSERT ON OBJECT::xs.notification_request TO [exchange-relay];
GRANT SELECT ON OBJECT::xs.partner_message TO [workflow-host];
GRANT UPDATE (status, candidate_message_id, attempts, next_attempt_at, lease_holder,
              lease_expires_at, updated_at) ON OBJECT::xs.partner_message TO [workflow-host];
GRANT SELECT ON OBJECT::xs.notification_request TO [notification-service];
GRANT UPDATE (status, attempts, next_attempt_at, delivered_at)
    ON OBJECT::xs.notification_request TO [notification-service];
GO
