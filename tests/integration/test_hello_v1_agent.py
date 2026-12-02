"""On-demand hello-v1 agent evaluation using the pinned inner-loop model."""

import os
from collections.abc import Callable
from http.client import HTTPConnection
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit
from uuid import uuid4

import mssql_python
import pytest
from critical_path.core.clock import SystemClock
from critical_path.models import create_embedding_model, load_model_roles, load_profiles
from evaluation_runner.gate import gate
from evaluation_runner.model import Case, load_set, select_cases, with_repeats
from evaluation_runner.runner import SeedResult, read_report, run_set, write_report
from tool_gateway.retrieval import index_documents, remove_documents

from tests.integration.decision_test_support import seed_guidance_document, seed_hello_record
from tests.integration.model_trace import reset_run_label, set_run_label
from tests.integration.workflow_test_support import WorkflowServices

pytestmark = pytest.mark.model
ROOT = Path(__file__).resolve().parents[2]
SET_PATH = ROOT / "samples/hello-world/evaluation/hello-v1.yaml"
BASELINE_PATH = ROOT / "samples/hello-world/evaluation/hello-v1.rules-only.report.json"


@pytest.fixture(scope="module", autouse=True)
def inner_loop_model_available(inner_loop_settings: dict[str, str]) -> None:
    endpoint = os.environ.get("INNER_LOOP_MODEL_ENDPOINT", "http://127.0.0.1:11434/v1")
    parts = urlsplit(endpoint)
    available = False
    if parts.scheme == "http" and parts.hostname in {"127.0.0.1", "localhost"}:
        connection = HTTPConnection(parts.hostname, parts.port, timeout=2)
        try:
            connection.request("GET", f"{parts.path.rstrip('/')}/models")
            available = connection.getresponse().status == 200
        except (OSError, TimeoutError):
            pass
        finally:
            connection.close()
    if not available:
        if os.environ.get("MODEL_REQUIRED") == "1":
            pytest.fail("The required inner-loop model endpoint is unavailable.")
        pytest.skip("The inner-loop model endpoint is unavailable.")


def test_agent_configuration_with_inner_loop_model(
    workflow_services: Callable[..., WorkflowServices],
    sql_connections: Callable[[], mssql_python.Connection],
    tool_gateway_sql_connections: Callable[[], mssql_python.Connection],
    connector_client_for: Callable[[str], Any],
    tmp_path: Path,
) -> None:
    evaluation_set = load_set(SET_PATH)
    diagnostic = False
    if "EVALUATION_CASES" in os.environ:
        evaluation_set = select_cases(evaluation_set, os.environ["EVALUATION_CASES"].split(","))
        diagnostic = True
    if "EVALUATION_REPEATS" in os.environ:
        evaluation_set = with_repeats(evaluation_set, int(os.environ["EVALUATION_REPEATS"]))
        diagnostic = True
    report_directory = Path(os.environ.get("EVALUATION_REPORT_DIRECTORY", str(tmp_path)))
    trace_file = os.environ.get("EVALUATION_TRACE_FILE")
    services = workflow_services(
        "evaluation-runner",
        ROOT / "config",
        model="inner-loop",
        trace_path=Path(trace_file) if trace_file else None,
    )
    connector = connector_client_for("tool-gateway")
    model_roles = load_model_roles(ROOT / "config/models", zone="local", environment="inner-loop")
    embedding_role = model_roles["embedding"]
    profile = load_profiles(ROOT / "config/models/profiles")[embedding_role.profile]
    embeddings = create_embedding_model(embedding_role, profile)
    run_guidance: dict[tuple[str, int], list[str]] = {}
    labels = {}

    def seed(case: Case, repeat: int) -> SeedResult:
        labels[(case.id, repeat)] = set_run_label(f"{case.id}#{repeat}")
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
        for document in case.input.get("guidance", []):
            object_id = f"evaluation-guidance:{case.id}:{repeat}:{uuid4().hex}"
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

        run_guidance[(case.id, repeat)] = guidance_ids
        indexed = index_documents(
            tool_gateway_sql_connections,
            connector,
            embeddings,
            documents,
            role=embedding_role,
        )
        assert all(indexed.get(object_id) == "1" for object_id in guidance_ids)
        return SeedResult(object_ids, unit)

    def cleanup(case: Case, repeat: int) -> None:
        try:
            remove_documents(tool_gateway_sql_connections, run_guidance.pop((case.id, repeat), []))
        finally:
            reset_run_label(labels.pop((case.id, repeat)))

    try:
        report = run_set(
            evaluation_set,
            configuration="hello-explorer@3",
            environment=services,
            seed=seed,
            cleanup=cleanup,
            clock=SystemClock(),
        )
    finally:
        embeddings.close()
    report_directory.mkdir(parents=True, exist_ok=True)
    report_path = report_directory / (
        "hello-v1.hello-explorer.diagnostic.json"
        if diagnostic
        else "hello-v1.hello-explorer.report.json"
    )
    write_report(report, report_path)

    if diagnostic:
        assert len(report.records) == len(report.planned_runs)
        return
    baseline = read_report(BASELINE_PATH)
    assert gate(report, baseline=baseline).passed
