IF OBJECT_ID(N'ops.object_watermark', N'U') IS NULL
BEGIN
    CREATE TABLE ops.object_watermark (
        object_id nvarchar(255) NOT NULL
            CONSTRAINT PK_ops_object_watermark PRIMARY KEY,
        reported_at datetimeoffset(7) NOT NULL,
        updated_at datetimeoffset(7) NOT NULL
    );
END
GO

GRANT SELECT, INSERT, UPDATE ON OBJECT::ops.object_watermark TO [workflow-host];
GO
