INSERT INTO log.event_type_writer (event_type, unit)
SELECT source.event_type, source.unit
FROM (VALUES
    (N'budget.exhausted', N'workflow-host')
) AS source(event_type, unit)
WHERE NOT EXISTS (
    SELECT 1 FROM log.event_type_writer AS target
    WHERE target.event_type = source.event_type AND target.unit = source.unit
);
GO
