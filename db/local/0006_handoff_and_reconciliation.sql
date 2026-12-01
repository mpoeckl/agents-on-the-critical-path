IF OBJECT_ID(N'ops.handoff', N'U') IS NULL
BEGIN
    CREATE TABLE ops.handoff (
        handoff_id nvarchar(36) NOT NULL CONSTRAINT PK_ops_handoff PRIMARY KEY,
        decision_id nvarchar(36) NOT NULL,
        version int NOT NULL,
        content_hash nvarchar(71) NOT NULL,
        option_id nvarchar(255) NOT NULL,
        evidence_hash nvarchar(71) NOT NULL,
        issued_at datetimeoffset(7) NOT NULL,
        valid_until datetimeoffset(7) NOT NULL,
        readback_deadline datetimeoffset(7) NOT NULL,
        next_poll_at datetimeoffset(7) NOT NULL,
        invalidated_at datetimeoffset(7) NULL,
        invalidation_reason nvarchar(20) NULL,
        CONSTRAINT UQ_ops_handoff_decision_version UNIQUE (decision_id, version),
        CONSTRAINT FK_ops_handoff_proposal FOREIGN KEY (decision_id, version)
            REFERENCES ops.proposal_version(decision_id, version),
        CONSTRAINT CK_ops_handoff_version CHECK (version > 0),
        CONSTRAINT CK_ops_handoff_validity CHECK (
            issued_at < valid_until AND valid_until < readback_deadline
        ),
        CONSTRAINT CK_ops_handoff_invalidation CHECK (
            (invalidated_at IS NULL AND invalidation_reason IS NULL)
            OR (invalidated_at IS NOT NULL AND invalidation_reason IN (
                N'expired', N'superseded', N'decision-ended'
            ))
        )
    );
END
GO

IF NOT EXISTS (
    SELECT 1 FROM sys.indexes
    WHERE object_id = OBJECT_ID(N'ops.handoff') AND name = N'IX_ops_handoff_poll_due'
)
    CREATE INDEX IX_ops_handoff_poll_due ON ops.handoff (next_poll_at)
        INCLUDE (handoff_id, readback_deadline)
        WHERE next_poll_at IS NOT NULL;
GO

IF OBJECT_ID(N'ops.readback_candidate', N'U') IS NULL
BEGIN
    CREATE TABLE ops.readback_candidate (
        handoff_id nvarchar(36) NOT NULL,
        object_id nvarchar(255) NOT NULL,
        commit_ref nvarchar(255) NOT NULL,
        evidence_hash nvarchar(71) NOT NULL,
        observed_at datetimeoffset(7) NOT NULL,
        CONSTRAINT PK_ops_readback_candidate PRIMARY KEY (handoff_id, object_id, commit_ref),
        CONSTRAINT FK_ops_readback_candidate_handoff FOREIGN KEY (handoff_id)
            REFERENCES ops.handoff(handoff_id)
    );
END
GO

IF OBJECT_ID(N'ops.reconciliation', N'U') IS NULL
BEGIN
    CREATE TABLE ops.reconciliation (
        reconciliation_id nvarchar(36) NOT NULL CONSTRAINT PK_ops_reconciliation PRIMARY KEY,
        handoff_id nvarchar(36) NOT NULL,
        outcome nvarchar(32) NOT NULL,
        candidates nvarchar(max) NOT NULL,
        committer_reason nvarchar(max) NULL,
        disposition nvarchar(max) NULL,
        confirmation nvarchar(max) NULL,
        recorded_at datetimeoffset(7) NOT NULL,
        command_evidence_hashes nvarchar(max) NOT NULL,
        CONSTRAINT FK_ops_reconciliation_handoff FOREIGN KEY (handoff_id)
            REFERENCES ops.handoff(handoff_id),
        CONSTRAINT CK_ops_reconciliation_outcome CHECK (
            outcome IN (
                N'committed-as-approved', N'committed-with-deviation',
                N'conflict', N'outcome-unknown'
            )
        ),
        CONSTRAINT CK_ops_reconciliation_candidates CHECK (ISJSON(candidates, ARRAY) = 1),
        CONSTRAINT CK_ops_reconciliation_reason CHECK (
            committer_reason IS NULL OR ISJSON(committer_reason, OBJECT) = 1
        ),
        CONSTRAINT CK_ops_reconciliation_disposition CHECK (
            disposition IS NULL OR ISJSON(disposition, OBJECT) = 1
        ),
        CONSTRAINT CK_ops_reconciliation_confirmation CHECK (
            confirmation IS NULL OR ISJSON(confirmation, OBJECT) = 1
        ),
        CONSTRAINT CK_ops_reconciliation_commands CHECK (
            ISJSON(command_evidence_hashes, ARRAY) = 1
        )
    );
END
GO

GRANT SELECT, INSERT, UPDATE ON OBJECT::ops.handoff TO [decision-service];
GRANT SELECT, INSERT ON OBJECT::ops.readback_candidate TO [decision-service];
GRANT SELECT, INSERT, UPDATE ON OBJECT::ops.reconciliation TO [decision-service];
GO
