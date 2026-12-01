IF DATABASE_PRINCIPAL_ID(N'evaluation-runner') IS NULL
    CREATE ROLE [evaluation-runner];
GO

INSERT INTO log.event_type_writer (event_type, unit)
SELECT v.event_type, N'evaluation-runner'
FROM (VALUES (N'case.opened'), (N'run.completed'), (N'run.stopped')) AS v(event_type)
WHERE NOT EXISTS (
    SELECT 1 FROM log.event_type_writer AS w
    WHERE w.event_type = v.event_type AND w.unit = N'evaluation-runner'
);
GO

GRANT EXECUTE ON OBJECT::log.chain_head TO [evaluation-runner];
GRANT EXECUTE ON OBJECT::log.append_audit_record TO [evaluation-runner];
GRANT EXECUTE ON OBJECT::log.store_evidence TO [evaluation-runner];
GRANT EXECUTE ON OBJECT::log.extend_evidence_retention TO [evaluation-runner];
GRANT SELECT, INSERT ON OBJECT::ops.[case] TO [evaluation-runner];
GRANT INSERT ON OBJECT::ops.case_trigger TO [evaluation-runner];
GRANT SELECT, INSERT ON OBJECT::ops.inbox_entry TO [evaluation-runner];
GRANT UPDATE (status, attempts, next_attempt_at, updated_at)
    ON OBJECT::ops.inbox_entry TO [evaluation-runner];
GRANT SELECT, DELETE ON OBJECT::ops.inbox_lease TO [evaluation-runner];
GRANT SELECT (run_id, case_id) ON OBJECT::ops.run TO [evaluation-runner];
GRANT INSERT ON OBJECT::ops.run_outcome TO [evaluation-runner];
GRANT INSERT ON OBJECT::ops.run_trace_step TO [evaluation-runner];
GRANT INSERT ON OBJECT::ops.decision_event TO [evaluation-runner];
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
              AND (
                  (p.unit COLLATE Latin1_General_100_BIN2 = N'boundary-gateway'
                   AND DATALENGTH(p.unit) = DATALENGTH(N'boundary-gateway'))
                  OR (p.unit COLLATE Latin1_General_100_BIN2 = N'evaluation-runner'
                      AND DATALENGTH(p.unit) = DATALENGTH(N'evaluation-runner'))
              )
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

CREATE OR ALTER TRIGGER ops.check_decision_event_insert ON ops.decision_event
WITH EXECUTE AS OWNER
AFTER INSERT
AS
BEGIN
    SET NOCOUNT ON;
    DECLARE @unit nvarchar(63);
    SELECT @unit = unit FROM log.unit_principal WHERE login_name = ORIGINAL_LOGIN();

    IF @unit IS NULL
       OR @unit NOT IN (N'workflow-host', N'decision-service', N'action-executor', N'evaluation-runner')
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
