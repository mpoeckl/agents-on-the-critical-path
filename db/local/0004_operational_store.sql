IF SCHEMA_ID(N'ops') IS NULL
    EXEC(N'CREATE SCHEMA ops');
GO

IF OBJECT_ID(N'ops.[case]', N'U') IS NULL
BEGIN
    CREATE TABLE ops.[case] (
        case_id nvarchar(36) NOT NULL CONSTRAINT PK_ops_case PRIMARY KEY,
        decision_type nvarchar(255) NOT NULL,
        organisational_unit nvarchar(255) NOT NULL,
        correlation_id nvarchar(36) NOT NULL,
        state nvarchar(20) NOT NULL,
        outcome nvarchar(255) NULL,
        created_at datetimeoffset(7) NOT NULL,
        updated_at datetimeoffset(7) NOT NULL,
        CONSTRAINT CK_ops_case_state CHECK (state IN (N'Open', N'Escalated', N'Closed'))
    );
END
GO

CREATE OR ALTER TRIGGER ops.check_case_insert ON ops.[case]
AFTER INSERT
AS
BEGIN
    SET NOCOUNT ON;
    IF EXISTS (
        SELECT 1 FROM inserted
        WHERE state COLLATE Latin1_General_100_BIN2 <> N'Open' COLLATE Latin1_General_100_BIN2
           OR DATALENGTH(state) <> DATALENGTH(N'Open')
           OR outcome IS NOT NULL
    )
        THROW 51000, 'refused:case-initial-state', 1;
END
GO

IF OBJECT_ID(N'ops.case_requester', N'U') IS NULL
BEGIN
    CREATE TABLE ops.case_requester (
        case_id nvarchar(36) NOT NULL,
        directory_object_id nvarchar(255) NOT NULL,
        kind nvarchar(20) NOT NULL,
        CONSTRAINT PK_ops_case_requester PRIMARY KEY (case_id, directory_object_id, kind),
        CONSTRAINT FK_ops_case_requester_case FOREIGN KEY (case_id) REFERENCES ops.[case](case_id),
        CONSTRAINT CK_ops_case_requester_kind CHECK (kind IN (N'opener', N'trigger'))
    );
END
GO

IF OBJECT_ID(N'ops.run', N'U') IS NULL
BEGIN
    CREATE TABLE ops.run (
        run_id nvarchar(36) NOT NULL CONSTRAINT PK_ops_run PRIMARY KEY,
        case_id nvarchar(36) NOT NULL,
        decision_type nvarchar(255) NOT NULL,
        decision_id nvarchar(36) NULL,
        workflow nvarchar(255) NOT NULL,
        agent nvarchar(255) NULL,
        access_scope nvarchar(max) NOT NULL,
        budgets nvarchar(max) NOT NULL,
        run_request_id nvarchar(36) NULL,
        input_snapshot_hash nvarchar(71) NULL,
        started_at datetimeoffset(7) NOT NULL,
        CONSTRAINT FK_ops_run_case FOREIGN KEY (case_id) REFERENCES ops.[case](case_id),
        CONSTRAINT CK_ops_run_scope CHECK (ISJSON(access_scope) = 1),
        CONSTRAINT CK_ops_run_budgets CHECK (ISJSON(budgets) = 1)
    );
END
GO

IF OBJECT_ID(N'ops.run_outcome', N'U') IS NULL
BEGIN
    CREATE TABLE ops.run_outcome (
        run_id nvarchar(36) NOT NULL CONSTRAINT PK_ops_run_outcome PRIMARY KEY,
        outcome nvarchar(255) NOT NULL,
        ended_at datetimeoffset(7) NOT NULL,
        input_snapshot_hash nvarchar(71) NULL,
        CONSTRAINT FK_ops_run_outcome_run FOREIGN KEY (run_id) REFERENCES ops.run(run_id)
    );
END
GO

-- Take the run lock before inserting its outcome, in the same order as submission.
CREATE OR ALTER TRIGGER ops.insert_run_outcome ON ops.run_outcome
INSTEAD OF INSERT
AS
BEGIN
    SET NOCOUNT ON;
    DECLARE @locked bigint;
    SELECT @locked = COUNT_BIG(*)
    FROM ops.run AS r WITH (UPDLOCK, HOLDLOCK)
    INNER JOIN inserted AS i ON i.run_id = r.run_id;

    IF EXISTS (
        SELECT 1 FROM inserted AS i
        INNER JOIN ops.run AS r ON r.run_id = i.run_id
        WHERE i.input_snapshot_hash IS NOT NULL AND r.input_snapshot_hash IS NOT NULL
          AND (
              i.input_snapshot_hash COLLATE Latin1_General_100_BIN2
                  <> r.input_snapshot_hash COLLATE Latin1_General_100_BIN2
              OR DATALENGTH(i.input_snapshot_hash) <> DATALENGTH(r.input_snapshot_hash)
          )
    )
        THROW 51000, 'Snapshot hash conflict.', 1;

    INSERT INTO ops.run_outcome (run_id, outcome, ended_at, input_snapshot_hash)
    SELECT run_id, outcome, ended_at, input_snapshot_hash FROM inserted;
END
GO

CREATE OR ALTER TRIGGER ops.check_run_snapshot ON ops.run
AFTER UPDATE
AS
BEGIN
    SET NOCOUNT ON;
    IF EXISTS (
        SELECT 1 FROM inserted AS i
        INNER JOIN ops.run_outcome AS o ON o.run_id = i.run_id
        WHERE i.input_snapshot_hash IS NOT NULL AND o.input_snapshot_hash IS NOT NULL
          AND (
              i.input_snapshot_hash COLLATE Latin1_General_100_BIN2
                  <> o.input_snapshot_hash COLLATE Latin1_General_100_BIN2
              OR DATALENGTH(i.input_snapshot_hash) <> DATALENGTH(o.input_snapshot_hash)
          )
    )
        THROW 51000, 'Snapshot hash conflict.', 1;
END
GO

CREATE OR ALTER TRIGGER ops.check_run_outcome_snapshot ON ops.run_outcome
AFTER UPDATE
AS
BEGIN
    SET NOCOUNT ON;
    IF EXISTS (
        SELECT 1 FROM inserted AS i
        INNER JOIN ops.run AS r WITH (UPDLOCK, HOLDLOCK) ON r.run_id = i.run_id
        WHERE i.input_snapshot_hash IS NOT NULL AND r.input_snapshot_hash IS NOT NULL
          AND (
              i.input_snapshot_hash COLLATE Latin1_General_100_BIN2
                  <> r.input_snapshot_hash COLLATE Latin1_General_100_BIN2
              OR DATALENGTH(i.input_snapshot_hash) <> DATALENGTH(r.input_snapshot_hash)
          )
    )
        THROW 51000, 'Snapshot hash conflict.', 1;
END
GO

IF OBJECT_ID(N'ops.run_trace_step', N'U') IS NULL
BEGIN
    CREATE TABLE ops.run_trace_step (
        run_id nvarchar(36) NOT NULL,
        step int NOT NULL,
        name nvarchar(255) NOT NULL,
        started_at datetimeoffset(7) NOT NULL,
        duration_ms int NOT NULL,
        outcome nvarchar(255) NOT NULL,
        evidence_hashes nvarchar(max) NOT NULL,
        CONSTRAINT PK_ops_run_trace_step PRIMARY KEY (run_id, step),
        CONSTRAINT FK_ops_run_trace_step_run FOREIGN KEY (run_id) REFERENCES ops.run(run_id),
        CONSTRAINT CK_ops_run_trace_duration CHECK (duration_ms >= 0),
        CONSTRAINT CK_ops_run_trace_evidence CHECK (ISJSON(evidence_hashes) = 1)
    );
END
GO

IF OBJECT_ID(N'ops.run_input_label', N'U') IS NULL
BEGIN
    CREATE TABLE ops.run_input_label (
        label_id bigint IDENTITY(1, 1) NOT NULL CONSTRAINT PK_ops_run_input_label PRIMARY KEY,
        run_id nvarchar(36) NOT NULL,
        data_class nvarchar(3) NOT NULL,
        restrictions nvarchar(max) NOT NULL,
        CONSTRAINT FK_ops_run_input_label_run FOREIGN KEY (run_id) REFERENCES ops.run(run_id),
        CONSTRAINT CK_ops_run_input_class CHECK (data_class IN (N'DC1', N'DC2', N'DC3', N'DC4')),
        CONSTRAINT CK_ops_run_input_restrictions CHECK (ISJSON(restrictions) = 1)
    );
END
GO

IF OBJECT_ID(N'ops.decision', N'U') IS NULL
BEGIN
    CREATE TABLE ops.decision (
        decision_id nvarchar(36) NOT NULL CONSTRAINT PK_ops_decision PRIMARY KEY,
        case_id nvarchar(36) NOT NULL,
        decision_type nvarchar(255) NOT NULL,
        state nvarchar(32) NOT NULL,
        state_sequence bigint NOT NULL,
        current_version int NULL,
        content_hash nvarchar(71) NULL,
        deadline datetimeoffset(7) NOT NULL,
        most_recent_run_id nvarchar(36) NULL,
        created_at datetimeoffset(7) NOT NULL,
        updated_at datetimeoffset(7) NOT NULL,
        CONSTRAINT FK_ops_decision_case FOREIGN KEY (case_id) REFERENCES ops.[case](case_id),
        CONSTRAINT FK_ops_decision_run FOREIGN KEY (most_recent_run_id) REFERENCES ops.run(run_id),
        CONSTRAINT CK_ops_decision_state CHECK (state IN (
            N'Proposed', N'AwaitingDecision', N'Approved', N'HandedOff',
            N'CommittedAsApproved', N'CommittedWithDeviation', N'Conflict',
            N'OutcomeUnknown', N'Closed', N'Rejected', N'Expired', N'Escalated'
        )),
        CONSTRAINT CK_ops_decision_sequence CHECK (state_sequence >= 1)
    );
END
GO

IF OBJECT_ID(N'ops.proposal_version', N'U') IS NULL
BEGIN
    CREATE TABLE ops.proposal_version (
        decision_id nvarchar(36) NOT NULL,
        version int NOT NULL,
        run_id nvarchar(36) NOT NULL,
        content_hash nvarchar(71) NOT NULL,
        evidence_hash nvarchar(71) NOT NULL,
        label nvarchar(max) NOT NULL,
        required_approvals nvarchar(max) NOT NULL,
        required_consents nvarchar(max) NOT NULL,
        status nvarchar(20) NOT NULL,
        submission_hash nvarchar(71) NOT NULL,
        created_at datetimeoffset(7) NOT NULL,
        superseded_at datetimeoffset(7) NULL,
        CONSTRAINT PK_ops_proposal_version PRIMARY KEY (decision_id, version),
        CONSTRAINT UQ_ops_proposal_run UNIQUE (run_id),
        CONSTRAINT FK_ops_proposal_decision FOREIGN KEY (decision_id) REFERENCES ops.decision(decision_id),
        CONSTRAINT FK_ops_proposal_run FOREIGN KEY (run_id) REFERENCES ops.run(run_id),
        CONSTRAINT CK_ops_proposal_version CHECK (version > 0),
        CONSTRAINT CK_ops_proposal_status CHECK (status IN (N'current', N'superseded')),
        CONSTRAINT CK_ops_proposal_label CHECK (ISJSON(label) = 1),
        CONSTRAINT CK_ops_proposal_approvals CHECK (ISJSON(required_approvals) = 1),
        CONSTRAINT CK_ops_proposal_consents CHECK (ISJSON(required_consents) = 1)
    );
END
GO

-- Submission holds the same run lock while reading labels and recording its version.
CREATE OR ALTER TRIGGER ops.insert_run_input_label ON ops.run_input_label
WITH EXECUTE AS OWNER
INSTEAD OF INSERT
AS
BEGIN
    SET NOCOUNT ON;
    DECLARE @locked bigint;
    SELECT @locked = COUNT_BIG(*)
    FROM ops.run AS r WITH (UPDLOCK, HOLDLOCK)
    INNER JOIN inserted AS i ON i.run_id = r.run_id;

    IF EXISTS (
        SELECT 1 FROM inserted AS i
        INNER JOIN ops.proposal_version AS p ON p.run_id = i.run_id
    )
        THROW 51000, 'Run already submitted.', 1;

    INSERT INTO ops.run_input_label (run_id, data_class, restrictions)
    SELECT run_id, data_class, restrictions FROM inserted;
END
GO

IF OBJECT_ID(N'ops.proposal_dependency', N'U') IS NULL
BEGIN
    CREATE TABLE ops.proposal_dependency (
        dependency_id bigint IDENTITY(1, 1) NOT NULL CONSTRAINT PK_ops_proposal_dependency PRIMARY KEY,
        decision_id nvarchar(36) NOT NULL,
        version int NOT NULL,
        kind nvarchar(20) NOT NULL,
        reference nvarchar(255) NOT NULL,
        source_version nvarchar(255) NOT NULL,
        CONSTRAINT FK_ops_dependency_proposal FOREIGN KEY (decision_id, version)
            REFERENCES ops.proposal_version(decision_id, version),
        CONSTRAINT CK_ops_dependency_kind CHECK (kind IN (N'object', N'source'))
    );
END
GO

IF OBJECT_ID(N'ops.approval', N'U') IS NULL
BEGIN
    CREATE TABLE ops.approval (
        approval_id nvarchar(36) NOT NULL CONSTRAINT PK_ops_approval PRIMARY KEY,
        decision_id nvarchar(36) NOT NULL,
        version int NOT NULL,
        content_hash nvarchar(71) NOT NULL,
        selected_option nvarchar(255) NOT NULL,
        kind nvarchar(20) NOT NULL,
        requirement nvarchar(max) NOT NULL,
        actor_ref nvarchar(30) NOT NULL,
        access_scope nvarchar(max) NOT NULL,
        recorded_at datetimeoffset(7) NOT NULL,
        valid_until datetimeoffset(7) NOT NULL,
        replaced_at datetimeoffset(7) NULL,
        evidence_hash nvarchar(71) NOT NULL,
        CONSTRAINT FK_ops_approval_proposal FOREIGN KEY (decision_id, version)
            REFERENCES ops.proposal_version(decision_id, version),
        CONSTRAINT CK_ops_approval_kind CHECK (kind IN (N'approval', N'consent')),
        CONSTRAINT CK_ops_approval_requirement CHECK (ISJSON(requirement) = 1),
        CONSTRAINT CK_ops_approval_scope CHECK (ISJSON(access_scope) = 1)
    );
END
GO

IF OBJECT_ID(N'ops.decision_event', N'U') IS NULL
BEGIN
    CREATE TABLE ops.decision_event (
        event_sequence bigint IDENTITY(1, 1) NOT NULL CONSTRAINT PK_ops_decision_event PRIMARY KEY,
        event_id nvarchar(36) NOT NULL CONSTRAINT UQ_ops_decision_event_id UNIQUE,
        event_type nvarchar(100) NOT NULL,
        source nvarchar(100) NOT NULL,
        occurred_at datetimeoffset(7) NOT NULL,
        case_id nvarchar(36) NULL,
        decision_id nvarchar(36) NULL,
        handoff_id nvarchar(36) NULL,
        action_id nvarchar(36) NULL,
        run_id nvarchar(36) NULL,
        version int NULL,
        state nvarchar(32) NULL,
        state_sequence bigint NULL,
        position bigint NULL
    );
    CREATE UNIQUE INDEX UX_ops_decision_event_position ON ops.decision_event(position)
        WHERE position IS NOT NULL;
END
GO

-- Ledger metadata exposes committed transactions only; an uncommitted audit row
-- visible under a read-committed lock belongs to this transaction.
CREATE OR ALTER TRIGGER ops.check_decision_event_insert ON ops.decision_event
WITH EXECUTE AS OWNER
AFTER INSERT
AS
BEGIN
    SET NOCOUNT ON;
    DECLARE @unit nvarchar(63);
    SELECT @unit = unit FROM log.unit_principal WHERE login_name = ORIGINAL_LOGIN();

    IF @unit IS NULL OR @unit NOT IN (N'workflow-host', N'decision-service')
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

IF OBJECT_ID(N'ops.stream_state', N'U') IS NULL
BEGIN
    CREATE TABLE ops.stream_state (
        stream_id bit NOT NULL CONSTRAINT PK_ops_stream_state PRIMARY KEY,
        last_position bigint NOT NULL,
        purge_watermark bigint NOT NULL,
        CONSTRAINT CK_ops_stream_singleton CHECK (stream_id = 1),
        CONSTRAINT CK_ops_stream_positions CHECK (
            purge_watermark >= 0 AND last_position >= purge_watermark
        )
    );
    INSERT INTO ops.stream_state (stream_id, last_position, purge_watermark) VALUES (1, 0, 0);
END
GO

IF OBJECT_ID(N'ops.[switch]', N'U') IS NULL
BEGIN
    CREATE TABLE ops.[switch] (
        decision_type_id nvarchar(255) NOT NULL CONSTRAINT PK_ops_switch PRIMARY KEY,
        agent_step bit NOT NULL,
        r3 bit NOT NULL,
        intake bit NOT NULL,
        suspended bit NOT NULL,
        updated_at datetimeoffset(7) NOT NULL
    );
END
GO

IF OBJECT_ID(N'ops.run_request', N'U') IS NULL
BEGIN
    CREATE TABLE ops.run_request (
        run_request_id nvarchar(36) NOT NULL CONSTRAINT PK_ops_run_request PRIMARY KEY,
        case_id nvarchar(36) NOT NULL,
        decision_id nvarchar(36) NULL,
        reason nvarchar(20) NOT NULL,
        requesting_scope nvarchar(max) NULL,
        requested_at datetimeoffset(7) NOT NULL,
        run_id nvarchar(36) NULL,
        CONSTRAINT FK_ops_request_case FOREIGN KEY (case_id) REFERENCES ops.[case](case_id),
        CONSTRAINT FK_ops_request_decision FOREIGN KEY (decision_id) REFERENCES ops.decision(decision_id),
        CONSTRAINT FK_ops_request_run FOREIGN KEY (run_id) REFERENCES ops.run(run_id),
        CONSTRAINT CK_ops_request_reason CHECK (reason IN (
            N'person-request', N'supersession', N'correction'
        )),
        CONSTRAINT CK_ops_request_scope CHECK (
            requesting_scope IS NULL OR ISJSON(requesting_scope) = 1
        )
    );
END
GO

ALTER TABLE log.evidence_item DROP CONSTRAINT CK_evidence_item_kind;
ALTER TABLE log.evidence_item ADD CONSTRAINT CK_evidence_item_kind CHECK (
    kind COLLATE Latin1_General_100_BIN2 IN (
        N'input-snapshot', N'tool-result', N'model-interaction',
        N'cited-excerpt', N'rule-evaluation', N'handoff-record',
        N'readback', N'exchange-message', N'decision-record'
    ) AND DATALENGTH(kind) = 2 * LEN(kind)
);
GO

GRANT SELECT, INSERT, UPDATE ON OBJECT::ops.[case] TO [decision-service];
GRANT SELECT, INSERT, UPDATE ON OBJECT::ops.case_requester TO [decision-service];
GRANT SELECT, INSERT, UPDATE ON OBJECT::ops.run TO [decision-service];
GRANT SELECT, INSERT, UPDATE ON OBJECT::ops.run_outcome TO [decision-service];
GRANT SELECT, INSERT, UPDATE ON OBJECT::ops.run_trace_step TO [decision-service];
GRANT SELECT, INSERT, UPDATE ON OBJECT::ops.run_input_label TO [decision-service];
GRANT SELECT, INSERT, UPDATE ON OBJECT::ops.decision TO [decision-service];
GRANT SELECT, INSERT, UPDATE ON OBJECT::ops.proposal_version TO [decision-service];
GRANT SELECT, INSERT, UPDATE ON OBJECT::ops.proposal_dependency TO [decision-service];
GRANT SELECT, INSERT, UPDATE ON OBJECT::ops.approval TO [decision-service];
GRANT SELECT, INSERT, UPDATE, DELETE ON OBJECT::ops.decision_event TO [decision-service];
GRANT SELECT, INSERT, UPDATE ON OBJECT::ops.stream_state TO [decision-service];
GRANT SELECT, INSERT, UPDATE ON OBJECT::ops.[switch] TO [decision-service];
GRANT SELECT, INSERT, UPDATE ON OBJECT::ops.run_request TO [decision-service];
GRANT SELECT, INSERT ON OBJECT::ops.[case] TO [workflow-host];
GRANT UPDATE (updated_at) ON OBJECT::ops.[case] TO [workflow-host];
GRANT SELECT, INSERT ON OBJECT::ops.case_requester TO [workflow-host];
GRANT INSERT ON OBJECT::ops.run_outcome TO [workflow-host];
GRANT INSERT ON OBJECT::ops.run_trace_step TO [workflow-host];
GRANT INSERT ON OBJECT::ops.decision_event TO [workflow-host];
GRANT SELECT ON OBJECT::ops.[switch] TO [workflow-host];
GRANT SELECT ON OBJECT::ops.run TO [tool-gateway];
GRANT INSERT ON OBJECT::ops.run_input_label TO [tool-gateway];
GO
