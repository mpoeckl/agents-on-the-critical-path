IF OBJECT_ID(N'ops.run_budget_use', N'U') IS NULL
BEGIN
    CREATE TABLE ops.run_budget_use (
        run_id nvarchar(36) NOT NULL CONSTRAINT PK_ops_run_budget_use PRIMARY KEY,
        tool_calls int NOT NULL,
        exhausted_at datetimeoffset(7) NULL,
        updated_at datetimeoffset(7) NOT NULL,
        CONSTRAINT FK_ops_run_budget_use_run FOREIGN KEY (run_id) REFERENCES ops.run(run_id),
        CONSTRAINT CK_ops_run_budget_use_tool_calls CHECK (tool_calls >= 0)
    );
END
GO

GRANT SELECT, INSERT, UPDATE ON OBJECT::ops.run_budget_use TO [tool-gateway];
