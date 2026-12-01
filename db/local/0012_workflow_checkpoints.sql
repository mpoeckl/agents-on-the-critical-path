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

GRANT SELECT, INSERT, DELETE ON OBJECT::ops.workflow_checkpoint TO [workflow-host];
GO
