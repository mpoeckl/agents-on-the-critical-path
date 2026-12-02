INSERT INTO log.event_type_writer (event_type, unit)
SELECT v.event_type, N'evaluation-runner'
FROM (VALUES
    (N'model.called'),
    (N'model.changed'),
    (N'budget.exhausted'),
    (N'output.invalid'),
    (N'citations.failed')
) AS v(event_type)
WHERE NOT EXISTS (
    SELECT 1
    FROM log.event_type_writer AS w
    WHERE w.event_type = v.event_type AND w.unit = N'evaluation-runner'
);
GO
