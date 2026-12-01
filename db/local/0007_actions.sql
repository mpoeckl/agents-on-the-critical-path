IF SCHEMA_ID(N'ops') IS NULL
    EXEC(N'CREATE SCHEMA ops');
GO

IF OBJECT_ID(N'ops.action_request', N'U') IS NULL
BEGIN
    CREATE TABLE ops.action_request (
        action_id nvarchar(36) NOT NULL CONSTRAINT PK_ops_action_request PRIMARY KEY,
        run_id nvarchar(36) NOT NULL,
        option_id nvarchar(255) NOT NULL,
        action_type nvarchar(255) NOT NULL,
        idempotency_key nvarchar(128) NOT NULL,
        expires_at datetimeoffset(7) NOT NULL,
        parameters nvarchar(max) NOT NULL,
        requested_at datetimeoffset(7) NOT NULL,
        CONSTRAINT UQ_ops_action_request_run_option_type UNIQUE (run_id, option_id, action_type),
        CONSTRAINT UQ_ops_action_request_key UNIQUE (idempotency_key),
        CONSTRAINT FK_ops_action_request_run FOREIGN KEY (run_id) REFERENCES ops.run(run_id),
        CONSTRAINT CK_ops_action_request_parameters CHECK (ISJSON(parameters, ARRAY) = 1),
        CONSTRAINT CK_ops_action_request_expiry CHECK (expires_at > requested_at)
    );
END
GO

IF OBJECT_ID(N'ops.action_cancellation', N'U') IS NULL
BEGIN
    CREATE TABLE ops.action_cancellation (
        action_id nvarchar(36) NOT NULL CONSTRAINT PK_ops_action_cancellation PRIMARY KEY,
        reason nvarchar(255) NOT NULL,
        requested_at datetimeoffset(7) NOT NULL,
        CONSTRAINT FK_ops_action_cancellation_request FOREIGN KEY (action_id)
            REFERENCES ops.action_request(action_id)
    );
END
GO

IF OBJECT_ID(N'ops.action', N'U') IS NULL
BEGIN
    CREATE TABLE ops.action (
        action_id nvarchar(36) NOT NULL CONSTRAINT PK_ops_action PRIMARY KEY,
        case_id nvarchar(36) NOT NULL,
        run_id nvarchar(36) NOT NULL,
        decision_type nvarchar(255) NOT NULL,
        action_type nvarchar(255) NOT NULL,
        option_id nvarchar(255) NOT NULL,
        idempotency_key nvarchar(128) NOT NULL,
        expires_at datetimeoffset(7) NOT NULL,
        state nvarchar(32) NOT NULL,
        requested_at datetimeoffset(7) NOT NULL,
        updated_at datetimeoffset(7) NOT NULL,
        next_attempt_at datetimeoffset(7) NULL,
        attempt_count int NOT NULL CONSTRAINT DF_ops_action_attempt_count DEFAULT (0),
        dead_lettered bit NOT NULL CONSTRAINT DF_ops_action_dead_lettered DEFAULT (0),
        last_dispatch_at datetimeoffset(7) NULL,
        CONSTRAINT UQ_ops_action_key UNIQUE (idempotency_key),
        CONSTRAINT FK_ops_action_request FOREIGN KEY (action_id)
            REFERENCES ops.action_request(action_id),
        CONSTRAINT FK_ops_action_run FOREIGN KEY (run_id) REFERENCES ops.run(run_id),
        CONSTRAINT CK_ops_action_state CHECK (state IN (
            N'Requested', N'Accepted', N'Refused', N'OutcomeUnknown',
            N'CancellationPending', N'Cancelled', N'Expired', N'Converted'
        )),
        CONSTRAINT CK_ops_action_attempt_count CHECK (attempt_count >= 0)
    );
    CREATE INDEX IX_ops_action_work ON ops.action (state, next_attempt_at, expires_at);
END
GO

IF OBJECT_ID(N'ops.action_transition', N'U') IS NULL
BEGIN
    CREATE TABLE ops.action_transition (
        action_id nvarchar(36) NOT NULL,
        transition_sequence int NOT NULL,
        state nvarchar(32) NOT NULL,
        occurred_at datetimeoffset(7) NOT NULL,
        outcome nvarchar(255) NOT NULL,
        CONSTRAINT PK_ops_action_transition PRIMARY KEY (action_id, transition_sequence),
        CONSTRAINT FK_ops_action_transition_action FOREIGN KEY (action_id)
            REFERENCES ops.action(action_id),
        CONSTRAINT CK_ops_action_transition_state CHECK (state IN (
            N'Requested', N'Accepted', N'Refused', N'OutcomeUnknown',
            N'CancellationPending', N'Cancelled', N'Expired', N'Converted'
        )),
        CONSTRAINT CK_ops_action_transition_sequence CHECK (transition_sequence > 0)
    );
END
GO

IF OBJECT_ID(N'ops.action_limit_counter', N'U') IS NULL
BEGIN
    CREATE TABLE ops.action_limit_counter (
        decision_type nvarchar(255) NOT NULL,
        limit_kind nvarchar(20) NOT NULL,
        limit_scope nvarchar(20) NOT NULL,
        scope_key nvarchar(512) NOT NULL,
        active_number int NOT NULL,
        active_quantity decimal(38, 6) NOT NULL,
        active_duration_seconds decimal(38, 6) NOT NULL,
        CONSTRAINT PK_ops_action_limit_counter PRIMARY KEY
            (decision_type, limit_kind, limit_scope, scope_key),
        CONSTRAINT CK_ops_action_limit_kind CHECK (
            limit_kind IN (N'number', N'quantity', N'duration')
        ),
        CONSTRAINT CK_ops_action_limit_scope CHECK (
            limit_scope IN (N'case', N'decision-type', N'counterparty')
        ),
        CONSTRAINT CK_ops_action_limit_values CHECK (
            active_number >= 0 AND active_quantity >= 0 AND active_duration_seconds >= 0
        )
    );
END
GO

IF OBJECT_ID(N'ops.action_limit_reservation', N'U') IS NULL
BEGIN
    CREATE TABLE ops.action_limit_reservation (
        action_id nvarchar(36) NOT NULL,
        decision_type nvarchar(255) NOT NULL,
        limit_kind nvarchar(20) NOT NULL,
        limit_scope nvarchar(20) NOT NULL,
        scope_key nvarchar(512) NOT NULL,
        reserved_value decimal(38, 6) NOT NULL,
        CONSTRAINT PK_ops_action_limit_reservation PRIMARY KEY
            (action_id, decision_type, limit_kind, limit_scope, scope_key),
        CONSTRAINT FK_ops_action_limit_reservation_action FOREIGN KEY (action_id)
            REFERENCES ops.action(action_id),
        CONSTRAINT CK_ops_action_limit_reservation_value CHECK (reserved_value >= 0)
    );
END
GO

IF SCHEMA_ID(N'sample_action') IS NULL
    EXEC(N'CREATE SCHEMA sample_action');
GO

IF OBJECT_ID(N'sample_action.action', N'U') IS NULL
BEGIN
    CREATE TABLE sample_action.action (
        idempotency_key nvarchar(128) NOT NULL CONSTRAINT PK_sample_action_action PRIMARY KEY,
        parameters nvarchar(max) NOT NULL,
        expires_at datetimeoffset(7) NOT NULL,
        state nvarchar(32) NOT NULL,
        created_at datetimeoffset(7) NOT NULL,
        updated_at datetimeoffset(7) NOT NULL,
        CONSTRAINT CK_sample_action_parameters CHECK (ISJSON(parameters, OBJECT) = 1),
        CONSTRAINT CK_sample_action_state CHECK (
            state IN (N'Accepted', N'Refused', N'Cancelled', N'Expired', N'Converted')
        )
    );
END
GO

IF OBJECT_ID(N'sample_action.test_switch', N'U') IS NULL
BEGIN
    CREATE TABLE sample_action.test_switch (
        switch_id bit NOT NULL CONSTRAINT PK_sample_action_test_switch PRIMARY KEY,
        lose_next_request bit NOT NULL,
        drop_next_request_response bit NOT NULL,
        drop_next_cancellation_response bit NOT NULL,
        CONSTRAINT CK_sample_action_test_switch_singleton CHECK (switch_id = 1)
    );
    INSERT INTO sample_action.test_switch
        (switch_id, lose_next_request, drop_next_request_response, drop_next_cancellation_response)
        VALUES (1, 0, 0, 0);
END
GO

CREATE OR ALTER TRIGGER ops.check_decision_event_insert ON ops.decision_event
WITH EXECUTE AS OWNER
AFTER INSERT
AS
BEGIN
    SET NOCOUNT ON;
    DECLARE @unit nvarchar(63);
    SELECT @unit = unit FROM log.unit_principal WHERE login_name = ORIGINAL_LOGIN();

    IF @unit IS NULL
       OR @unit NOT IN (N'workflow-host', N'decision-service', N'action-executor')
        THROW 51000, 'refused:event-writer', 1;

    IF EXISTS (
        SELECT 1 FROM inserted AS i
        WHERE i.position IS NOT NULL
          OR i.source COLLATE Latin1_General_100_BIN2
              <> CONCAT(N'urn:', @unit) COLLATE Latin1_General_100_BIN2
          OR DATALENGTH(i.source) <> DATALENGTH(CONCAT(N'urn:', @unit))
          OR DATALENGTH(i.event_type) <> 2 * LEN(i.event_type)
          OR i.event_type COLLATE Latin1_General_100_BIN2 NOT IN (
              N'case.opened', N'case.updated', N'case.escalated', N'case.closed',
              N'proposal.versioned', N'proposal.superseded', N'decision.queued',
              N'decision.approved', N'decision.consented', N'decision.rejected',
              N'decision.rechecked', N'decision.expired', N'decision.escalated',
              N'decision.closed', N'handoff.issued', N'handoff.invalidated',
              N'readback.observed', N'reconciliation.recorded',
              N'reconciliation.reason-recorded', N'reconciliation.confirmed',
              N'deviation.disposed', N'action.requested', N'action.accepted',
              N'action.refused', N'action.unknown', N'action.status-queried',
              N'action.cancel-requested', N'action.cancelled', N'action.expired',
              N'action.converted'
          )
          OR NOT EXISTS (
              SELECT 1 FROM log.event_type_writer AS w
              WHERE w.unit = @unit AND w.event_type COLLATE Latin1_General_100_BIN2
                  = i.event_type COLLATE Latin1_General_100_BIN2
          )
          OR NOT EXISTS (
              SELECT 1
              FROM log.audit_record AS a WITH (READCOMMITTEDLOCK)
              WHERE a.record_id COLLATE Latin1_General_100_BIN2
                      = i.event_id COLLATE Latin1_General_100_BIN2
                AND DATALENGTH(a.record_id) = DATALENGTH(i.event_id)
                AND a.event_type COLLATE Latin1_General_100_BIN2
                      = i.event_type COLLATE Latin1_General_100_BIN2
                AND a.zone = N'local'
                AND TRY_CONVERT(datetimeoffset(7), a.recorded_at) = i.occurred_at
                AND NOT EXISTS (
                    SELECT CONVERT(varbinary(max), i.case_id),
                           CONVERT(varbinary(max), i.decision_id),
                           CONVERT(varbinary(max), i.run_id),
                           CONVERT(varbinary(max), i.action_id),
                           i.version, CONVERT(varbinary(max), i.state)
                    EXCEPT
                    SELECT CONVERT(varbinary(max), a.case_id),
                           CONVERT(varbinary(max), a.decision_id),
                           CONVERT(varbinary(max), a.run_id),
                           CONVERT(varbinary(max), a.action_id),
                           a.version, CONVERT(varbinary(max), a.to_state)
                )
                AND NOT EXISTS (
                    SELECT 1 FROM sys.database_ledger_transactions AS t
                    WHERE t.transaction_id = a.ledger_start_transaction_id
                )
          )
    )
        THROW 51000, 'refused:event-record', 1;
END
GO

GRANT SELECT, INSERT ON OBJECT::ops.action_request TO [workflow-host];
GRANT SELECT, INSERT ON OBJECT::ops.action_cancellation TO [workflow-host];
GRANT SELECT (run_id, case_id) ON OBJECT::ops.run TO [workflow-host];
GRANT SELECT, INSERT ON OBJECT::ops.action_request TO [decision-service];
GRANT SELECT, INSERT ON OBJECT::ops.action_cancellation TO [decision-service];
GRANT SELECT ON OBJECT::ops.action TO [decision-service];
GRANT SELECT ON OBJECT::ops.action_transition TO [decision-service];
GRANT SELECT ON OBJECT::ops.action_request TO [action-executor];
GRANT SELECT ON OBJECT::ops.action_cancellation TO [action-executor];
GRANT SELECT, INSERT, UPDATE ON OBJECT::ops.action TO [action-executor];
GRANT SELECT, INSERT ON OBJECT::ops.action_transition TO [action-executor];
GRANT SELECT, INSERT, UPDATE ON OBJECT::ops.action_limit_counter TO [action-executor];
GRANT SELECT, INSERT, DELETE ON OBJECT::ops.action_limit_reservation TO [action-executor];
GRANT SELECT ON OBJECT::ops.run TO [action-executor];
GRANT SELECT ON OBJECT::ops.[switch] TO [action-executor];
GRANT INSERT ON OBJECT::ops.decision_event TO [action-executor];
GRANT SELECT, INSERT, UPDATE ON SCHEMA::sample_action TO [action-executor];
GO
