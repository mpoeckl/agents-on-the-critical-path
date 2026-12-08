"""Cloud intake screening and extraction under sections 4.11 and 15.6."""

import json
from collections.abc import Callable
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from critical_path.agents import cloud_intake
from critical_path.agents.cloud_intake import IntakeSettings, intake_next_message
from critical_path.agents.screening import ScreeningResult, StubScreening
from critical_path.agents.specifications import ToolManifests, load_agent_specifications
from critical_path.core.clock import ManualClock, utc_timestamp
from critical_path.core.ids import IdPrefix, new_id
from critical_path.exchange.catalogue import load_message_types
from critical_path.models import (
    ModelCallError,
    create_chat_model,
    load_model_roles,
    load_profiles,
)
from critical_path.telemetry import logging as telemetry_logging
from opentelemetry._logs import SeverityNumber
from opentelemetry.sdk._logs import LoggerProvider
from opentelemetry.sdk._logs.export import InMemoryLogRecordExporter, SimpleLogRecordProcessor

from tests.model_double import Content, Refusal, ScriptedModel, Status, Stopped, Truncated

ROOT = Path(__file__).resolve().parents[3]
PARTNER = "partner-test"
MESSAGE_ID = new_id(IdPrefix.MESSAGE)
RECEIVED_AT = datetime(2026, 12, 1, 12, 30, tzinfo=UTC)
MESSAGE = {
    "type": "sample-report",
    "references": ["record-1"],
    "text": "The untrusted partner message.",
}
VALID_OUTPUT = {"references": ["record-1"], "note": "A neutral note."}


class _Cursor:
    def __init__(self, database: "_Database") -> None:
        self.database = database
        self.row: tuple[Any, ...] | None = None

    def execute(self, query: str, *parameters: object) -> "_Cursor":
        self.database.queries.append(query)
        if "UPDATE message SET lease_holder" in query:
            if self.database.claimed or self.database.status != "received":
                self.row = None
            else:
                self.database.claimed = True
                self.database.attempts += 1
                self.database.lease_holder = str(parameters[4])
                self.row = (
                    MESSAGE_ID,
                    PARTNER,
                    json.dumps(MESSAGE),
                    self.database.attempts,
                    RECEIVED_AT,
                )
        elif "SET status = N'forwarded'" in query:
            self.database.status = "forwarded"
            self.database.candidate_message_id = str(parameters[0])
            self.database.lease_holder = None
        elif "SET status = N'held'" in query or (
            "SET status = ?, lease_holder" in query and parameters[0] == "held"
        ):
            self.database.status = "held"
            self.database.lease_holder = None
        elif "SET status = COALESCE" in query:
            self.database.status = str(parameters[0] or self.database.status)
            self.database.next_attempt_at = str(parameters[2])
            self.database.lease_holder = None
        return self

    def fetchone(self) -> tuple[Any, ...] | None:
        row, self.row = self.row, None
        return row

    def close(self) -> None:
        self.database.cursor_closes += 1


class _Connection:
    def __init__(self, database: "_Database") -> None:
        self.database = database

    def cursor(self) -> _Cursor:
        return _Cursor(self.database)

    def commit(self) -> None:
        self.database.commits += 1

    def rollback(self) -> None:
        self.database.rollbacks += 1

    def close(self) -> None:
        self.database.closes += 1


class _Database:
    def __init__(self) -> None:
        self.status = "received"
        self.attempts = 0
        self.claimed = False
        self.lease_holder: str | None = None
        self.candidate_message_id: str | None = None
        self.next_attempt_at: str | None = None
        self.commits = 0
        self.rollbacks = 0
        self.closes = 0
        self.cursor_closes = 0
        self.queries: list[str] = []

    def connect(self) -> _Connection:
        return _Connection(self)


class _Writer:
    def __init__(self) -> None:
        self.records: list[Any] = []

    def append(self, cursor: Any, record: Any) -> Any:
        self.records.append(record)
        return record


class _Screening:
    def __init__(
        self,
        result: ScreeningResult | Exception,
        before_screen: Callable[[], int] | None = None,
    ) -> None:
        self.result = result
        self.before_screen = before_screen
        self.calls: list[str] = []
        self.request_counts: list[int] = []

    def screen(self, text: str) -> ScreeningResult:
        self.calls.append(text)
        if self.before_screen is not None:
            self.request_counts.append(self.before_screen())
        if isinstance(self.result, Exception):
            raise self.result
        return self.result


@pytest.fixture
def intake_dependencies(monkeypatch: pytest.MonkeyPatch) -> Any:
    roles = load_model_roles(ROOT / "config" / "models", zone="cloud", environment="inner-loop")
    profiles = load_profiles(ROOT / "config" / "models" / "profiles")
    specifications = load_agent_specifications(
        ROOT / "config" / "agents",
        contracts_directory=ROOT / "contracts" / "agents",
        manifests=ToolManifests({}, {}),
        profiles=profiles,
        roles=roles,
        zone="cloud",
    )
    scripted_model = ScriptedModel()
    http_client = scripted_model.client()
    model = create_chat_model(
        roles["extraction"], profiles[roles["extraction"].profile], http_client=http_client
    )
    catalogue = load_message_types(
        ROOT / "config" / "exchange" / "message-types.yaml", ROOT / "contracts"
    )
    settings = IntakeSettings(
        specifications[("hello-intake", 1)],
        model,
        roles["extraction"],
        StubScreening(),
        catalogue,
    )
    evidence_content: list[tuple[str, object]] = []
    monkeypatch.setattr(
        cloud_intake.evidence,
        "put",
        lambda cursor, *, content, kind, **kwargs: (
            evidence_content.append((kind, content)) or f"sha256:{len(evidence_content):064x}"
        ),
    )
    enqueue_calls: list[dict[str, Any]] = []

    def enqueue(cursor: Any, **kwargs: Any) -> Any:
        enqueue_calls.append(kwargs)
        return SimpleNamespace(
            envelope={"id": new_id(IdPrefix.MESSAGE), "type": kwargs["message_type"]}
        )

    monkeypatch.setattr(cloud_intake, "enqueue", enqueue)
    yield SimpleNamespace(
        settings=settings,
        model=scripted_model,
        http_client=http_client,
        database=_Database(),
        writer=_Writer(),
        clock=ManualClock(RECEIVED_AT),
        evidence=evidence_content,
        enqueue=enqueue_calls,
    )
    http_client.close()


def _process(
    dependencies: Any,
    *,
    screening: _Screening | None = None,
) -> tuple[str | None, _Database, _Writer]:
    if screening is not None:
        dependencies.settings = replace(dependencies.settings, screening=screening)
    result = intake_next_message(
        connection_factory=dependencies.database.connect,
        writer=dependencies.writer,
        settings=dependencies.settings,
        clock=dependencies.clock,
        holder="intake-test",
        partner=PARTNER,
    )
    return result, dependencies.database, dependencies.writer


def _content(value: object) -> Content:
    return Content(json.dumps(value))


def test_screens_before_model_and_passes_message_only_as_delimited_data(
    intake_dependencies: Any,
) -> None:
    screening = _Screening(
        ScreeningResult(False, "passed"),
        lambda: len(intake_dependencies.model.requests),
    )
    intake_dependencies.settings = replace(intake_dependencies.settings, screening=screening)
    intake_dependencies.model.queue(_content(VALID_OUTPUT))
    result, database, _ = _process(intake_dependencies)

    assert result == "forwarded"
    assert len(screening.calls) == 1
    assert screening.request_counts == [0]
    request = intake_dependencies.model.requests[0]
    assert "tools" not in request
    assert [message["role"] for message in request["messages"]] == ["system", "user"]
    assert MESSAGE["text"] not in request["messages"][0]["content"]
    assert "<data>" in request["messages"][1]["content"]
    assert MESSAGE["text"] in request["messages"][1]["content"]
    assert database.commits >= 3


@pytest.mark.parametrize(
    "invalid",
    [
        {"references": ["outside"], "note": "Neutral"},
        {"references": ["record-1"], "note": "Neutral", "sender": PARTNER},
        {"references": [], "note": "Neutral"},
        {"references": ["record-1"] * 11, "note": "Neutral"},
        {"references": ["record-1"], "note": "x" * 2001},
    ],
)
def test_invalid_output_is_repaired_once(
    intake_dependencies: Any,
    invalid: dict[str, Any],
) -> None:
    intake_dependencies.model.queue(_content(invalid), _content(VALID_OUTPUT))

    result, _, _ = _process(intake_dependencies)

    assert result == "forwarded"
    assert len(intake_dependencies.model.requests) == 2
    repair_data = intake_dependencies.model.requests[1]["messages"][1]["content"]
    assert "failureCode" in repair_data
    assert "output-invalid" in repair_data


def test_second_invalid_output_holds_message(intake_dependencies: Any) -> None:
    invalid = _content({"references": ["outside"], "note": "Neutral"})
    intake_dependencies.model.queue(invalid, invalid)

    result, database, writer = _process(intake_dependencies)

    assert result == "held"
    assert database.status == "held"
    assert len(intake_dependencies.model.requests) == 2
    assert any(record.event_type == "output.invalid" for record in writer.records)


def test_candidate_sender_and_time_are_taken_from_the_stored_message(
    intake_dependencies: Any,
) -> None:
    intake_dependencies.model.queue(_content({"references": ["record-1"], "note": "Neutral"}))

    result, database, _ = _process(intake_dependencies)

    assert result == "forwarded"
    candidate = intake_dependencies.enqueue[0]["data"]
    assert candidate["sender"] == PARTNER
    assert candidate["reportedAt"] == utc_timestamp(RECEIVED_AT)
    assert database.candidate_message_id is not None


def test_detected_screening_holds_without_model_call(
    intake_dependencies: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    exporter = InMemoryLogRecordExporter()
    provider = LoggerProvider(shutdown_on_exit=False)
    provider.add_log_record_processor(SimpleLogRecordProcessor(exporter))
    monkeypatch.setattr(telemetry_logging._logs, "get_logger", provider.get_logger)
    try:
        result, database, writer = _process(
            intake_dependencies,
            screening=_Screening(ScreeningResult(True, "attack-detected")),
        )

        assert result == "held"
        assert database.status == "held"
        assert not intake_dependencies.model.requests
        assert [record.event_type for record in writer.records] == [
            "screening.completed",
            "injection.detected",
        ]
        records = exporter.get_finished_logs()
        assert len(records) == 1
        assert records[0].log_record.body == "cp.event"
        assert records[0].log_record.severity_number == SeverityNumber.WARN
        assert dict(records[0].log_record.attributes or {}) == {
            "cp.event_type": "injection.detected",
            "cp.outcome": "attack-detected",
        }
    finally:
        provider.shutdown()


def test_unavailable_screening_waits_without_model_call(intake_dependencies: Any) -> None:
    from critical_path.core.errors import ContentFreeError

    result, database, writer = _process(
        intake_dependencies,
        screening=_Screening(ContentFreeError("screening-unavailable")),
    )

    assert result == "waiting"
    assert database.status == "received"
    assert database.next_attempt_at is not None
    assert not intake_dependencies.model.requests
    assert not writer.records


@pytest.mark.parametrize(
    ("answer", "expected"),
    [
        (Refusal(), "held"),
        (Truncated(), "held"),
        (Status(400), "held"),
        (Stopped(), "waiting"),
    ],
)
def test_model_response_outcomes_hold_or_wait(
    intake_dependencies: Any,
    answer: object,
    expected: str,
) -> None:
    intake_dependencies.model.queue(answer)

    result, database, writer = _process(intake_dependencies)

    assert result == expected
    assert database.status == ("received" if expected == "waiting" else "held")
    assert any(record.event_type == "model.called" for record in writer.records)


def test_exhausted_token_budget_holds_message(intake_dependencies: Any) -> None:
    intake_dependencies.model.queue(_content(VALID_OUTPUT))
    intake_dependencies.settings = replace(
        intake_dependencies.settings,
        specification=replace(
            intake_dependencies.settings.specification,
            budgets=replace(intake_dependencies.settings.specification.budgets, tokens=1),
        ),
    )

    result, database, writer = _process(intake_dependencies)

    assert result == "held"
    assert database.status == "held"
    assert any(record.event_type == "budget.exhausted" for record in writer.records)


def test_model_timeout_waits(intake_dependencies: Any) -> None:
    class _TimedOut:
        def complete(self, *args: Any, **kwargs: Any) -> Any:
            raise ModelCallError("model-timeout")

    intake_dependencies.settings = replace(intake_dependencies.settings, model=_TimedOut())

    result, database, _ = _process(intake_dependencies)

    assert result == "waiting"
    assert database.status == "received"
