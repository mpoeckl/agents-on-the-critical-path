"""Build and validate exchange envelopes under sections 7.4 and 7.10."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, NoReturn, cast

from jsonschema import Draft202012Validator  # type: ignore[import-untyped]

from critical_path.core.canonical import canonical_json, content_hash
from critical_path.core.errors import ContentFreeError
from critical_path.core.ids import IdPrefix, new_id
from critical_path.exchange.catalogue import MessageCatalogue, MessageType

_TIMESTAMP_SCHEMA_PATTERN = (
    r"^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}"
    r"(?:\.[0-9]{1,6})?Z$"
)
_TIMESTAMP_PATTERN = re.compile(_TIMESTAMP_SCHEMA_PATTERN)
_ENVELOPE_SCHEMA: dict[str, Any] = {
    "$schema": "https://json-schema.org/draft/2020-12/schema",
    "$id": "urn:schema:envelope:1",
    "type": "object",
    "properties": {
        "specversion": {"const": "1.0"},
        "id": {"type": "string", "pattern": "^msg-[0-9A-HJKMNP-TV-Z]{26}$"},
        "type": {"type": "string", "pattern": "^[a-z0-9]+(\\.[a-z0-9-]+)+\\.v[0-9]+$"},
        "source": {
            "type": "string",
            "pattern": "^urn:zone:(local|cloud):[a-z][a-z0-9-]*$",
        },
        "time": {"type": "string", "pattern": _TIMESTAMP_SCHEMA_PATTERN},
        "datacontenttype": {"const": "application/json"},
        "dataschema": {"type": "string", "pattern": "^urn:schema:[a-z0-9-]+:[0-9]+$"},
        "dataclass": {"type": "string", "enum": ["DC1", "DC2", "DC3", "DC4"]},
        "releasecontract": {"type": "string", "pattern": "^[a-z0-9-]+@[0-9]+$"},
        "correlationid": {"type": "string", "pattern": "^cor-[0-9A-HJKMNP-TV-Z]{26}$"},
        "idempotencykey": {
            "type": "string",
            "pattern": "^[A-Za-z0-9][A-Za-z0-9._:-]{7,127}$",
        },
        "sequence": {"type": "integer", "minimum": 0},
        "expiresat": {"type": "string", "pattern": _TIMESTAMP_SCHEMA_PATTERN},
        "data": {"type": "object"},
    },
    "required": [
        "specversion",
        "id",
        "type",
        "source",
        "time",
        "datacontenttype",
        "dataschema",
        "dataclass",
        "correlationid",
        "data",
    ],
    "additionalProperties": False,
}
_ENVELOPE_VALIDATOR = Draft202012Validator(_ENVELOPE_SCHEMA)


@dataclass(frozen=True, slots=True)
class CheckedMessage:
    """A received envelope, allowlisted type and content hash under section 7.4."""

    envelope: dict[str, Any]
    message_type: MessageType
    hash: str


class EnvelopeRefused(ContentFreeError):  # noqa: N818
    """Carry only the refusal outcome for an exchange envelope."""

    def __str__(self) -> str:
        """Return only the refusal code under section 7.4."""
        return self.code


def _utc_timestamp(value: datetime) -> str:
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError
    return value.astimezone(UTC).isoformat(timespec="microseconds").replace("+00:00", "Z")


def _parse_timestamp(value: str) -> datetime | None:
    if not isinstance(value, str) or _TIMESTAMP_PATTERN.fullmatch(value) is None:
        return None
    try:
        return datetime.fromisoformat(value[:-1] + "+00:00")
    except ValueError:
        return None


def _unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError
        result[key] = value
    return result


def _reject_json_constant(value: str) -> NoReturn:
    raise ValueError


def _envelope_profile_valid(envelope: object) -> bool:
    return cast(bool, _ENVELOPE_VALIDATOR.is_valid(envelope))


def build(
    message_type: MessageType,
    *,
    source: str,
    data: dict[str, Any],
    correlation_id: str,
    time: datetime,
    idempotency_key: str | None = None,
    sequence: int | None = None,
    expires_at: datetime | None = None,
) -> dict[str, Any]:
    """Build a message for its catalogue entry under section 7.4."""
    try:
        if not isinstance(message_type, MessageType):
            raise ValueError
        if message_type.request != (expires_at is not None):
            raise ValueError
        envelope: dict[str, Any] = {
            "specversion": "1.0",
            "id": new_id(IdPrefix.MESSAGE),
            "type": message_type.type,
            "source": source,
            "time": _utc_timestamp(time),
            "datacontenttype": "application/json",
            "dataschema": message_type.schema_identifier,
            "dataclass": message_type.data_class,
            "correlationid": correlation_id,
            "data": data,
        }
        if message_type.release_contract is not None:
            envelope["releasecontract"] = message_type.release_contract
        if idempotency_key is not None:
            envelope["idempotencykey"] = idempotency_key
        if sequence is not None:
            envelope["sequence"] = sequence
        if expires_at is not None:
            envelope["expiresat"] = _utc_timestamp(expires_at)
        if not _envelope_profile_valid(envelope):
            raise ValueError
        canonical_json(envelope)
        return envelope
    except Exception:
        raise ContentFreeError("refused:invalid-arguments") from None


def encode(envelope: dict[str, Any]) -> bytes:
    """Encode an envelope as RFC 8785 canonical JSON under section 7.4."""
    return canonical_json(envelope)


def message_hash(envelope: dict[str, Any]) -> str:
    """Hash canonical envelope content under sections 6.5 and 7.4."""
    return content_hash(envelope)


def _refuse(code: str) -> NoReturn:
    raise EnvelopeRefused(code) from None


def check(
    body: bytes,
    *,
    queue: str,
    catalogue: MessageCatalogue,
    now: datetime,
    future_tolerance_seconds: int = 300,
) -> CheckedMessage:
    """Validate an untrusted received message in the order of section 7.4."""
    if (
        not isinstance(queue, str)
        or not isinstance(catalogue, MessageCatalogue)
        or not isinstance(now, datetime)
        or now.tzinfo is None
        or now.utcoffset() is None
        or type(future_tolerance_seconds) is not int
        or future_tolerance_seconds < 0
    ):
        raise ContentFreeError("refused:invalid-arguments")
    if not isinstance(body, bytes):
        _refuse("refused:envelope")
    if len(body) > max(item.max_bytes for item in catalogue._types.values()):
        _refuse("refused:envelope")
    try:
        envelope = json.loads(
            body,
            object_pairs_hook=_unique_object,
            parse_constant=_reject_json_constant,
        )
    except (UnicodeDecodeError, json.JSONDecodeError, TypeError, ValueError):
        envelope = None
    if not isinstance(envelope, dict) or not _envelope_profile_valid(envelope):
        _refuse("refused:envelope")

    try:
        message = catalogue.type(envelope["type"])
    except KeyError:
        message = None
    if message is None:
        _refuse("refused:unknown-type")
    if catalogue.queue(message.type) != queue:
        _refuse("refused:queue-type")
    if (
        len(body) > message.max_bytes
        or message.request != ("expiresat" in envelope)
        or (
            message.release_contract is not None
            and envelope.get("releasecontract") != message.release_contract
        )
        or (message.release_contract is None and "releasecontract" in envelope)
    ):
        _refuse("refused:envelope")
    message_time = _parse_timestamp(envelope["time"])
    if message_time is None:
        _refuse("refused:envelope")
    if message_time > now.astimezone(UTC) + timedelta(seconds=future_tolerance_seconds):
        _refuse("refused:future-time")
    if envelope["dataclass"] != message.data_class:
        _refuse("refused:data-class")
    if envelope["dataschema"] != message.schema_identifier:
        _refuse("refused:schema")
    try:
        data_valid = catalogue.validator(message.type).is_valid(envelope["data"])
    except Exception:
        data_valid = False
    if not data_valid:
        _refuse("refused:schema")
    return CheckedMessage(envelope, message, message_hash(envelope))
