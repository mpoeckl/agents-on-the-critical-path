IF OBJECT_ID(N'ops.config_release', N'U') IS NULL
BEGIN
    CREATE TABLE ops.config_release (
        kind nvarchar(20) NOT NULL,
        identifier nvarchar(255) COLLATE Latin1_General_100_BIN2 NOT NULL,
        version nvarchar(64) COLLATE Latin1_General_100_BIN2 NOT NULL,
        applies_to nvarchar(20) NOT NULL,
        content_hash nvarchar(71) NOT NULL,
        released_at datetimeoffset(7) NOT NULL,
        CONSTRAINT PK_ops_config_release PRIMARY KEY (kind, identifier, version),
        CONSTRAINT CK_ops_config_release_kind CHECK (
            kind IN (N'decision-type', N'rule-set', N'workflow')
        ),
        CONSTRAINT CK_ops_config_release_applies_to CHECK (
            applies_to IN (N'new-proposals', N'open-decisions')
        ),
        CONSTRAINT CK_ops_config_release_hash CHECK (
            LEN(content_hash) = 71 AND LEFT(content_hash, 7) = N'sha256:'
            AND SUBSTRING(content_hash, 8, 64) COLLATE Latin1_General_100_BIN2
                NOT LIKE N'%[^0-9a-f]%'
        )
    );
END
GO

GRANT SELECT, INSERT ON OBJECT::ops.config_release TO [decision-service];
GO
