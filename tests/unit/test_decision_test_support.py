from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from typing import Any

from tests.integration.decision_test_support import UnitServiceValidator, seed_hello_record


class _Cursor:
    def __init__(self) -> None:
        self.parameters: tuple[object, ...] = ()

    def execute(self, query: str, *parameters: object) -> _Cursor:
        self.parameters = parameters
        return self


class _Connection:
    def __init__(self) -> None:
        self.executed = _Cursor()
        self.committed = False

    def cursor(self) -> _Cursor:
        return self.executed

    def commit(self) -> None:
        self.committed = True


def test_seed_hello_record_builds_fields_and_can_omit_as_of() -> None:
    connection = _Connection()
    seed_hello_record(
        lambda: connection,  # type: ignore[arg-type]
        "sample-record:test",
        options=(("OPT-1", 6),),
        as_of_age_seconds=None,
        reporters=("partner-017",),
        data_class=2,
        restrictions=("restricted",),
    )

    fields: dict[str, Any] = json.loads(connection.executed.parameters[4])
    assert connection.committed
    assert fields == {
        "plannedEffort": 5,
        "reporters": ["partner-017"],
        "options": [{"optionId": "OPT-1", "effortHours": 6}],
    }


def test_seed_hello_record_sets_as_of_age_and_unit_validator_uses_token() -> None:
    connection = _Connection()
    before = datetime.now(UTC)
    seed_hello_record(lambda: connection, "sample-record:test")  # type: ignore[arg-type]
    after = datetime.now(UTC)

    fields: dict[str, Any] = json.loads(connection.executed.parameters[4])
    as_of = datetime.fromisoformat(fields["asOf"])
    assert before - timedelta(seconds=86402) <= as_of <= after - timedelta(seconds=86398)
    assert UnitServiceValidator().validate("tool-gateway").unit == "tool-gateway"
