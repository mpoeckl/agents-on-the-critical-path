IF OBJECT_ID(N'ops.feed_position', N'U') IS NULL
BEGIN
    CREATE TABLE ops.feed_position (
        feed nvarchar(255) NOT NULL CONSTRAINT PK_ops_feed_position PRIMARY KEY,
        position nvarchar(255) NOT NULL,
        updated_at datetimeoffset(7) NOT NULL
    );
END
GO

GRANT SELECT, INSERT, UPDATE ON OBJECT::ops.feed_position TO [workflow-host];
GO
