from datetime import UTC, datetime
from typing import Any

import pytest
from critical_path.connectors.types import Query, SourceRecord
from critical_path.core.errors import ContentFreeError
from critical_path.security.labels import DataClass, Label
from critical_path.security.scope import AccessScope
from tool_gateway.sample_tools import REGISTRY

SCOPE = AccessScope(frozenset({"unit-a"}), DataClass.DC2, frozenset({"restricted"}))
RECORD = SourceRecord(
    source_system="sample-record",
    source_id="sample-record:R-17",
    source_version="7",
    retrieved_at=datetime(2026, 1, 1, tzinfo=UTC),
    fields={
        "asOf": "2026-01-01T00:00:00Z",
        "options": [
            {"optionId": "OPT-1", "effortHours": 6},
            {"optionId": "OPT-2", "effortHours": 9},
        ],
    },
    label=Label(DataClass.DC2, frozenset({"unit-a", "restricted"})),
    organisational_unit="unit-a",
)


class Connector:
    def __init__(self, records: list[SourceRecord] | None = None) -> None:
        self.records = [RECORD] if records is None else records
        self.calls: list[tuple[Query, AccessScope]] = []

    def read(self, query: Query, scope: AccessScope) -> list[SourceRecord]:
        self.calls.append((query, scope))
        return self.records


@pytest.mark.parametrize("name", ["get_reference_record", "list_hello_options"])
def test_tools_use_trusted_scope_and_preserve_provenance(name: str) -> None:
    connector = Connector()
    answer = REGISTRY[name].execute(
        {"objectIds": [RECORD.source_id]},
        SCOPE,
        connector,  # type: ignore[arg-type]
    )
    result = answer.records
    assert connector.calls == [(Query(object_ids=(RECORD.source_id,)), SCOPE)]
    assert len(result) == (1 if name == "get_reference_record" else 2)
    for record in result:
        assert {k: v for k, v in record.items() if k != "fields"} == {
            "source": "sample-record",
            "sourceId": "sample-record:R-17",
            "sourceVersion": "7",
            "retrievedAt": "2026-01-01T00:00:00Z",
            "dataClass": "DC2",
            "restrictions": ["restricted", "unit-a"],
        }
    if name == "get_reference_record":
        assert result[0]["fields"] == RECORD.fields
    else:
        assert [record["fields"] for record in result] == RECORD.fields["options"]
    assert answer.sources == [{k: v for k, v in result[0].items() if k != "fields"}]


@pytest.mark.parametrize(
    "arguments",
    [
        {},
        {"objectIds": []},
        {"objectIds": ["x", "x"]},
        {"objectIds": [str(i) for i in range(11)]},
        {"objectIds": ["x"], "scope": {"clearance": "DC4"}},
        {"objectIds": ["x"], "url": "https://example.invalid"},
        {"objectIds": [3]},
    ],
)
def test_arguments_are_strict_before_connector_call(arguments: dict[str, Any]) -> None:
    connector = Connector()
    with pytest.raises(ContentFreeError) as error:
        REGISTRY["get_reference_record"].execute(arguments, SCOPE, connector)  # type: ignore[arg-type]
    assert error.value.code == "invalid-arguments"
    assert not connector.calls


def test_missing_or_unexpected_records_fail_closed() -> None:
    for records, code in (([], "not-found"), ([RECORD], "source-refused")):
        with pytest.raises(ContentFreeError) as error:
            REGISTRY["get_reference_record"].execute(
                {"objectIds": ["missing"]},
                SCOPE,
                Connector(records),  # type: ignore[arg-type]
            )
        assert error.value.code == code


def test_partial_results_are_sorted_and_option_ids_can_repeat() -> None:
    other = RECORD.model_copy(
        update={
            "source_id": "sample-record:R-18",
            "label": Label(DataClass.DC2, frozenset()),
            "fields": {
                "options": [
                    {"optionId": "OPT-2", "effortHours": 1.5},
                    {"optionId": "OPT-1", "effortHours": 4, "extra": "value"},
                ]
            },
        }
    )
    arguments = {"objectIds": [other.source_id, "missing", RECORD.source_id]}
    connector = Connector([other, RECORD])
    references = REGISTRY["get_reference_record"].execute(arguments, SCOPE, connector).records  # type: ignore[arg-type]
    assert [record["sourceId"] for record in references] == [RECORD.source_id, other.source_id]
    options = REGISTRY["list_hello_options"].execute(arguments, SCOPE, connector).records  # type: ignore[arg-type]
    assert [(item["sourceId"], item["fields"]["optionId"]) for item in options] == [
        (RECORD.source_id, "OPT-1"),
        (RECORD.source_id, "OPT-2"),
        (other.source_id, "OPT-1"),
        (other.source_id, "OPT-2"),
    ]
    assert options[2]["fields"] == {"optionId": "OPT-1", "effortHours": 4}


@pytest.mark.parametrize("mixed", [False, True])
def test_empty_catalogue_still_reports_consumed_source_labels(mixed: bool) -> None:
    empty = RECORD.model_copy(update={"source_id": "sample-record:R-18", "fields": {"options": []}})
    other = RECORD.model_copy(update={"label": Label(DataClass.DC1, frozenset({"unit-a"}))})
    source_records = [other, empty] if mixed else [empty]
    result = REGISTRY["list_hello_options"].execute(
        {"objectIds": [record.source_id for record in source_records]},
        SCOPE,
        Connector(source_records),  # type: ignore[arg-type]
    )
    assert [source["sourceId"] for source in result.sources] == [
        record.source_id for record in source_records
    ]
    assert result.sources[-1]["dataClass"] == "DC2"
    assert result.sources[-1]["restrictions"] == ["restricted", "unit-a"]
    assert len(result.records) == (2 if mixed else 0)
    assert all(record["sourceId"] != empty.source_id for record in result.records)
    assert all("fields" not in source for source in result.sources)


@pytest.mark.parametrize(
    "record",
    [
        RECORD.model_copy(update={"organisational_unit": "unit-b"}),
        RECORD.model_copy(update={"label": Label(DataClass.DC3, frozenset({"unit-a"}))}),
        RECORD.model_copy(update={"label": Label(DataClass.DC2, frozenset({"unit-a", "other"}))}),
    ],
)
def test_scope_is_checked_against_every_returned_record(record: SourceRecord) -> None:
    with pytest.raises(ContentFreeError) as error:
        REGISTRY["get_reference_record"].execute(
            {"objectIds": [record.source_id]},
            SCOPE,
            Connector([record]),  # type: ignore[arg-type]
        )
    assert error.value.code == "source-refused"


@pytest.mark.parametrize(
    "options",
    [
        None,
        [{"optionId": "", "effortHours": 6}],
        [{"effortHours": 6}],
        [{"optionId": "OPT-1"}],
        ["not-an-option"],
    ],
)
def test_bad_catalogue_fails_without_exposing_content(options: Any) -> None:
    record = RECORD.model_copy(update={"fields": {"options": options}})
    with pytest.raises(ContentFreeError) as error:
        REGISTRY["list_hello_options"].execute(
            {"objectIds": [record.source_id]},
            SCOPE,
            Connector([record]),  # type: ignore[arg-type]
        )
    assert error.value.code == "source-unavailable"


def test_unexpected_exception_and_oversized_results_are_content_free() -> None:
    class Broken(Connector):
        def read(self, query: Query, scope: AccessScope) -> list[SourceRecord]:
            raise RuntimeError("sensitive source content")

    large = RECORD.model_copy(update={"fields": {"value": "a" * 1048576}})
    for connector in (Broken(), Connector([large])):
        with pytest.raises(ContentFreeError) as error:
            REGISTRY["get_reference_record"].execute(
                {"objectIds": [RECORD.source_id]},
                SCOPE,
                connector,  # type: ignore[arg-type]
            )
        assert error.value.code == "source-unavailable"
        assert "sensitive" not in str(error.value)
