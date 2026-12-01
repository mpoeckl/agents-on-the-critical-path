IF SCHEMA_ID(N'sample') IS NULL
    EXEC(N'CREATE SCHEMA sample');
GO

IF OBJECT_ID(N'sample.record', N'U') IS NULL
BEGIN
    CREATE TABLE sample.record (
        object_id nvarchar(255) NOT NULL CONSTRAINT PK_sample_record PRIMARY KEY,
        source_id nvarchar(255) NOT NULL,
        organisational_unit nvarchar(255) NOT NULL,
        data_class tinyint NOT NULL,
        restrictions nvarchar(max) NOT NULL,
        version bigint NOT NULL,
        planned_effort int NOT NULL,
        handoff_id nvarchar(255) NULL,
        author nvarchar(255) NOT NULL,
        committed_at datetimeoffset(7) NOT NULL,
        fields nvarchar(max) NOT NULL,
        CONSTRAINT CK_sample_record_class CHECK (data_class BETWEEN 1 AND 4),
        CONSTRAINT CK_sample_record_restrictions CHECK (ISJSON(restrictions, ARRAY) = 1),
        CONSTRAINT CK_sample_record_version CHECK (version > 0),
        CONSTRAINT CK_sample_record_fields CHECK (ISJSON(fields, OBJECT) = 1)
    );
END
GO

IF OBJECT_ID(N'sample.change', N'U') IS NULL
BEGIN
    CREATE TABLE sample.change (
        position bigint IDENTITY(1, 1) NOT NULL CONSTRAINT PK_sample_change PRIMARY KEY,
        commit_ref nvarchar(255) NOT NULL,
        object_id nvarchar(255) NOT NULL,
        source_id nvarchar(255) NOT NULL,
        organisational_unit nvarchar(255) NOT NULL,
        data_class tinyint NOT NULL,
        restrictions nvarchar(max) NOT NULL,
        handoff_id nvarchar(255) NULL,
        committed_at datetimeoffset(7) NOT NULL,
        author nvarchar(255) NOT NULL,
        changed_fields nvarchar(max) NOT NULL,
        version_before bigint NOT NULL,
        version_after bigint NOT NULL,
        CONSTRAINT FK_sample_change_record FOREIGN KEY (object_id) REFERENCES sample.record (object_id),
        CONSTRAINT CK_sample_change_class CHECK (data_class BETWEEN 1 AND 4),
        CONSTRAINT CK_sample_change_restrictions CHECK (ISJSON(restrictions, ARRAY) = 1),
        CONSTRAINT CK_sample_change_fields CHECK (ISJSON(changed_fields, OBJECT) = 1),
        CONSTRAINT CK_sample_change_version CHECK (
            version_before >= 0 AND version_after = version_before + 1
        )
    );
END
GO

IF NOT EXISTS (
    SELECT 1 FROM sys.indexes
    WHERE object_id = OBJECT_ID(N'sample.change') AND name = N'UX_sample_change_commit_object'
)
    CREATE UNIQUE INDEX UX_sample_change_commit_object ON sample.change (commit_ref, object_id);
GO

IF NOT EXISTS (
    SELECT 1 FROM sys.indexes
    WHERE object_id = OBJECT_ID(N'sample.change') AND name = N'IX_sample_change_handoff'
)
    CREATE INDEX IX_sample_change_handoff ON sample.change (handoff_id);
GO

IF NOT EXISTS (
    SELECT 1 FROM sys.indexes
    WHERE object_id = OBJECT_ID(N'sample.change') AND name = N'IX_sample_change_object_time'
)
    CREATE INDEX IX_sample_change_object_time ON sample.change (object_id, committed_at);
GO

IF DATABASE_PRINCIPAL_ID(N'connector-host') IS NULL
    CREATE ROLE [connector-host];
GO

GRANT SELECT ON OBJECT::sample.record TO [connector-host];
GRANT SELECT ON OBJECT::sample.change TO [connector-host];
DENY INSERT, UPDATE, DELETE ON SCHEMA::sample TO [connector-host];
GO

IF DATABASE_PRINCIPAL_ID(N'sample-committer') IS NULL
    CREATE ROLE [sample-committer];
GO

GRANT SELECT ON OBJECT::sample.record TO [sample-committer];
GRANT SELECT ON OBJECT::sample.change TO [sample-committer];
GRANT UPDATE (version, fields, planned_effort, handoff_id, author, committed_at)
    ON OBJECT::sample.record TO [sample-committer];
GRANT INSERT ON OBJECT::sample.change TO [sample-committer];
GO

INSERT INTO sample.record (
    object_id, source_id, organisational_unit, data_class, restrictions, version,
    planned_effort, handoff_id, author, committed_at, fields
)
SELECT seed.object_id, N'sample-record', N'sample', 1, N'[]', 1,
       seed.planned_effort, NULL, N'sample-seed',
       CONVERT(datetimeoffset(7), N'2026-01-01T00:00:00+00:00'), seed.fields
FROM (VALUES
    (N'sample-record:R-17', 5, N'{"plannedEffort":5}'),
    (N'sample-record:R-18', 8, N'{"plannedEffort":8}')
) AS seed(object_id, planned_effort, fields)
WHERE NOT EXISTS (SELECT 1 FROM sample.record AS r WHERE r.object_id = seed.object_id);
GO
