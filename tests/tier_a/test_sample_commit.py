"""Tests for the content-free Tier A sample committer."""

from __future__ import annotations

import json
from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest

from tests.tier_a import sample_commit

DECISION_ID = "dec-0123456789ABCDEFGHJKMNPQRS"
HANDOFF_ID = "ho-0123456789ABCDEFGHJKMNPQRS"
RUN_ID = "t1a2b3c"


class FakeCursor:
    def __init__(self, fields: Mapping[str, Any] | None = None) -> None:
        self.fields = dict(fields or {})
        self.row: tuple[Any, ...] | None = None

    def execute(self, statement: str, *parameters: Any) -> FakeCursor:
        if statement.startswith("SELECT fields"):
            self.row = (json.dumps(self.fields),) if self.fields else None
        elif statement.startswith("SELECT TOP (1) 1"):
            self.row = None
        elif statement.startswith("SELECT version"):
            self.row = (1, json.dumps(self.fields), "sample-record", "sample", 1, "[]", 5)
        elif statement.startswith("SELECT CONVERT"):
            self.row = ("2026-01-01T00:00:00+00:00",)
        else:
            self.row = None
        return self

    def fetchone(self) -> tuple[Any, ...] | None:
        return self.row

    def close(self) -> None:
        pass


class FakeConnection:
    autocommit = False

    def __init__(self, fields: Mapping[str, Any] | None = None) -> None:
        self.cursor_value = FakeCursor(fields)
        self.committed = False
        self.rolled_back = False
        self.closed = False

    def cursor(self) -> FakeCursor:
        return self.cursor_value

    def commit(self) -> None:
        self.committed = True

    def rollback(self) -> None:
        self.rolled_back = True

    def close(self) -> None:
        self.closed = True


class FakeResponse:
    status = 200

    def __init__(self, payload: Mapping[str, Any]) -> None:
        self.payload = json.dumps(payload).encode()

    def __enter__(self) -> FakeResponse:
        return self

    def __exit__(self, *_args: object) -> None:
        return None

    def read(self) -> bytes:
        return self.payload


def _environment(tmp_path: Path) -> dict[str, str]:
    password = tmp_path / "password"
    password.write_text("test-password")
    token = tmp_path / "token"
    token.write_text("test-token")
    ca = tmp_path / "ca.crt"
    ca.write_text("test-ca")
    return {
        "DEPLOYMENT_ENVIRONMENT": "tier-a",
        "SAMPLE_COMMIT_RUN": RUN_ID,
        "SAMPLE_COMMIT_SERVER": "sql.local-data.svc,1433",
        "SAMPLE_COMMIT_LOGIN": "tier-a-committer",
        "SAMPLE_COMMIT_PASSWORD_FILE": str(password),
        "SAMPLE_COMMIT_TOKEN_FILE": str(token),
        "SAMPLE_COMMIT_DECISION_ID": DECISION_ID,
        "SAMPLE_COMMIT_HANDOFF_ID": HANDOFF_ID,
        "DECISION_SERVICE_URL": "https://decision-service.decision-service.svc:8443/api/v1",
        "TIER_A_CA_FILE": str(ca),
    }


def _handoff(**changes: Any) -> dict[str, Any]:
    return {
        "decisionId": DECISION_ID,
        "handoffId": HANDOFF_ID,
        "change": [
            {
                "object": "sample-record:R-17",
                "field": name,
                "value": value,
                "source": "synthetic",
            }
            for name, value in (changes or {"plannedEffort": 6}).items()
        ],
    }


def test_prepare_commits_the_readme_fields_and_uses_a_non_autocommit_connection(
    tmp_path: Path,
) -> None:
    environment = _environment(tmp_path)
    connection = FakeConnection({"plannedEffort": 5})
    result = sample_commit.run(
        "prepare", environment=environment, connection_factory=lambda *_args, **_kwargs: connection
    )
    assert result["outcome"] == "prepared"
    assert connection.committed
    assert connection.closed


def test_prepare_is_unchanged_when_the_documented_fields_match(tmp_path: Path) -> None:
    environment = _environment(tmp_path)
    expected = sample_commit._prepared_fields()
    connection = FakeConnection({"plannedEffort": 5, **expected})
    result = sample_commit.run(
        "prepare", environment=environment, connection_factory=lambda *_args, **_kwargs: connection
    )
    assert result["outcome"] == "unchanged"
    assert not connection.committed


def test_prepared_record_is_confirmed_at_the_start_of_the_current_day() -> None:
    fields = sample_commit._prepared_fields()
    confirmed = datetime.fromisoformat(fields["asOf"])
    now = datetime.now(UTC)
    assert confirmed.utcoffset() == timedelta(0)
    assert (confirmed.hour, confirmed.minute, confirmed.second) == (0, 0, 0)
    # hello-limits assesses a sample record confirmed at most 30 days earlier.
    assert timedelta(0) <= now - confirmed < timedelta(days=1, minutes=5)


def test_prepare_refreshes_a_record_confirmed_on_an_earlier_day(tmp_path: Path) -> None:
    environment = _environment(tmp_path)
    expected = sample_commit._prepared_fields()
    connection = FakeConnection(
        {"plannedEffort": 5, **expected, "asOf": "2026-01-01T00:00:00+00:00"}
    )
    result = sample_commit.run(
        "prepare", environment=environment, connection_factory=lambda *_args, **_kwargs: connection
    )
    assert result["outcome"] == "prepared"
    assert connection.committed


def test_commit_reads_handoff_and_never_prints_its_values(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    marker = "handoff-field-value-must-not-be-printed"
    handoff = _handoff(summary=marker)
    environment = _environment(tmp_path)
    connection = FakeConnection({"plannedEffort": 5})
    with (
        patch.object(sample_commit.ssl, "create_default_context", return_value=object()),
        patch.object(sample_commit, "_connect", return_value=connection),
        patch.object(
            sample_commit,
            "_commit_function",
            return_value=lambda *_args, **_kwargs: "private-ref",
        ),
    ):
        result = sample_commit.run(
            "commit",
            environment=environment,
            opener=lambda *_args, **_kwargs: FakeResponse(handoff),
        )
    output = json.dumps(result)
    assert result["outcome"] == "committed"
    assert marker not in output
    assert "private-ref" not in output
    assert "plannedEffort" not in output


@pytest.mark.parametrize(
    ("mode", "environment", "code"),
    [
        ("prepare", {"DEPLOYMENT_ENVIRONMENT": "production"}, "environment"),
        ("commit", {"DEPLOYMENT_ENVIRONMENT": "tier-a"}, "arguments"),
    ],
)
def test_environment_and_identifier_gates(
    mode: str, environment: Mapping[str, str], code: str
) -> None:
    result = sample_commit.run(mode, environment=environment)
    assert result["outcome"] == "failed"
    assert result["code"] == code


def test_commit_rejects_malformed_identifiers_before_request(tmp_path: Path) -> None:
    environment = _environment(tmp_path)
    environment["SAMPLE_COMMIT_DECISION_ID"] = "not-a-decision"
    result = sample_commit.run(
        "commit",
        environment=environment,
        opener=lambda *_args, **_kwargs: pytest.fail("HTTP request was not expected"),
    )
    assert result["code"] == "arguments"


def test_commit_rejects_mismatched_and_withheld_handoffs(tmp_path: Path) -> None:
    environment = _environment(tmp_path)
    mismatch = _handoff()
    mismatch["handoffId"] = "ho-1123456789ABCDEFGHJKMNPQRS"
    with patch.object(sample_commit.ssl, "create_default_context", return_value=object()):
        result = sample_commit.run(
            "commit",
            environment=environment,
            opener=lambda *_args, **_kwargs: FakeResponse(mismatch),
        )
    assert result["code"] == "handoff-mismatch"

    withheld = _handoff()
    withheld["change"] = [
        {"object": "sample-record:R-17", "field": "plannedEffort", "withheld": True}
    ]
    with patch.object(sample_commit.ssl, "create_default_context", return_value=object()):
        result = sample_commit.run(
            "commit",
            environment=environment,
            opener=lambda *_args, **_kwargs: FakeResponse(withheld),
        )
    assert result["code"] == "handoff-withheld"


def test_http_failure_does_not_expose_transport_errors(tmp_path: Path) -> None:
    environment = _environment(tmp_path)

    def fail(*_args: Any, **_kwargs: Any) -> None:
        raise OSError("sensitive database or HTTP details")

    with patch.object(sample_commit.ssl, "create_default_context", return_value=object()):
        result = sample_commit.run("commit", environment=environment, opener=fail)
    assert result["code"] == "handoff-unavailable"
    assert "sensitive" not in json.dumps(result)


def test_main_prints_one_json_result_line(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("DEPLOYMENT_ENVIRONMENT", "not-tier-a")
    assert sample_commit.main(["prepare"]) == 1
    output = capsys.readouterr().out
    assert output.count("\n") == 1
    assert json.loads(output)["code"] == "environment"
