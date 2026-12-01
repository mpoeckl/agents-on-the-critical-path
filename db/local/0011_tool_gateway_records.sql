GRANT SELECT (case_id, decision_type, organisational_unit, correlation_id)
    ON OBJECT::ops.[case] TO [tool-gateway];
GRANT SELECT (run_id) ON OBJECT::ops.run_outcome TO [tool-gateway];
GO
