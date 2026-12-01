"""Run the hello-v1 rules-only evaluation, sections 15.7 and 15.8."""

import json
import os
from collections.abc import Callable
from pathlib import Path
from typing import Any
from uuid import uuid4

import mssql_python
import pytest
from critical_path.core.clock import SystemClock
from evaluation_runner.model import Case, ConfigurationVersions, load_set
from evaluation_runner.runner import read_report, run_set, same_outcomes, write_report

from tests.integration.decision_test_support import seed_hello_record

pytestmark = pytest.mark.integration
ROOT = Path(__file__).resolve().parents[2]
SET_PATH = ROOT / "samples" / "hello-world" / "evaluation" / "hello-v1.yaml"
BASELINE_PATH = ROOT / "samples" / "hello-world" / "evaluation" / "hello-v1.rules-only.report.json"
SOURCE = "urn:evaluation-runner:hello-v1@1"


def test_rules_only_report_matches_frozen_baseline(
    workflow_services: Callable[[str, Path | None], Any],
    sql_connections: Callable[[], mssql_python.Connection],
    decision_log_writers: dict[str, tuple[str, str]],
) -> None:
    evaluation_set = load_set(SET_PATH)
    services = workflow_services("evaluation-runner")
    seeded: list[str] = []

    def seed(case: Case, repeat: int) -> dict[str, str]:
        object_ids: dict[str, str] = {}
        for record in case.input["records"]:
            object_id = f"evaluation:{case.id}:{repeat}:{uuid4().hex}"
            options = tuple(
                (str(item["optionId"]), int(item["effortHours"])) for item in record["options"]
            )
            seed_hello_record(
                sql_connections,
                object_id,
                unit=record["organisationalUnit"],
                options=options,
                as_of_age_seconds=record["asOfAgeSeconds"],
                reporters=tuple(record["reporters"]),
                data_class=record["dataClass"],
                restrictions=tuple(record["restrictions"]),
            )
            object_ids[record["key"]] = object_id
            seeded.append(object_id)
        return object_ids

    report = run_set(
        evaluation_set,
        configuration="rules-only",
        environment=services,
        seed=seed,
        clock=SystemClock(),
    )

    assert len(report.planned_runs) == 16
    assert len(report.records) == len(report.planned_runs)
    assert len(seeded) == len(set(seeded)) == 16
    assert report.configuration_versions == ConfigurationVersions(
        decision_type="hello-decision@1",
        workflow="hello-request@1",
        rule_sets={"hello-limits": "1.2.0"},
    )
    cases = {case.id: case for case in evaluation_set.cases}
    for record in report.records:
        expected = cases[record.case].expected
        assert record.status == "completed"
        assert record.correct
        assert record.outcome["code"] == expected["outcome"]
        ranked = [option for option in record.outcome["options"] if option["rank"] == 1]
        if expected["firstRanked"] is None:
            assert not ranked
        else:
            assert [option["optionId"] for option in ranked] == [expected["firstRanked"]]
    assert report.gate_result.passed

    connection = sql_connections()
    try:
        cursor = connection.cursor()
        rows = cursor.execute(
            "SELECT i.status, i.message, c.correlation_id, c.state, d.state, o.outcome "
            "FROM ops.inbox_entry AS i "
            "JOIN ops.case_trigger AS t ON t.source = i.source AND t.message_id = i.message_id "
            "JOIN ops.[case] AS c ON c.case_id = t.case_id "
            "JOIN ops.run AS r ON r.case_id = c.case_id "
            "JOIN ops.run_outcome AS o ON o.run_id = r.run_id "
            "LEFT JOIN ops.decision AS d ON d.case_id = c.case_id "
            "WHERE i.source = ?",
            SOURCE,
        ).fetchall()
        assert len(rows) == 16
        assert all(row[0] == "applied" for row in rows)
        for row in rows:
            envelope = json.loads(row[1])
            assert envelope["specversion"] == "1.0"
            assert envelope["id"].startswith("msg-")
            assert envelope["type"] == "org.example.exchange.candidate-event.v1"
            assert envelope["source"] == "urn:zone:local:evaluation-runner"
            assert envelope["datacontenttype"] == "application/json"
            assert envelope["dataschema"] == "urn:schema:candidate-event:1"
            assert envelope["correlationid"] == row[2]
            assert isinstance(envelope["data"], dict)
        assert (
            cursor.execute(
                "SELECT COUNT(*) FROM ops.inbox_entry WHERE source = ? AND status = 'received'",
                SOURCE,
            ).fetchone()[0]
            == 0
        )
        assert all(row[3] == "Escalated" for row in rows if row[5] == "no-supported-option")
        assert all(row[4] == "Escalated" for row in rows if row[5] == "no-supported-option")
        assert all(row[4] == "AwaitingDecision" for row in rows if row[5] == "proposal")

        assert (
            cursor.execute(
                "SELECT COUNT(*) FROM ops.action_request AS a WHERE a.run_id IN "
                "(SELECT r.run_id FROM ops.run AS r WHERE r.case_id IN "
                "(SELECT case_id FROM ops.case_trigger WHERE source = ?))",
                SOURCE,
            ).fetchone()[0]
            == 0
        )
        assert (
            cursor.execute(
                "SELECT COUNT(*) FROM ops.handoff AS h WHERE h.decision_id IN "
                "(SELECT d.decision_id FROM ops.decision AS d WHERE d.case_id IN "
                "(SELECT case_id FROM ops.case_trigger WHERE source = ?))",
                SOURCE,
            ).fetchone()[0]
            == 0
        )
        assert (
            cursor.execute(
                "SELECT COUNT(*) FROM ops.approval AS a WHERE a.decision_id IN "
                "(SELECT d.decision_id FROM ops.decision AS d WHERE d.case_id IN "
                "(SELECT case_id FROM ops.case_trigger WHERE source = ?))",
                SOURCE,
            ).fetchone()[0]
            == 0
        )

        events = cursor.execute(
            "SELECT event_type, source FROM ops.decision_event WHERE case_id IN "
            "(SELECT case_id FROM ops.case_trigger WHERE source = ?) "
            "AND event_type IN ('case.opened', 'run.completed')",
            SOURCE,
        ).fetchall()
        assert len(events) == 16
        assert {row[0] for row in events} == {"case.opened"}
        assert all(row[1] == "urn:evaluation-runner" for row in events)

        principals = cursor.execute(
            "SELECT a.event_type, t.principal_name FROM log.audit_record AS a "
            "JOIN sys.database_ledger_transactions AS t "
            "ON t.transaction_id = a.ledger_start_transaction_id "
            "WHERE a.case_id IN "
            "(SELECT case_id FROM ops.case_trigger WHERE source = ?) "
            "AND a.event_type IN ('case.opened', 'run.completed')",
            SOURCE,
        ).fetchall()
        assert len(principals) == 32
        assert all(row[1] == decision_log_writers["evaluation-runner"][0] for row in principals)
    finally:
        connection.close()

    if os.environ.get("FREEZE_BASELINE") == "1":
        write_report(report, BASELINE_PATH)
    baseline = read_report(BASELINE_PATH)
    assert same_outcomes(report, baseline)
