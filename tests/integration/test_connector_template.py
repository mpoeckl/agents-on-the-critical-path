"""Run the reusable connector checks against the sample source (section 11.6)."""

import importlib.util
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any
from uuid import uuid4

import mssql_python
import pytest
from connector_host.sample import SqlReadConnector  # type: ignore[import-untyped]
from critical_path.connectors import (
    ChangedField,
    CommittedChange,
    FeedPosition,
    MatchRule,
    ObjectVersion,
    Query,
)
from critical_path.security.labels import DataClass
from critical_path.security.scope import AccessScope

pytestmark = pytest.mark.integration
path = Path(__file__).resolve().parents[2] / "templates/connector/test_connector.py"
spec = importlib.util.spec_from_file_location("connector_template_tests", path)
assert spec is not None and spec.loader is not None
template = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = template
spec.loader.exec_module(template)


@pytest.fixture
def connector(
    connector_host_sql_connections: Callable[[], mssql_python.Connection],
) -> SqlReadConnector:
    """Provide the real sample connector (section 11.6)."""
    return SqlReadConnector(connector_host_sql_connections)


@pytest.fixture
def commit(
    sample_connector_scenario: dict[str, Any],
    connector_host_sql_connections: Callable[[], mssql_python.Connection],
) -> Any:
    """Bind the template to real sample records and read-only credentials (section 11.6)."""
    scenario = sample_connector_scenario
    visible, other = scenario["visible"], scenario["other"]
    expected = CommittedChange(
        commitRef=scenario["expected_ref"],
        committedAt=scenario["times"][scenario["expected_ref"]],
        author=scenario["author"],
        changedFields=(
            ChangedField(object=visible, field="plannedEffort", value=7),
            ChangedField(object=other, field="plannedEffort", value=9),
        ),
        versionsBefore=(
            ObjectVersion(object=visible, version="1"),
            ObjectVersion(object=other, version="1"),
        ),
        versionsAfter=(
            ObjectVersion(object=visible, version="2"),
            ObjectVersion(object=other, version="2"),
        ),
        referenceField=scenario["handoff"],
    )
    intervening = CommittedChange(
        commitRef=scenario["intervening_ref"],
        committedAt=scenario["times"][scenario["intervening_ref"]],
        author=scenario["other_author"],
        changedFields=(ChangedField(object=visible, field="plannedEffort", value=11),),
        versionsBefore=(ObjectVersion(object=visible, version="2"),),
        versionsAfter=(ObjectVersion(object=visible, version="3"),),
    )

    statements = (
        (
            "INSERT INTO sample.record (object_id, source_id, organisational_unit, data_class, "
            "restrictions, version, planned_effort, handoff_id, author, committed_at, fields) "
            "VALUES (?, 'sample-record', 'sample', 1, '[]', 1, 5, NULL, 'test', "
            "TODATETIMEOFFSET(SYSUTCDATETIME(), '+00:00'), '{\"plannedEffort\":5}')",
            (f"permission-test:{uuid4().hex}",),
        ),
        (
            "INSERT INTO sample.change (commit_ref, object_id, source_id, organisational_unit, "
            "data_class, restrictions, handoff_id, committed_at, author, changed_fields, "
            "version_before, version_after) VALUES (?, ?, 'sample-record', 'sample', 1, '[]', "
            "NULL, TODATETIMEOFFSET(SYSUTCDATETIME(), '+00:00'), 'test', "
            "'{\"plannedEffort\":6}', 1, 2)",
            (f"permission-test:{uuid4().hex}", visible),
        ),
        ("UPDATE sample.record SET object_id = object_id WHERE 1 = 0", ()),
        ("DELETE FROM sample.record WHERE 1 = 0", ()),
        ("UPDATE sample.change SET object_id = object_id WHERE 1 = 0", ()),
        ("DELETE FROM sample.change WHERE 1 = 0", ()),
    )

    def write_attempt(operation: str, parameters: tuple[str, ...]) -> Callable[[], None]:
        def attempt() -> None:
            connection = connector_host_sql_connections()
            try:
                connection.cursor().execute(operation, *parameters)
            finally:
                connection.rollback()

        return attempt

    return template.ConnectorContract(
        query=Query(object_ids=(visible, other, scenario["hidden"])),
        scope=AccessScope(frozenset({"sample"}), DataClass.DC1, frozenset()),
        visible_source_id=visible,
        hidden_source_id=scenario["hidden"],
        since=FeedPosition(value=scenario["since"]),
        handoff_match=MatchRule.by_reference(scenario["handoff"]),
        window_match=MatchRule.by_window((visible,), scenario["start"], scenario["end"]),
        expected=expected,
        intervening=intervening,
        expected_version="2",
        write_attempts=tuple(write_attempt(sql, parameters) for sql, parameters in statements),
        refusal_exceptions=(mssql_python.Error,),
    )


class TestSampleConnectorContract(template.ConnectorContractTests):  # type: ignore[name-defined,misc]
    """Apply the reusable source-owner checks to the sample connector."""
