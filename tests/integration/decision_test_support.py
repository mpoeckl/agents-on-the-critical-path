"""Shared decision protocol fixtures for integration tests."""

import json
from collections.abc import Callable, Iterable
from datetime import UTC, datetime, timedelta
from functools import lru_cache
from pathlib import Path

import mssql_python
from critical_path.agents.specifications import (
    AgentSpecification,
    load_agent_specifications,
    load_tool_manifests,
)
from critical_path.security.service_tokens import ServiceIdentity


@lru_cache(maxsize=1)
def agent_specifications() -> dict[tuple[str, int], AgentSpecification]:
    """Load released repository agent specifications once for integration tests."""
    root = Path(__file__).resolve().parents[2]
    manifests = load_tool_manifests(root / "config" / "tools" / "manifests.yaml")
    return load_agent_specifications(
        root / "config" / "agents",
        contracts_directory=root / "contracts" / "agents",
        manifests=manifests,
    )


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


class UnitServiceValidator:
    """Provide a fake service identity whose unit is the bearer token."""

    def validate(self, token: str) -> ServiceIdentity:
        return ServiceIdentity(token, "local", "service-test")


def seed_hello_record(
    sql_connections: Callable[[], mssql_python.Connection],
    object_id: str,
    *,
    unit: str = "unit-7",
    options: tuple[tuple[str, int], ...] = (("OPT-1", 6), ("OPT-2", 9), ("OPT-3", 12)),
    as_of_age_seconds: int | None = 86400,
    reporters: tuple[str, ...] = ("partner-017",),
    data_class: int = 1,
    restrictions: tuple[str, ...] = (),
) -> None:
    """Seed the hello-world reference record shape for integration tests."""
    fields: dict[str, object] = {
        "plannedEffort": 5,
        "reporters": list(reporters),
        "options": [
            {"optionId": option_id, "effortHours": effort_hours}
            for option_id, effort_hours in options
        ],
    }
    if as_of_age_seconds is not None:
        as_of = datetime.now(UTC) - timedelta(seconds=as_of_age_seconds)
        fields["asOf"] = as_of.isoformat()
    connection = sql_connections()
    connection.cursor().execute(
        "INSERT INTO sample.record (object_id, source_id, organisational_unit, data_class, "
        "restrictions, version, planned_effort, handoff_id, author, committed_at, fields) "
        "VALUES (?, 'sample-record', ?, ?, ?, 1, 5, NULL, 'seed', "
        "TODATETIMEOFFSET(SYSUTCDATETIME(), '+00:00'), ?)",
        object_id,
        unit,
        data_class,
        json.dumps(restrictions),
        json.dumps(fields),
    )
    connection.commit()


def seed_guidance_document(
    sql_connections: Callable[[], mssql_python.Connection],
    object_id: str,
    *,
    title: str,
    text: str,
    unit: str,
    data_class: int = 1,
    restrictions: tuple[str, ...] = (),
) -> None:
    """Seed an authoritative sample guidance document for section 4.6."""
    connection = sql_connections()
    try:
        connection.cursor().execute(
            "INSERT INTO sample.record (object_id, source_id, organisational_unit, data_class, "
            "restrictions, version, planned_effort, handoff_id, author, committed_at, fields) "
            "VALUES (?, 'sample-guidance', ?, ?, ?, 1, 0, NULL, 'seed', "
            "TODATETIMEOFFSET(SYSUTCDATETIME(), '+00:00'), ?)",
            object_id,
            unit,
            data_class,
            json.dumps(restrictions),
            json.dumps({"title": title, "text": text}),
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
