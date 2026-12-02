"""Focused tests for the connector contracts and client."""

import json
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import patch

import httpx
import pytest
from critical_path.connectors import (
    ChangeBatch,
    ChangedField,
    CommittedChange,
    ConnectorClient,
    FeedPosition,
    MatchRule,
    ObjectVersion,
    Query,
    ReferenceCheck,
    SourceChange,
    SourceRecord,
)
from critical_path.core.errors import ContentFreeError
from critical_path.security.labels import DC1, Label
from critical_path.security.scope import AccessScope
from jsonschema import Draft202012Validator
from pydantic import ValidationError
from referencing import Registry, Resource

NOW = datetime(2026, 1, 1, tzinfo=UTC)


def test_contract_round_trip_and_multiple_objects() -> None:
    change = CommittedChange(
        commit_ref="commit-1",
        committed_at=NOW,
        author="user-1",
        changed_fields=(
            ChangedField(object="one", field="amount", value=1),
            ChangedField(object="two", field="amount", value=None),
        ),
        versions_before=(ObjectVersion(object="one", version="1"),),
        versions_after=(ObjectVersion(object="one", version="2"),),
    )
    contract = change.to_contract()
    schema = json.loads(Path("contracts/decision/committed-change.schema.json").read_text())
    common = json.loads(Path("contracts/common.schema.json").read_text())
    registry = Registry().with_resource("urn:schema:common:1", Resource.from_contents(common))
    Draft202012Validator(schema, registry=registry).validate(contract)
    assert "referenceField" not in contract
    assert contract["changedFields"][1]["value"] is None  # type: ignore[index]
    assert contract["committedAt"] == "2026-01-01T00:00:00Z"
    assert len(contract["changedFields"]) == 2  # type: ignore[arg-type]
    assert CommittedChange.from_contract(contract) == change
    with pytest.raises(ValueError):
        CommittedChange.from_contract({**contract, "object_id": "one"})
    with pytest.raises(ValueError):
        CommittedChange.from_contract({**contract, "committedAt": "2026-01-01T01:00:00+01:00"})
    with pytest.raises(ValidationError):
        change.author = "other"


def test_matches_and_versioned_changes() -> None:
    assert MatchRule.by_reference("handoff").handoff_id == "handoff"
    rule = MatchRule.by_window(("one", "two"), NOW, NOW + timedelta(hours=1), "user")
    assert rule.objects == ("one", "two")
    with pytest.raises(ValidationError):
        MatchRule(handoff_id="handoff", objects=("one",))
    with pytest.raises(ValidationError):
        MatchRule.by_window(("one",), NOW, NOW - timedelta(seconds=1))
    with pytest.raises(ValidationError):
        MatchRule.model_validate({"handoff_id": "h", "values": {"amount": 1}})
    change = SourceChange(
        source_system="sample",
        organisational_unit="unit",
        object_id="one",
        version_before="1",
        version_after="2",
        committed_at=NOW,
        label=Label(DC1, frozenset({"restricted"})),
        reference_field="handoff",
    )
    batch = ChangeBatch(changes=(change,), position=FeedPosition(value="2"))
    assert ChangeBatch.model_validate_json(batch.model_dump_json()) == batch
    payload = json.loads(batch.model_dump_json())["changes"][0]
    assert payload["label"] == {"data_class": 1, "restrictions": ["restricted"]}
    assert payload["reference_field"] == "handoff"
    for field in ("source_system", "organisational_unit"):
        invalid = change.model_dump()
        invalid[field] = ""
        with pytest.raises(ValidationError):
            SourceChange.model_validate(invalid)
        del invalid[field]
        with pytest.raises(ValidationError):
            SourceChange.model_validate(invalid)
    with pytest.raises(ValidationError):
        Query(object_ids=("",))


def test_client_uses_projected_token_and_typed_payloads(tmp_path: Path) -> None:
    token_file = tmp_path / "token"
    token_file.write_text("first", encoding="utf-8")
    scope = AccessScope(frozenset({"unit"}), DC1, frozenset())
    record = SourceRecord(
        source_system="sample",
        source_id="one",
        source_version="1",
        retrieved_at=NOW,
        fields={"amount": 3},
        label=Label(DC1, frozenset({"unit"})),
        organisational_unit="unit",
    )
    reference = ReferenceCheck(
        objectId="one",
        exists=True,
        version="1",
        organisationalUnit="unit",
        senderPermitted=True,
    )
    seen: list[tuple[str, str, dict[str, object]]] = []

    def handle(request: httpx.Request) -> httpx.Response:
        seen.append(
            (request.url.path, request.headers["authorization"], json.loads(request.content))
        )
        if request.url.path.endswith("/read"):
            return httpx.Response(200, json=[record.model_dump(mode="json")])
        if request.url.path.endswith("/changes"):
            return httpx.Response(200, json={"changes": [], "position": {"value": "0"}})
        if request.url.path.endswith("/validate"):
            return httpx.Response(200, json=[reference.model_dump(mode="json", by_alias=True)])
        return httpx.Response(200, json=[])

    with httpx.Client(transport=httpx.MockTransport(handle)) as transport:
        client = ConnectorClient("https://connector", token_file, client=transport)
        assert client.read(Query(object_ids=("one",)), scope) == [record]
        token_file.write_text("second", encoding="utf-8")
        assert client.changes(FeedPosition(value="0")).position.value == "0"
        assert client.validate(["one"], "alice") == [reference]
        assert client.read_back(MatchRule.by_reference("h")) == []
        client.close()
        assert not transport.is_closed
    assert [entry[0] for entry in seen] == [
        "/internal/v1/connectors/read",
        "/internal/v1/connectors/changes",
        "/internal/v1/connectors/validate",
        "/internal/v1/connectors/read-back",
    ]
    assert seen[0][1] == "Bearer " + "first"
    assert seen[1][1] == "Bearer " + "second"
    assert seen[0][2]["scope"]["organisational_units"] == ["unit"]  # type: ignore[index]
    assert seen[2][2] == {"objectIds": ["one"], "sender": "alice"}


def test_client_configures_cluster_ca(tmp_path: Path) -> None:
    ca_path = tmp_path / "ca.crt"
    with patch("critical_path.connectors.client.httpx.Client") as factory:
        client = ConnectorClient("https://connector", tmp_path / "token", ca_path=ca_path)
        factory.assert_called_once_with(
            verify=str(ca_path), timeout=5, follow_redirects=False, trust_env=False
        )
        client.close()

    with patch("critical_path.connectors.client.httpx.Client") as factory:
        client = ConnectorClient("https://connector", tmp_path / "token")
        factory.assert_called_once_with(
            verify=True, timeout=5, follow_redirects=False, trust_env=False
        )
        client.close()


@pytest.mark.parametrize(
    ("status", "code"),
    [(401, "source-refused"), (403, "source-refused"), (500, "source-unavailable")],
)
def test_client_refusals_are_content_free(tmp_path: Path, status: int, code: str) -> None:
    token_file = tmp_path / "token"
    token_file.write_text("token", encoding="utf-8")
    transport = httpx.MockTransport(lambda request: httpx.Response(status, text="private content"))
    with httpx.Client(transport=transport) as http_client:
        client = ConnectorClient("https://connector", token_file, client=http_client)
        with pytest.raises(ContentFreeError) as error:
            client.read_back(MatchRule.by_reference("private"))
    assert error.value.code == code
    assert "private" not in str(error.value)


def test_client_invalid_transport_and_response(tmp_path: Path) -> None:
    token_file = tmp_path / "token"
    token_file.write_text("token", encoding="utf-8")
    with pytest.raises(ValueError):
        ConnectorClient("http://connector", token_file)
    with httpx.Client(
        transport=httpx.MockTransport(lambda request: httpx.Response(200, text="secret"))
    ) as http_client:
        client = ConnectorClient("https://connector", token_file, client=http_client)
        with pytest.raises(ContentFreeError) as error:
            client.read_back(MatchRule.by_reference("h"))
    assert error.value.code == "source-unavailable"

    def fail(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("private content", request=request)

    with httpx.Client(transport=httpx.MockTransport(fail)) as http_client:
        client = ConnectorClient("https://connector", token_file, client=http_client)
        with pytest.raises(ContentFreeError) as error:
            client.read_back(MatchRule.by_reference("private"))
    assert error.value.code == "source-unavailable"
    assert "private" not in str(error.value)


class _Chunks(httpx.SyncByteStream):
    def __init__(self, chunks: list[bytes]) -> None:
        self.chunks = chunks
        self.closed = False

    def __iter__(self):
        yield from self.chunks

    def close(self) -> None:
        self.closed = True


def test_bounded_client_streams_and_closes_at_byte_limit(tmp_path: Path) -> None:
    token_file = tmp_path / "token"
    token_file.write_text("token")
    stream = _Chunks([b"[", b" " * 8, b"private", b"]"])

    def handle(request: httpx.Request) -> httpx.Response:
        assert request.headers["accept-encoding"] == "identity"
        assert request.extensions["timeout"]["read"] <= 1
        return httpx.Response(200, stream=stream)

    with httpx.Client(transport=httpx.MockTransport(handle)) as transport:
        client = ConnectorClient("https://connector", token_file, client=transport).with_limits(
            max_response_bytes=10, deadline=time.monotonic() + 1
        )
        with pytest.raises(ContentFreeError) as error:
            client.read_back(MatchRule.by_reference("private"))
    assert error.value.code == "source-unavailable"
    assert "private" not in str(error.value)
    assert stream.closed


@pytest.mark.parametrize(
    "headers",
    [
        {"content-encoding": "gzip"},
        {"content-encoding": "identity, gzip"},
        {"content-length": "11"},
        {"content-length": "invalid"},
    ],
)
def test_bounded_client_rejects_encoding_and_length_before_read(
    tmp_path: Path, headers: dict[str, str]
) -> None:
    token_file = tmp_path / "token"
    token_file.write_text("token")
    stream = _Chunks([b"[]"])
    with httpx.Client(
        transport=httpx.MockTransport(
            lambda request: httpx.Response(200, headers=headers, stream=stream)
        )
    ) as transport:
        client = ConnectorClient("https://connector", token_file, client=transport).with_limits(
            max_response_bytes=10, deadline=time.monotonic() + 1
        )
        with pytest.raises(ContentFreeError) as error:
            client.read_back(MatchRule.by_reference("h"))
    assert error.value.code == "source-unavailable"
    assert stream.closed


def test_bounded_client_stops_trickling_stream_at_deadline(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    token_file = tmp_path / "token"
    token_file.write_text("token")
    now = [0.0]
    monkeypatch.setattr("critical_path.connectors.client.time.monotonic", lambda: now[0])

    class Trickle(_Chunks):
        def __iter__(self):
            while True:
                now[0] += 0.4
                yield b" "

    stream = Trickle([])
    with httpx.Client(
        transport=httpx.MockTransport(lambda request: httpx.Response(200, stream=stream))
    ) as transport:
        client = ConnectorClient("https://connector", token_file, client=transport).with_limits(
            max_response_bytes=100, deadline=1
        )
        with pytest.raises(ContentFreeError) as error:
            client.read_back(MatchRule.by_reference("h"))
    assert error.value.code == "source-unavailable"
    assert stream.closed
    assert now[0] == pytest.approx(1.2)


def test_bounded_client_shares_byte_budget_between_requests(tmp_path: Path) -> None:
    token_file = tmp_path / "token"
    token_file.write_text("token")
    with httpx.Client(
        transport=httpx.MockTransport(lambda request: httpx.Response(200, content=b"[]"))
    ) as transport:
        client = ConnectorClient("https://connector", token_file, client=transport).with_limits(
            max_response_bytes=3, deadline=time.monotonic() + 1
        )
        assert client.read_back(MatchRule.by_reference("h")) == []
        with pytest.raises(ContentFreeError) as error:
            client.read_back(MatchRule.by_reference("h"))
    assert error.value.code == "source-unavailable"
