IF OBJECT_ID(N'ops.workflow_case', N'U') IS NULL
BEGIN
    CREATE TABLE ops.workflow_case (
        case_id nvarchar(36) NOT NULL
            CONSTRAINT PK_ops_workflow_case PRIMARY KEY,
        workflow nvarchar(255) NOT NULL,
        subjects nvarchar(max) NOT NULL,
        next_check_at datetimeoffset(7) NOT NULL,
        created_at datetimeoffset(7) NOT NULL,
        updated_at datetimeoffset(7) NOT NULL,
        CONSTRAINT FK_ops_workflow_case_case FOREIGN KEY (case_id)
            REFERENCES ops.[case](case_id),
        CONSTRAINT CK_ops_workflow_case_subjects CHECK (ISJSON(subjects, ARRAY) = 1)
    );
END
GO

GRANT SELECT, INSERT, UPDATE ON OBJECT::ops.workflow_case TO [workflow-host];
GO

GRANT SELECT (run_id, outcome) ON OBJECT::ops.run_outcome TO [workflow-host];
GO
