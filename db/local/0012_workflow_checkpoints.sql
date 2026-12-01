IF OBJECT_ID(N'ops.workflow_checkpoint', N'U') IS NULL
BEGIN
    CREATE TABLE ops.workflow_checkpoint (
        checkpoint_id nvarchar(64) NOT NULL
            CONSTRAINT PK_ops_workflow_checkpoint PRIMARY KEY,
        run_id nvarchar(36) NOT NULL,
        workflow nvarchar(255) NOT NULL,
        sequence int NOT NULL,
        content nvarchar(max) NOT NULL,
        created_at datetimeoffset(7) NOT NULL,
        CONSTRAINT FK_ops_workflow_checkpoint_run FOREIGN KEY (run_id) REFERENCES ops.run(run_id),
        CONSTRAINT UQ_ops_workflow_checkpoint_run_sequence UNIQUE (run_id, sequence),
        CONSTRAINT CK_ops_workflow_checkpoint_sequence CHECK (sequence >= 1),
        CONSTRAINT CK_ops_workflow_checkpoint_content CHECK (ISJSON(content) = 1)
    );
END
GO

CREATE OR ALTER PROCEDURE ops.lock_active_checkpoint_run
    @run_id nvarchar(36)
WITH EXECUTE AS OWNER
AS
BEGIN
    SET NOCOUNT ON;
    IF @@TRANCOUNT = 0
        THROW 51012, 'Transaction required.', 1;

    DECLARE @locked_run nvarchar(36);
    SELECT @locked_run = run_id
    FROM ops.run WITH (UPDLOCK, HOLDLOCK)
    WHERE run_id = @run_id;

    IF @locked_run IS NULL
        THROW 51013, 'Invalid run.', 1;

    IF EXISTS (SELECT 1 FROM ops.run_outcome WHERE run_id = @run_id)
        THROW 51016, 'Run already completed.', 1;
END
GO

GRANT SELECT, INSERT, DELETE ON OBJECT::ops.workflow_checkpoint TO [workflow-host];
GRANT EXECUTE ON OBJECT::ops.lock_active_checkpoint_run TO [workflow-host];
GO
