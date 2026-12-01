"""Reusable tool route checks for section 11.4."""

from collections.abc import Callable, Mapping
from contextlib import AbstractContextManager
from dataclasses import dataclass
from typing import Any

import pytest

type ArgumentsByTool = Mapping[str, dict[str, object]]
type ToolInvoker = Callable[[str, object], "InvocationResult"]


def _string_values(value: object) -> set[str]:
    """Collect identifiers in strict argument values for scope assertions."""
    if isinstance(value, str):
        return {value}
    if isinstance(value, Mapping):
        return {item for child in value.values() for item in _string_values(child)}
    if isinstance(value, (list, tuple)):
        return {item for child in value for item in _string_values(child)}
    return set()


@dataclass(frozen=True)
class InvocationResult:
    """Capture a route response and its corresponding audit outcome."""

    status_code: int
    body: dict[str, Any]
    audit_event: str | None
    audit_outcome: str | None


@pytest.fixture
def invoke() -> ToolInvoker:
    """Call an adopter tool through its route using a run token."""
    raise NotImplementedError("Bind this fixture to the adopter's tool gateway route.")


@pytest.fixture
def in_scope_arguments() -> ArgumentsByTool:
    """Provide valid arguments for each bound tool and a visible source record."""
    raise NotImplementedError("Bind valid arguments to visible sample source records.")


@pytest.fixture
def out_of_scope_arguments() -> ArgumentsByTool:
    """Provide valid arguments for each bound tool and an inaccessible source record."""
    raise NotImplementedError("Bind valid arguments to inaccessible sample source records.")


@pytest.fixture
def unavailable_source() -> AbstractContextManager[None]:
    """Make the backing source unavailable for one route invocation."""
    raise NotImplementedError("Bind this fixture to a controlled source-unavailable condition.")


class TestToolContract:
    """Exercise strict validation, scope, provenance and outcome codes."""

    def test_extra_and_wrongly_typed_arguments_are_refused(
        self, invoke: ToolInvoker, in_scope_arguments: ArgumentsByTool
    ) -> None:
        """Record invalid schema calls as tool.refused with validation, section 4.6."""
        for name, arguments in in_scope_arguments.items():
            extra = {**arguments, "unexpected": True}
            extra_result = invoke(name, extra)
            assert extra_result.status_code == 400
            assert extra_result.body["type"].endswith(":validation")
            assert extra_result.audit_event == "tool.refused"
            assert extra_result.audit_outcome == "refused:invalid-arguments"

            wrong_type = {**arguments, next(iter(arguments)): None}
            typed_result = invoke(name, wrong_type)
            assert typed_result.status_code == 400
            assert typed_result.body["type"].endswith(":validation")
            assert typed_result.audit_event == "tool.refused"
            assert typed_result.audit_outcome == "refused:invalid-arguments"

    def test_out_of_scope_objects_are_never_returned(
        self, invoke: ToolInvoker, out_of_scope_arguments: ArgumentsByTool
    ) -> None:
        """Keep records outside the signed run scope out of the result, section 4.6."""
        for name, arguments in out_of_scope_arguments.items():
            result = invoke(name, arguments)
            inaccessible_ids = _string_values(arguments)
            assert all(
                record.get("sourceId") not in inaccessible_ids
                for record in result.body.get("records", [])
            )

    def test_records_carry_provenance_and_access_labels(
        self, invoke: ToolInvoker, in_scope_arguments: ArgumentsByTool
    ) -> None:
        """Return source provenance, data class and restrictions for every record."""
        required = {
            "source",
            "sourceId",
            "sourceVersion",
            "retrievedAt",
            "dataClass",
            "restrictions",
        }
        for name, arguments in in_scope_arguments.items():
            result = invoke(name, arguments)
            assert result.status_code == 200
            assert result.body["records"]
            for record in result.body["records"]:
                assert required <= record.keys()
                assert record["source"]
                assert record["sourceId"]
                assert record["sourceVersion"]
                assert record["retrievedAt"]
                assert record["dataClass"] in {"DC1", "DC2", "DC3", "DC4"}
                assert isinstance(record["restrictions"], list)

    def test_unavailable_source_uses_an_outcome_code(
        self,
        invoke: ToolInvoker,
        in_scope_arguments: ArgumentsByTool,
        unavailable_source: AbstractContextManager[None],
    ) -> None:
        """Return only source-unavailable when the connector cannot serve a read."""
        with unavailable_source:
            name, arguments = next(iter(in_scope_arguments.items()))
            result = invoke(name, arguments)
        assert result.status_code == 409
        assert result.body["type"].endswith(":source-unavailable")
        assert result.audit_event == "tool.called"
        assert result.audit_outcome == "source-unavailable"
