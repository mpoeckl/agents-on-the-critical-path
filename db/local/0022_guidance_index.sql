IF SCHEMA_ID(N'retrieval') IS NULL
    EXEC(N'CREATE SCHEMA retrieval');
GO

IF OBJECT_ID(N'retrieval.segment', N'U') IS NULL
BEGIN
    CREATE TABLE retrieval.segment (
        segment_id nvarchar(36) NOT NULL CONSTRAINT PK_retrieval_segment PRIMARY KEY,
        source nvarchar(255) NOT NULL,
        source_id nvarchar(255) NOT NULL,
        source_version nvarchar(255) NOT NULL,
        ordinal int NOT NULL,
        organisational_unit nvarchar(255) NOT NULL,
        data_class int NOT NULL CONSTRAINT CK_retrieval_data_class CHECK (data_class BETWEEN 1 AND 4),
        restrictions nvarchar(max) NOT NULL
            CONSTRAINT CK_retrieval_restrictions CHECK (ISJSON(restrictions, ARRAY) = 1),
        title nvarchar(2000) NOT NULL,
        text nvarchar(2000) NOT NULL,
        embedding vector(384) NOT NULL,
        embedding_model nvarchar(255) NOT NULL,
        indexed_at datetimeoffset(7) NOT NULL
            CONSTRAINT DF_retrieval_indexed_at DEFAULT SYSUTCDATETIME()
    );
    CREATE INDEX IX_retrieval_segment_source_id ON retrieval.segment(source_id);
END
GO

GRANT SELECT, INSERT, UPDATE, DELETE ON OBJECT::retrieval.segment TO [tool-gateway];
