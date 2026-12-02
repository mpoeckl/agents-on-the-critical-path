"""Load allowlisted message types under sections 7.1, 7.8 and 7.11."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path
from types import MappingProxyType
from typing import Any

from jsonschema import Draft202012Validator  # type: ignore[import-untyped]
from referencing import Registry, Resource

from critical_path.core.configuration import load_yaml

_TYPE_PATTERN = re.compile(r"^[a-z0-9]+(?:\.[a-z0-9-]+)+\.v[0-9]+$")
_NAME_PATTERN = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
_CONTRACT_PATTERN = re.compile(r"^[a-z0-9-]+@[0-9]+$")
_SCHEMA_URI = "https://json-schema.org/draft/2020-12/schema"
_DIRECTIONS = {"local-to-cloud", "cloud-to-local"}
_DATA_CLASSES = {"DC1", "DC2", "DC3", "DC4"}
_SESSIONS = {"none", "partner"}


@dataclass(frozen=True, slots=True)
class MessageType:
    """An immutable allowlisted message type from section 7.8."""

    type: str
    name: str
    direction: str
    schema: str
    data_class: str
    restrictions: tuple[str, ...]
    request: bool
    sessions: str
    release_contract: str | None
    time_to_live_seconds: int | None
    max_bytes: int
    schema_identifier: str


@dataclass(frozen=True, slots=True)
class MessageCatalogue:
    """The validated message allowlist and its locally-resolved schemas."""

    _types: MappingProxyType[str, MessageType]
    _queues: MappingProxyType[str, tuple[MessageType, ...]]
    _validators: MappingProxyType[str, Draft202012Validator]
    _envelope_validator: Draft202012Validator

    def type(self, message_type: str) -> MessageType:
        """Return the allowlisted type or raise KeyError under section 7.4."""
        return self._types[message_type]

    def message_types(self) -> tuple[MessageType, ...]:
        """Return all allowlisted types in catalogue order under section 7.8."""
        return tuple(self._types.values())

    def queue(self, message_type: str) -> str:
        """Return the direction-specific queue name under section 7.3."""
        item = self.type(message_type)
        prefix = "l2c" if item.direction == "local-to-cloud" else "c2l"
        return f"{prefix}-{item.name}"

    def types_for_queue(self, queue: str) -> tuple[MessageType, ...]:
        """Return the allowlisted types assigned to a queue under section 7.3."""
        return self._queues.get(queue, ())

    def validator(self, message_type: str) -> Draft202012Validator:
        """Return a validator using only local schemas under section 7.4."""
        return self._validators[message_type]

    def envelope_validator(self) -> Draft202012Validator:
        """Return the envelope profile validator under section 7.4."""
        return self._envelope_validator

    def max_bytes(self) -> int:
        """Return the largest allowlisted message size under section 7.4."""
        return max(message.max_bytes for message in self._types.values())


def _message_type(
    entry: object,
    contracts: Path,
    common: dict[str, Any],
    common_resource: Resource[Any],
) -> tuple[MessageType, Draft202012Validator]:
    if not isinstance(entry, dict):
        raise ValueError
    direction = entry.get("direction")
    request = entry.get("request")
    if direction not in _DIRECTIONS or type(request) is not bool:
        raise ValueError
    expected = {
        "type",
        "name",
        "direction",
        "schema",
        "dataClass",
        "restrictions",
        "request",
        "sessions",
        "maxBytes",
    }
    if direction == "local-to-cloud":
        expected.add("releaseContract")
    if not request:
        expected.add("timeToLiveSeconds")
    if set(entry) != expected:
        raise ValueError

    message_type = entry["type"]
    name = entry["name"]
    schema_file = entry["schema"]
    data_class = entry["dataClass"]
    restrictions = entry["restrictions"]
    sessions = entry["sessions"]
    max_bytes = entry["maxBytes"]
    if (
        not isinstance(message_type, str)
        or _TYPE_PATTERN.fullmatch(message_type) is None
        or not isinstance(name, str)
        or _NAME_PATTERN.fullmatch(name) is None
        or not isinstance(schema_file, str)
        or schema_file != f"{name}.schema.json"
        or message_type.rsplit(".", 2)[-2] != name
        or not isinstance(data_class, str)
        or data_class not in _DATA_CLASSES
        or not isinstance(restrictions, list)
        or any(not isinstance(item, str) or not item for item in restrictions)
        or len(restrictions) != len(set(restrictions))
        or sessions not in _SESSIONS
        or type(max_bytes) is not int
        or not 1 <= max_bytes <= 262144
    ):
        raise ValueError
    version = message_type.rsplit(".", 1)[-1][1:]
    schema_identifier = f"urn:schema:{name}:{version}"
    release_contract = entry.get("releaseContract")
    if direction == "local-to-cloud" and (
        not isinstance(release_contract, str)
        or _CONTRACT_PATTERN.fullmatch(release_contract) is None
    ):
        raise ValueError
    time_to_live_seconds = entry.get("timeToLiveSeconds")
    if not request and (type(time_to_live_seconds) is not int or time_to_live_seconds <= 0):
        raise ValueError

    schema_path = contracts / "exchange" / schema_file
    schema = json.loads(schema_path.read_text(encoding="utf-8"))
    if (
        not isinstance(schema, dict)
        or schema.get("$schema") != _SCHEMA_URI
        or schema.get("$id") != schema_identifier
    ):
        raise ValueError
    Draft202012Validator.check_schema(schema)
    registry = Registry().with_resources(
        (
            (common["$id"], common_resource),
            (schema_identifier, Resource.from_contents(schema)),
        )
    )
    validator = Draft202012Validator(schema, registry=registry)
    return (
        MessageType(
            message_type,
            name,
            direction,
            schema_file,
            data_class,
            tuple(restrictions),
            request,
            sessions,
            release_contract,
            time_to_live_seconds,
            max_bytes,
            schema_identifier,
        ),
        validator,
    )


def load_message_types(path: str | Path, contracts_directory: str | Path) -> MessageCatalogue:
    """Load a strict message allowlist and schemas under sections 7.1, 7.8 and 7.11."""
    try:
        config = load_yaml(path)
        if not isinstance(config, dict) or set(config) != {"messageTypes"}:
            raise ValueError
        entries = config["messageTypes"]
        if not isinstance(entries, list) or not entries:
            raise ValueError
        contracts = Path(contracts_directory)
        common = json.loads((contracts / "common.schema.json").read_text(encoding="utf-8"))
        if not isinstance(common, dict) or common.get("$id") != "urn:schema:common:1":
            raise ValueError
        Draft202012Validator.check_schema(common)
        common_resource = Resource.from_contents(common)
        envelope_schema = json.loads(
            (contracts / "exchange" / "envelope.schema.json").read_text(encoding="utf-8")
        )
        if (
            not isinstance(envelope_schema, dict)
            or envelope_schema.get("$schema") != _SCHEMA_URI
            or envelope_schema.get("$id") != "urn:schema:envelope:1"
        ):
            raise ValueError
        Draft202012Validator.check_schema(envelope_schema)
        envelope_registry = Registry().with_resources(
            (
                (common["$id"], common_resource),
                (
                    envelope_schema["$id"],
                    Resource.from_contents(envelope_schema),
                ),
            )
        )
        envelope_validator = Draft202012Validator(envelope_schema, registry=envelope_registry)
        types: dict[str, MessageType] = {}
        names: set[str] = set()
        validators: dict[str, Draft202012Validator] = {}
        for entry in entries:
            message, validator = _message_type(entry, contracts, common, common_resource)
            if message.type in types or message.name in names:
                raise ValueError
            types[message.type] = message
            names.add(message.name)
            validators[message.type] = validator
        queues: dict[str, list[MessageType]] = {}
        for message in types.values():
            prefix = "l2c" if message.direction == "local-to-cloud" else "c2l"
            queues.setdefault(f"{prefix}-{message.name}", []).append(message)
        return MessageCatalogue(
            MappingProxyType(types),
            MappingProxyType({key: tuple(value) for key, value in queues.items()}),
            MappingProxyType(validators),
            envelope_validator,
        )
    except Exception:
        raise ValueError("Invalid message catalogue") from None
