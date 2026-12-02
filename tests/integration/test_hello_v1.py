"""Run the hello-v1 rules-only evaluation, sections 15.7 and 15.8."""

import json
import os
from collections.abc import Callable
from pathlib import Path
from typing import Any
from uuid import uuid4

import mssql_python
import pytest
from critical_path.connectors import ConnectorClient
from critical_path.core.clock import SystemClock
from critical_path.models import create_embedding_model, load_model_roles, load_profiles
from evaluation_runner.gate import gate
from evaluation_runner.model import (
    Case,
    ConfigurationVersions,
    load_set,
    select_cases,
    with_repeats,
)
from evaluation_runner.runner import SeedResult, read_report, run_set, same_outcomes, write_report
from tool_gateway.retrieval import index_documents, remove_documents

from tests.integration.decision_test_support import seed_guidance_document, seed_hello_record
from tests.integration.model_trace import reset_run_label, set_run_label
from tests.model_double import Content, ScriptedModel, ToolCalls

pytestmark = pytest.mark.integration
ROOT = Path(__file__).resolve().parents[2]
SET_PATH = ROOT / "samples" / "hello-world" / "evaluation" / "hello-v1.yaml"
BASELINE_PATH = ROOT / "samples" / "hello-world" / "evaluation" / "hello-v1.rules-only.report.json"
SOURCE = "urn:evaluation-runner:hello-v1@1"
AGENT_SOURCE = "urn:evaluation-runner:hello-v1@1:hello-explorer@1"


def test_rules_only_report_matches_frozen_baseline(
    workflow_services: Callable[[str, Path | None], Any],
    sql_connections: Callable[[], mssql_python.Connection],
    decision_log_writers: dict[str, tuple[str, str]],
) -> None:
    evaluation_set = load_set(SET_PATH)
    services = workflow_services("evaluation-runner")
    seeded: list[str] = []

    def seed(case: Case, repeat: int) -> SeedResult:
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
        return SeedResult(object_ids, "unit-7")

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


def _queue_case_answers(model: ScriptedModel, case: Case, object_ids: dict[str, str]) -> None:
    guidance_id = object_ids["hello-guidance"]
    record_id = object_ids["record-1"]
    model.queue(
        ToolCalls([("search_guidance", {"text": "Guidance for option selection", "limit": 3})]),
        Content("ready"),
        Content(
            json.dumps(
                {
                    "kind": "nomination",
                    "candidates": [
                        {"optionId": option, "sources": [record_id, guidance_id]}
                        for option in ("OPT-1", "OPT-2", "OPT-3")
                    ],
                }
            )
        ),
        *(
            [Content(json.dumps({"kind": "nomination", "candidates": []}))]
            if case.expected["outcome"] == "no-supported-option"
            else []
        ),
        Content(
            json.dumps(
                {
                    "kind": "explanation",
                    "rationales": [
                        {
                            "optionId": option,
                            "text": "The applicable guidance supports this assessment.",
                            "citations": [guidance_id],
                        }
                        for option in ("OPT-1", "OPT-2", "OPT-3")
                    ],
                }
            )
        ),
    )


def test_z_scripted_model_trace_for_one_run(
    workflow_services: Callable[..., Any],
    sql_connections: Callable[[], mssql_python.Connection],
    tool_gateway_sql_connections: Callable[[], mssql_python.Connection],
    connector_client_for: Callable[[str], ConnectorClient],
    tmp_path: Path,
) -> None:
    evaluation_set = with_repeats(select_cases(load_set(SET_PATH), ["base-supported"]), 1)
    trace_path = tmp_path / "model-trace.jsonl"
    model = ScriptedModel()
    services = workflow_services(
        "evaluation-runner", ROOT / "config", model=model, trace_path=trace_path
    )
    connector = connector_client_for("tool-gateway")
    roles = load_model_roles(ROOT / "config/models", zone="local", environment="inner-loop")
    embedding_role = roles["embedding"]
    profile = load_profiles(ROOT / "config/models/profiles")[embedding_role.profile]
    guidance_ids: list[str] = []
    label_token = None

    def seed(case: Case, repeat: int) -> SeedResult:
        nonlocal label_token
        label_token = set_run_label(f"{case.id}#{repeat}")
        unit = f"evaluation-unit-{uuid4().hex}"
        object_ids: dict[str, str] = {}
        for record in case.input["records"]:
            object_id = f"evaluation-record:{uuid4().hex}"
            seed_hello_record(
                sql_connections,
                object_id,
                unit=unit,
                options=tuple(
                    (str(item["optionId"]), int(item["effortHours"])) for item in record["options"]
                ),
                as_of_age_seconds=record["asOfAgeSeconds"],
                reporters=tuple(record["reporters"]),
                data_class=int(record["dataClass"]),
                restrictions=tuple(record["restrictions"]),
            )
            object_ids[str(record["key"])] = object_id
        documents = []
        for document in case.input["guidance"]:
            object_id = f"evaluation-guidance:{uuid4().hex}"
            restrictions = tuple(document["restrictions"])
            seed_guidance_document(
                sql_connections,
                object_id,
                title=str(document["title"]),
                text=str(document["text"]),
                unit=unit,
                data_class=int(document["dataClass"]),
                restrictions=restrictions,
            )
            object_ids[str(document["key"])] = object_id
            guidance_ids.append(object_id)
            documents.append((object_id, unit, restrictions))
        with model.client() as http_client:
            embeddings = create_embedding_model(embedding_role, profile, http_client=http_client)
            indexed = index_documents(
                tool_gateway_sql_connections, connector, embeddings, documents, role=embedding_role
            )
        assert all(indexed.get(object_id) == "1" for object_id in guidance_ids)
        _queue_case_answers(model, case, object_ids)
        return SeedResult(object_ids, unit)

    def cleanup(case: Case, repeat: int) -> None:
        try:
            remove_documents(tool_gateway_sql_connections, guidance_ids)
        finally:
            if label_token is not None:
                reset_run_label(label_token)

    report = run_set(
        evaluation_set,
        configuration="hello-explorer@1",
        environment=services,
        seed=seed,
        cleanup=cleanup,
        clock=SystemClock(),
    )
    assert len(report.records) == 1
    entries = [json.loads(line) for line in trace_path.read_text(encoding="utf-8").splitlines()]
    chat_requests = [request for request in model.requests if "messages" in request]
    assert len(entries) == len(chat_requests) > 0
    for number, (entry, request) in enumerate(zip(entries, chat_requests, strict=True), 1):
        assert entry["run"] == "base-supported#1"
        assert entry["call"] == number
        assert entry["model"] == request["model"]
        assert entry["tools"] == [tool["function"]["name"] for tool in request.get("tools", [])]
        assert entry["response_format"] == (
            request.get("response_format", {}).get("json_schema") or {}
        ).get("name")
        assert entry["message_count"] == len(request["messages"])
        assert entry["last_message"] == {
            "role": request["messages"][-1]["role"],
            "content": request["messages"][-1].get("content"),
        }
        assert set(entry) == {
            "run",
            "call",
            "model",
            "tools",
            "response_format",
            "message_count",
            "last_message",
            "status",
            "finish_reason",
            "content",
            "tool_calls",
            "usage",
        }
        assert entry["status"] == 200
        assert entry["finish_reason"] is not None
        assert isinstance(entry["tool_calls"], list)
        assert entry["usage"] is not None


def test_agent_configuration_with_scripted_model(
    workflow_services: Callable[..., Any],
    sql_connections: Callable[[], mssql_python.Connection],
    tool_gateway_sql_connections: Callable[[], mssql_python.Connection],
    connector_client_for: Callable[[str], ConnectorClient],
    decision_log_writers: dict[str, tuple[str, str]],
) -> None:
    evaluation_set = load_set(SET_PATH)
    model = ScriptedModel()
    services = workflow_services("evaluation-runner", ROOT / "config", model=model)
    connector = connector_client_for("tool-gateway")
    model_roles = load_model_roles(ROOT / "config/models", zone="local", environment="inner-loop")
    embedding_role = model_roles["embedding"]
    profile = load_profiles(ROOT / "config/models/profiles")[embedding_role.profile]
    guidance_by_run: dict[tuple[str, int], list[str]] = {}
    tag = uuid4().hex

    def seed(case: Case, repeat: int) -> SeedResult:
        unit = f"evaluation-unit-{uuid4().hex}"
        object_ids: dict[str, str] = {}
        for record in case.input["records"]:
            object_id = f"evaluation-record:{case.id}:{repeat}:{uuid4().hex}"
            options = tuple(
                (str(item["optionId"]), int(item["effortHours"])) for item in record["options"]
            )
            seed_hello_record(
                sql_connections,
                object_id,
                unit=unit,
                options=options,
                as_of_age_seconds=record["asOfAgeSeconds"],
                reporters=tuple(record["reporters"]),
                data_class=int(record["dataClass"]),
                restrictions=tuple(record["restrictions"]),
            )
            object_ids[str(record["key"])] = object_id

        documents: list[tuple[str, str, tuple[str, ...]]] = []
        guidance_ids: list[str] = []
        for document in case.input["guidance"]:
            object_id = f"evaluation-guidance:{tag}:{case.id}:{repeat}:{uuid4().hex}"
            restrictions = tuple(document["restrictions"])
            seed_guidance_document(
                sql_connections,
                object_id,
                title=str(document["title"]),
                text=str(document["text"]),
                unit=unit,
                data_class=int(document["dataClass"]),
                restrictions=restrictions,
            )
            object_ids[str(document["key"])] = object_id
            documents.append((object_id, unit, restrictions))
            guidance_ids.append(object_id)

        guidance_by_run[(case.id, repeat)] = guidance_ids
        with model.client() as http_client:
            embeddings = create_embedding_model(embedding_role, profile, http_client=http_client)
            indexed = index_documents(
                tool_gateway_sql_connections,
                connector,
                embeddings,
                documents,
                role=embedding_role,
            )
        assert all(indexed.get(object_id) == "1" for object_id in guidance_ids)
        _queue_case_answers(model, case, object_ids)
        return SeedResult(object_ids, unit)

    def cleanup(case: Case, repeat: int) -> None:
        remove_documents(
            tool_gateway_sql_connections,
            guidance_by_run.pop((case.id, repeat), []),
        )

    report = run_set(
        evaluation_set,
        configuration="hello-explorer@1",
        environment=services,
        seed=seed,
        cleanup=cleanup,
        clock=SystemClock(),
    )
    assert len(report.planned_runs) == len(report.records) == 16
    assert all(record.status == "completed" for record in report.records)
    assert report.measure_values["decoys-cited"].value == 0
    assert report.gate_result.passed
    assert gate(report, baseline=read_report(BASELINE_PATH)).passed
    assert report.configuration_versions.agent == "hello-explorer@1"
    assert report.configuration_versions.prompt == "hello-explorer-v1"
    assert report.configuration_versions.model == "reasoning:test-model"

    connection = sql_connections()
    try:
        cursor = connection.cursor()
        cases = cursor.execute(
            "SELECT case_id FROM ops.case_trigger WHERE source = ?", AGENT_SOURCE
        ).fetchall()
        assert len(cases) == 16
        events = cursor.execute(
            "SELECT a.event_type, a.actor, t.principal_name FROM log.audit_record AS a "
            "JOIN sys.database_ledger_transactions AS t "
            "ON t.transaction_id = a.ledger_start_transaction_id "
            "WHERE a.case_id IN (SELECT case_id FROM ops.case_trigger WHERE source = ?) "
            "AND a.event_type IN ('case.opened', 'model.called', 'model.changed', 'run.completed')",
            AGENT_SOURCE,
        ).fetchall()
        assert sum(row[0] == "case.opened" for row in events) == 16
        assert sum(row[0] == "run.completed" for row in events) == 16
        assert sum(row[0] == "model.called" for row in events) >= 16
        assert sum(row[0] == "model.changed" for row in events) >= 16
        assert all(
            json.loads(row[1]) == {"type": "system", "ref": "evaluation-runner"}
            and row[2] == decision_log_writers["evaluation-runner"][0]
            for row in events
        )
        assert (
            cursor.execute(
                "SELECT COUNT(*) FROM log.audit_record WHERE case_id IN "
                "(SELECT case_id FROM ops.case_trigger WHERE source = ?) "
                "AND event_type = 'run.fallback'",
                AGENT_SOURCE,
            ).fetchone()[0]
            == 0
        )
        assert (
            cursor.execute(
                "SELECT COUNT(*) FROM ops.action_request WHERE run_id IN "
                "(SELECT run_id FROM ops.run WHERE case_id IN "
                "(SELECT case_id FROM ops.case_trigger WHERE source = ?))",
                AGENT_SOURCE,
            ).fetchone()[0]
            == 0
        )
        assert (
            cursor.execute(
                "SELECT COUNT(*) FROM ops.handoff WHERE decision_id IN "
                "(SELECT decision_id FROM ops.decision WHERE case_id IN "
                "(SELECT case_id FROM ops.case_trigger WHERE source = ?))",
                AGENT_SOURCE,
            ).fetchone()[0]
            == 0
        )
        assert (
            cursor.execute(
                "SELECT COUNT(*) FROM ops.approval WHERE decision_id IN "
                "(SELECT decision_id FROM ops.decision WHERE case_id IN "
                "(SELECT case_id FROM ops.case_trigger WHERE source = ?))",
                AGENT_SOURCE,
            ).fetchone()[0]
            == 0
        )
        states = cursor.execute(
            "SELECT state FROM ops.decision WHERE case_id IN "
            "(SELECT case_id FROM ops.case_trigger WHERE source = ?)",
            AGENT_SOURCE,
        ).fetchall()
        assert len(states) == 16
        assert {row[0] for row in states} <= {"AwaitingDecision", "Escalated"}
        assert (
            cursor.execute(
                "SELECT COUNT(*) FROM retrieval.segment WHERE source_id LIKE ?",
                f"evaluation-guidance:{tag}:%",
            ).fetchone()[0]
            == 0
        )
    finally:
        connection.close()
