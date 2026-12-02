GRANT SELECT (case_id, source, message_id) ON OBJECT::ops.case_trigger TO [workflow-host];
GRANT SELECT (case_id, source, message_id) ON OBJECT::ops.case_trigger TO [evaluation-runner];
GRANT SELECT (started_at) ON OBJECT::ops.run TO [workflow-host];
GRANT SELECT (started_at) ON OBJECT::ops.run TO [evaluation-runner];
GO
