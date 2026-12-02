import json
import shutil
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from critical_path.core.canonical import canonical_json, content_hash
from critical_path.core.errors import ContentFreeError
from critical_path.core.ids import IdPrefix, new_id
from critical_path.exchange.catalogue import MessageCatalogue, load_message_types
from critical_path.exchange.envelope import (
    EnvelopeRefused,
    build,
    check,
    encode,
    message_hash,
)

ROOT = Path(__file__).parents[3]
CATALOGUE: MessageCatalogue = load_message_types(
    ROOT / "config/exchange/message-types.yaml", ROOT / "contracts"
)
NOW = datetime(2026, 12, 2, 6, 0, tzinfo=UTC)
PARTNER_REQUEST = {
    "requestRef": "ref-00000000000000000000000000",
    "partner": "partner-017",
    "code": "C-12",
    "value": 2,
    "dueDate": "2026-12-04",
}
NOTIFICATION_REQUEST = {
    "recipient": "example-recipient",
    "decisionId": "dec-00000000000000000000000000",
    "deadline": "2026-12-02T06:00:00Z",
}
CANDIDATE_EVENT = {
    "references": ["ref-00000000000000000000000000"],
    "sender": "partner-017",
    "reportedAt": "2026-12-02T06:00:00Z",
}
PARTNER_REPORT = {
    "requestRef": "ref-00000000000000000000000000",
    "partner": "partner-017",
    "kind": "periodic",
    "state": "Accepted",
    "transitions": [],
}
SAMPLE_MESSAGES = [
    ("org.example.exchange.partner-request.v1", PARTNER_REQUEST),
    ("org.example.exchange.notification-request.v1", NOTIFICATION_REQUEST),
    ("org.example.exchange.candidate-event.v1", CANDIDATE_EVENT),
    ("org.example.exchange.partner-report.v1", PARTNER_REPORT),
]


def _envelope(
    message_type: str = "org.example.exchange.partner-request.v1",
    data: dict[str, Any] | None = None,
) -> dict[str, Any]:
    entry = CATALOGUE.type(message_type)
    if data is None:
        data = {
            "org.example.exchange.partner-request.v1": PARTNER_REQUEST,
            "org.example.exchange.notification-request.v1": NOTIFICATION_REQUEST,
            "org.example.exchange.candidate-event.v1": CANDIDATE_EVENT,
            "org.example.exchange.partner-report.v1": PARTNER_REPORT,
        }[message_type]
    return build(
        entry,
        catalogue=CATALOGUE,
        source="urn:zone:local:boundary-gateway"
        if entry.direction == "local-to-cloud"
        else "urn:zone:cloud:exchange-relay",
        data=data,
        correlation_id=new_id(IdPrefix.CORRELATION),
        time=NOW,
        expires_at=NOW + timedelta(hours=1) if entry.request else None,
    )


def _body(envelope: dict[str, Any]) -> bytes:
    return json.dumps(envelope, separators=(",", ":")).encode()


def _check(envelope: dict[str, Any], queue: str | None = None) -> Any:
    return check(
        _body(envelope),
        queue=queue or CATALOGUE.queue(envelope["type"]),
        catalogue=CATALOGUE,
        now=NOW,
    )


def test_build_encode_check_round_trip_all_sample_types() -> None:
    for type_name, data in SAMPLE_MESSAGES:
        envelope = _envelope(type_name, data)
        encoded = encode(envelope)
        checked = check(
            encoded,
            queue=CATALOGUE.queue(type_name),
            catalogue=CATALOGUE,
            now=NOW,
        )

        assert checked.envelope == envelope
        assert checked.message_type.type == type_name
        assert checked.hash == content_hash(envelope)
        assert encoded == canonical_json(envelope)
        assert message_hash(envelope) == checked.hash


def test_built_envelope_validates_against_contract_profile() -> None:
    assert CATALOGUE.envelope_validator().is_valid(_envelope())


def test_build_and_check_use_loaded_envelope_profile(tmp_path: Path) -> None:
    contracts = tmp_path / "contracts"
    shutil.copytree(ROOT / "contracts", contracts)
    schema_path = contracts / "exchange/envelope.schema.json"
    schema = json.loads(schema_path.read_text(encoding="utf-8"))
    schema["properties"]["source"]["const"] = "urn:zone:local:boundary-gateway"
    schema_path.write_text(json.dumps(schema), encoding="utf-8")
    catalogue = load_message_types(ROOT / "config/exchange/message-types.yaml", contracts)
    message_type = catalogue.type("org.example.exchange.partner-request.v1")

    envelope = build(
        message_type,
        catalogue=catalogue,
        source="urn:zone:local:boundary-gateway",
        data=PARTNER_REQUEST,
        correlation_id=new_id(IdPrefix.CORRELATION),
        time=NOW,
        expires_at=NOW + timedelta(hours=1),
    )
    assert (
        check(
            encode(envelope),
            queue=catalogue.queue(message_type.type),
            catalogue=catalogue,
            now=NOW,
        ).envelope
        == envelope
    )

    with pytest.raises(ContentFreeError) as refused:
        build(
            message_type,
            catalogue=catalogue,
            source="urn:zone:cloud:exchange-relay",
            data=PARTNER_REQUEST,
            correlation_id=new_id(IdPrefix.CORRELATION),
            time=NOW,
            expires_at=NOW + timedelta(hours=1),
        )
    assert refused.value.code == "refused:invalid-arguments"

    envelope["source"] = "urn:zone:cloud:exchange-relay"
    with pytest.raises(EnvelopeRefused, match="^refused:envelope$"):
        check(
            encode(envelope),
            queue=catalogue.queue(message_type.type),
            catalogue=catalogue,
            now=NOW,
        )


def test_hash_is_stable_and_changes_with_envelope_content() -> None:
    envelope = _envelope()

    assert message_hash(envelope) == message_hash(dict(envelope))
    assert message_hash(envelope) != message_hash({**envelope, "sequence": 1})


@pytest.mark.parametrize(
    ("change", "queue", "code"),
    [
        (lambda envelope: envelope.update(unexpected="secret"), None, "refused:envelope"),
        (
            lambda envelope: envelope.update(type="org.example.exchange.partner-request.v2"),
            "l2c-partner-request",
            "refused:unknown-type",
        ),
        (lambda envelope: None, "l2c-not-the-type", "refused:queue-type"),
        (
            lambda envelope: envelope.update(time="2026-12-02T06:06:00Z"),
            None,
            "refused:future-time",
        ),
        (lambda envelope: envelope.update(dataclass="DC1"), None, "refused:data-class"),
        (lambda envelope: envelope.update(dataschema="urn:schema:other:1"), None, "refused:schema"),
        (lambda envelope: envelope.update(data={"notARequest": True}), None, "refused:schema"),
        (lambda envelope: envelope.pop("expiresat"), None, "refused:envelope"),
        (lambda envelope: envelope.update(releasecontract="other@1"), None, "refused:envelope"),
    ],
)
def test_refusals_are_content_free(change: Any, queue: str | None, code: str) -> None:
    envelope = _envelope()
    change(envelope)
    try:
        _check(envelope, queue)
    except EnvelopeRefused as error:
        assert str(error) == code
        assert error.__cause__ is None
        assert error.__context__ is None
    else:
        pytest.fail("Message was not refused")


@pytest.mark.parametrize(
    "envelope",
    [
        {"not": "an envelope"},
        None,
    ],
)
def test_invalid_envelope_profile_is_refused(envelope: Any) -> None:
    body = json.dumps(envelope).encode()
    with pytest.raises(EnvelopeRefused) as refused:
        check(body, queue="l2c-partner-request", catalogue=CATALOGUE, now=NOW)
    assert str(refused.value) == "refused:envelope"


def test_invalid_json_and_oversized_bodies_are_refused() -> None:
    with pytest.raises(EnvelopeRefused, match="^refused:envelope$"):
        check(b"{", queue="l2c-partner-request", catalogue=CATALOGUE, now=NOW)
    with pytest.raises(EnvelopeRefused, match="^refused:envelope$"):
        check(b" " * 262145, queue="l2c-partner-request", catalogue=CATALOGUE, now=NOW)
    with pytest.raises(EnvelopeRefused, match="^refused:envelope$"):
        check(b'{"x":1,"x":2}', queue="l2c-partner-request", catalogue=CATALOGUE, now=NOW)
    with pytest.raises(EnvelopeRefused, match="^refused:envelope$"):
        check(b'{"x":NaN}', queue="l2c-partner-request", catalogue=CATALOGUE, now=NOW)


def test_type_specific_size_limit_is_checked_before_payload_schema() -> None:
    envelope = _envelope("org.example.exchange.notification-request.v1")
    envelope["data"]["padding"] = "x" * 17000

    with pytest.raises(EnvelopeRefused, match="^refused:envelope$"):
        _check(envelope)


@pytest.mark.parametrize(
    ("type_name", "change"),
    [
        (
            "org.example.exchange.candidate-event.v1",
            lambda envelope: envelope.update(expiresat="2026-12-03T06:00:00Z"),
        ),
        (
            "org.example.exchange.candidate-event.v1",
            lambda envelope: envelope.update(releasecontract="unexpected@1"),
        ),
        (
            "org.example.exchange.partner-request.v1",
            lambda envelope: envelope.pop("releasecontract"),
        ),
    ],
)
def test_request_expiry_and_direction_contract_are_enforced(type_name: str, change: Any) -> None:
    envelope = _envelope(type_name)
    change(envelope)

    with pytest.raises(EnvelopeRefused, match="^refused:envelope$"):
        _check(envelope)


def test_expiry_is_left_to_the_receiver() -> None:
    envelope = _envelope()
    envelope["expiresat"] = "2020-01-01T00:00:00Z"

    assert _check(envelope).envelope["expiresat"] == "2020-01-01T00:00:00Z"


def test_build_requires_expiry_for_requests_and_rejects_it_for_other_types() -> None:
    request = CATALOGUE.type("org.example.exchange.partner-request.v1")
    non_request = CATALOGUE.type("org.example.exchange.candidate-event.v1")
    with pytest.raises(ContentFreeError) as missing_expiry:
        build(
            request,
            catalogue=CATALOGUE,
            source="urn:zone:local:boundary-gateway",
            data=PARTNER_REQUEST,
            correlation_id=new_id(IdPrefix.CORRELATION),
            time=NOW,
        )
    assert getattr(missing_expiry.value, "code", None) == "refused:invalid-arguments"

    with pytest.raises(ContentFreeError) as unexpected_expiry:
        build(
            non_request,
            catalogue=CATALOGUE,
            source="urn:zone:cloud:exchange-relay",
            data=CANDIDATE_EVENT,
            correlation_id=new_id(IdPrefix.CORRELATION),
            time=NOW,
            expires_at=NOW + timedelta(hours=1),
        )
    assert getattr(unexpected_expiry.value, "code", None) == "refused:invalid-arguments"


def test_build_formats_utc_timestamp_with_microseconds() -> None:
    envelope = _envelope()

    assert envelope["time"].endswith(".000000Z")
