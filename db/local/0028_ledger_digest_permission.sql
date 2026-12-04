IF EXISTS (
    SELECT 1 FROM sys.fn_builtin_permissions(DEFAULT)
    WHERE class_desc = N'DATABASE' AND permission_name = N'GENERATE LEDGER DIGEST'
)
    EXEC(N'GRANT GENERATE LEDGER DIGEST TO [log-verifier]');
GO
