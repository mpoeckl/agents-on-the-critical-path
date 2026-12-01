IF SCHEMA_ID(N'ops') IS NULL
    EXEC(N'CREATE SCHEMA ops');
GO

IF OBJECT_ID(N'ops.idempotency_key', N'U') IS NULL
BEGIN
    CREATE TABLE ops.idempotency_key (
        caller_hash char(64) NOT NULL,
        resource nvarchar(512) NOT NULL,
        idempotency_key nvarchar(128) NOT NULL,
        request_hash nvarchar(71) NOT NULL,
        case_id nvarchar(36) NULL,
        response_status smallint NULL,
        response_etag nvarchar(256) NULL,
        response_body nvarchar(max) NULL,
        created_at datetimeoffset(7) NOT NULL,
        CONSTRAINT PK_ops_idempotency_key
            PRIMARY KEY (caller_hash, resource, idempotency_key),
        CONSTRAINT FK_ops_idempotency_case
            FOREIGN KEY (case_id) REFERENCES ops.[case](case_id),
        CONSTRAINT CK_ops_idempotency_response CHECK (
            (response_status IS NULL AND response_body IS NULL)
            OR (response_status IS NOT NULL AND response_body IS NOT NULL
                AND response_status BETWEEN 200 AND 299 AND ISJSON(response_body) = 1)
        )
    );
    CREATE INDEX IX_ops_idempotency_case_created
        ON ops.idempotency_key(case_id, created_at);
END
GO

GRANT SELECT, INSERT, UPDATE, DELETE ON OBJECT::ops.idempotency_key TO [decision-service];
GO
