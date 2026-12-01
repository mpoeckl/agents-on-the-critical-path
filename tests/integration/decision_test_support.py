"""Shared decision protocol fixtures for integration tests."""

import json
from collections.abc import Callable, Iterable

import mssql_python
from critical_path.security.service_tokens import ServiceIdentity


class ConnectorServiceValidator:
    """Provide the local identity required by the sample connector."""

    def validate(self, token: str) -> ServiceIdentity:
        return ServiceIdentity("decision-service", "local", "connector-test")


def record_run_label(
    tool_gateway_connections: Callable[[], mssql_python.Connection],
    run_id: str,
    *,
    data_class: str = "DC1",
    restrictions: Iterable[str] = (),
) -> None:
    """Record a tool result label under the tool gateway identity (section 4.13)."""
    connection = tool_gateway_connections()
    try:
        connection.cursor().execute(
            "INSERT INTO ops.run_input_label (run_id, data_class, restrictions) VALUES (?, ?, ?)",
            run_id,
            data_class,
            json.dumps(list(restrictions)),
        )
        connection.commit()
    finally:
        connection.close()


def seed_protocol_record(
    sql_connections: Callable[[], mssql_python.Connection], object_id: str
) -> None:
    """Create the table-backed record required by a protocol hand-off."""
    connection = sql_connections()
    connection.cursor().execute(
        "INSERT INTO sample.record (object_id, source_id, organisational_unit, data_class, "
        "restrictions, version, planned_effort, handoff_id, author, committed_at, fields) "
        "VALUES (?, 'sample-record', 'unit-7', 1, '[]', 1, 5, NULL, 'seed', "
        "TODATETIMEOFFSET(SYSUTCDATETIME(), '+00:00'), '{\"plannedEffort\":5}')",
        object_id,
    )
    connection.commit()
