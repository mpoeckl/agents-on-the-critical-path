IF OBJECT_ID(N'retrieval.feed_position', N'U') IS NULL
BEGIN
    CREATE TABLE retrieval.feed_position (
        feed nvarchar(255) NOT NULL CONSTRAINT PK_retrieval_feed_position PRIMARY KEY,
        position nvarchar(255) NOT NULL,
        updated_at datetimeoffset(7) NOT NULL
    );
END
GO

GRANT SELECT, INSERT, UPDATE ON OBJECT::retrieval.feed_position TO [tool-gateway];
