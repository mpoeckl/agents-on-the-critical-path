"""Load release contracts and enforce the controls in sections 7.5 and 7.7."""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from pathlib import Path
from types import MappingProxyType
from typing import Protocol

from critical_path.core.configuration import load_yaml
from critical_path.core.errors import ContentFreeError
from critical_path.core.ids import is_generated_id
from critical_path.exchange.catalogue import MessageCatalogue

_NAME = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
_PATH = re.compile(r"^[A-Za-z][A-Za-z0-9_]*(?:\.[A-Za-z][A-Za-z0-9_]*)+$")
_FORBIDDEN = frozenset({"free-text", "internal-identifiers", "document-references", "attachments"})
_CONTRACT_KEYS = {
    "releaseContract",
    "version",
    "messageType",
    "direction",
    "schema",
    "resultingDataClass",
    "recipient",
    "recipients",
    "fields",
    "forbidden",
    "combinations",
    "volumeLimit",
    "approvedBy",
    "reviewBy",
}


@dataclass(frozen=True, slots=True)
class FieldRule:
    """A released field and its source under section 7.7."""

    kind: str
    source: str
    code_list: str | None = None
    minimum: int | None = None
    maximum: int | None = None
    window_days: int | None = None
    values: tuple[str, ...] = ()
    released_to: str | None = None
    must_equal_recipient: bool = False


@dataclass(frozen=True, slots=True)
class ReleaseContract:
    """An immutable release contract under sections 7.7 and 13.4."""

    name: str
    version: int
    reference: str
    message_type: str
    schema: str
    resulting_data_class: str
    recipient: str
    recipients: tuple[str, ...]
    fields: Mapping[str, FieldRule]
    forbidden: tuple[str, ...]
    forbidden_combinations: tuple[tuple[str, str], ...]
    per_recipient_per_day: int
    approved_by: tuple[str, ...]
    review_by: date
    code_lists: Mapping[str, tuple[str, ...]]


def _strings(value: object) -> tuple[str, ...]:
    if (
        not isinstance(value, list)
        or not value
        or any(not isinstance(item, str) or not item.strip() for item in value)
        or len(set(value)) != len(value)
    ):
        raise ValueError
    return tuple(value)


def _field(data: object, code_lists: Mapping[str, tuple[str, ...]]) -> FieldRule:
    if not isinstance(data, dict):
        raise ValueError
    kind = data.get("kind")
    required = {
        "opaque-reference": {"releasedTo"},
        "code": {"codeList"},
        "integer": {"minimum", "maximum"},
        "date": {"windowDays"},
        "date-time": {"windowDays"},
        "enumeration": {"values"},
    }
    if not isinstance(kind, str) or kind not in required:
        raise ValueError
    keys = {"kind", "source"} | required[kind]
    if kind == "code" and "mustEqualRecipient" in data:
        keys.add("mustEqualRecipient")
    if set(data) != keys:
        raise ValueError
    source = data["source"]
    if not isinstance(source, str) or _PATH.fullmatch(source) is None:
        raise ValueError
    code_list = data.get("codeList")
    if kind == "code" and (not isinstance(code_list, str) or code_list not in code_lists):
        raise ValueError
    minimum, maximum = data.get("minimum"), data.get("maximum")
    if kind == "integer" and (
        type(minimum) is not int or type(maximum) is not int or minimum > maximum
    ):
        raise ValueError
    window = data.get("windowDays")
    if kind in {"date", "date-time"} and (type(window) is not int or window < 0):
        raise ValueError
    if kind == "opaque-reference" and data["releasedTo"] != "recipient":
        raise ValueError
    equal = data.get("mustEqualRecipient", False)
    if type(equal) is not bool:
        raise ValueError
    return FieldRule(
        kind=kind,
        source=source,
        code_list=code_list,
        minimum=minimum,
        maximum=maximum,
        window_days=window,
        values=_strings(data["values"]) if kind == "enumeration" else (),
        released_to=data.get("releasedTo"),
        must_equal_recipient=equal,
    )


def _contract(
    data: object, catalogue: MessageCatalogue, code_lists: Mapping[str, tuple[str, ...]]
) -> ReleaseContract:
    if not isinstance(data, dict) or set(data) != _CONTRACT_KEYS:
        raise ValueError
    name, version, message_type = data["releaseContract"], data["version"], data["messageType"]
    if (
        not isinstance(name, str)
        or _NAME.fullmatch(name) is None
        or type(version) is not int
        or version < 1
        or not isinstance(message_type, str)
    ):
        raise ValueError
    reference = f"{name}@{version}"
    message = catalogue.type(message_type)
    if (
        message.direction != "local-to-cloud"
        or data["direction"] != message.direction
        or message.release_contract != reference
        or data["schema"] != message.schema_identifier
        or data["resultingDataClass"] != message.data_class
    ):
        raise ValueError
    recipient = data["recipient"]
    if not isinstance(recipient, str) or _PATH.fullmatch(recipient) is None:
        raise ValueError
    recipients = data["recipients"]
    if not isinstance(recipients, dict):
        raise ValueError
    if set(recipients) == {"codeList"}:
        list_name = recipients["codeList"]
        if not isinstance(list_name, str) or list_name not in code_lists:
            raise ValueError
        permitted = code_lists[list_name]
    elif set(recipients) == {"values"}:
        permitted = _strings(recipients["values"])
    else:
        raise ValueError
    raw_fields = data["fields"]
    schema = catalogue.validator(message_type).schema
    if (
        not isinstance(raw_fields, dict)
        or not isinstance(schema, dict)
        or not isinstance(schema.get("properties"), dict)
        or set(raw_fields) != set(schema["properties"])
    ):
        raise ValueError
    fields = {key: _field(value, code_lists) for key, value in raw_fields.items()}
    forbidden = _strings(data["forbidden"])
    if set(forbidden) != _FORBIDDEN:
        raise ValueError
    combinations = data["combinations"]
    if (
        not isinstance(combinations, dict)
        or set(combinations) != {"forbidden"}
        or not isinstance(combinations["forbidden"], list)
    ):
        raise ValueError
    pairs = []
    for pair in combinations["forbidden"]:
        if (
            not isinstance(pair, list)
            or len(pair) != 2
            or any(not isinstance(item, str) or item not in fields for item in pair)
            or pair[0] == pair[1]
        ):
            raise ValueError
        pairs.append((pair[0], pair[1]))
    volume = data["volumeLimit"]
    if (
        not isinstance(volume, dict)
        or set(volume) != {"perRecipientPerDay"}
        or type(volume["perRecipientPerDay"]) is not int
        or volume["perRecipientPerDay"] < 1
    ):
        raise ValueError
    review = data["reviewBy"]
    if isinstance(review, str):
        review = date.fromisoformat(review)
    if type(review) is not date:
        raise ValueError
    used = {rule.code_list for rule in fields.values() if rule.code_list is not None}
    if "codeList" in recipients:
        used.add(recipients["codeList"])
    return ReleaseContract(
        name,
        version,
        reference,
        message_type,
        data["schema"],
        data["resultingDataClass"],
        recipient,
        permitted,
        MappingProxyType(fields),
        forbidden,
        tuple(pairs),
        volume["perRecipientPerDay"],
        _strings(data["approvedBy"]),
        review,
        MappingProxyType({key: code_lists[key] for key in used}),
    )


def load_release_contracts(
    directory: str | Path, catalogue: MessageCatalogue
) -> dict[str, ReleaseContract]:
    """Load complete outbound releases under sections 7.7, 7.11 and 13.4."""
    try:
        path = Path(directory)
        lists = load_yaml(path / "code-lists.yaml")
        if not isinstance(lists, dict) or set(lists) != {"codeLists"}:
            raise ValueError
        raw_lists = lists["codeLists"]
        if not isinstance(raw_lists, dict) or not raw_lists:
            raise ValueError
        code_lists = {}
        for key, value in raw_lists.items():
            if not isinstance(key, str) or _NAME.fullmatch(key) is None:
                raise ValueError
            code_lists[key] = _strings(value)
        contracts: dict[str, ReleaseContract] = {}
        for file in sorted(path.glob("*.yaml")):
            if file.name == "code-lists.yaml":
                continue
            contract = _contract(load_yaml(file), catalogue, code_lists)
            if contract.reference in contracts:
                raise ValueError
            contracts[contract.reference] = contract
        outbound = [
            item for item in catalogue._types.values() if item.direction == "local-to-cloud"
        ]
        if set(contracts) != {item.release_contract for item in outbound} or any(
            item.release_contract is None
            or contracts[item.release_contract].message_type != item.type
            for item in outbound
        ):
            raise ValueError
        return contracts
    except Exception:
        raise ValueError("Invalid release contract configuration") from None


class ReleaseRefused(ContentFreeError):  # noqa: N818
    """A content-free release refusal under sections 7.5 and 7.10."""


class ReferenceLookup(Protocol):
    """Find the recipient of a released reference under section 7.7."""

    def recipient_of(self, reference: str, message_type: str) -> str | None:
        """Return the recorded recipient for the reference and type under section 7.7."""
        ...


def _source(record: Mapping[str, object], path: str) -> object:
    value: object = record
    for part in path.split("."):
        if not isinstance(value, Mapping) or part not in value:
            raise ReleaseRefused("refused:release-field")
        value = value[part]
    return value


def build_data(contract: ReleaseContract, record: Mapping[str, object]) -> dict[str, object]:
    """Map released fields from the producing record under section 7.5."""
    return {name: _source(record, rule.source) for name, rule in contract.fields.items()}


def recipient_of(contract: ReleaseContract, record: Mapping[str, object]) -> str:
    """Take the recipient from the producing record under section 7.7."""
    recipient = _source(record, contract.recipient)
    if not isinstance(recipient, str):
        raise ReleaseRefused("refused:release-recipient")
    return recipient


def _in_window(value: object, rule: FieldRule, now: datetime) -> bool:
    if not isinstance(value, str) or rule.window_days is None:
        return False
    try:
        if rule.kind == "date":
            if re.fullmatch(r"\d{4}-\d{2}-\d{2}", value) is None:
                return False
            day = date.fromisoformat(value)
            return now.date() <= day <= now.date() + timedelta(days=rule.window_days)
        if (
            re.fullmatch(
                r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:\d{2})",
                value,
            )
            is None
        ):
            return False
        instant = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if now.utcoffset() is None or instant.utcoffset() is None:
            return False
        return now <= instant <= now + timedelta(days=rule.window_days)
    except (ValueError, OverflowError):
        return False


def check_release(
    contract: ReleaseContract,
    data: Mapping[str, object],
    *,
    recipient: str,
    data_class: str,
    references: ReferenceLookup,
    now: datetime,
    sent_today: int,
) -> None:
    """Apply the independent release control under sections 7.5 and 7.7."""
    if not isinstance(data, Mapping) or set(data) != set(contract.fields):
        raise ReleaseRefused("refused:release-field")
    if recipient not in contract.recipients:
        raise ReleaseRefused("refused:release-recipient")
    if data_class != contract.resulting_data_class:
        raise ReleaseRefused("refused:release-class")
    if (
        type(sent_today) is not int
        or sent_today < 0
        or sent_today >= contract.per_recipient_per_day
    ):
        raise ReleaseRefused("refused:release-volume")
    for first, second in contract.forbidden_combinations:
        if first in data and second in data:
            raise ReleaseRefused("refused:release-combination")
    for name, rule in contract.fields.items():
        value = data[name]
        if rule.kind == "opaque-reference":
            if (
                not is_generated_id(value)
                or not isinstance(value, str)
                or references.recipient_of(value, contract.message_type) != recipient
            ):
                raise ReleaseRefused("refused:release-reference")
        elif rule.kind == "code":
            if isinstance(value, str) and rule.must_equal_recipient and value != recipient:
                raise ReleaseRefused("refused:release-recipient")
            if not isinstance(value, str) or value not in contract.code_lists[rule.code_list or ""]:
                raise ReleaseRefused("refused:release-value")
        elif rule.kind == "integer":
            if (
                type(value) is not int
                or rule.minimum is None
                or rule.maximum is None
                or not rule.minimum <= value <= rule.maximum
            ):
                raise ReleaseRefused("refused:release-value")
        elif rule.kind in {"date", "date-time"}:
            if not _in_window(value, rule, now):
                raise ReleaseRefused("refused:release-value")
        elif rule.kind == "enumeration" and (
            not isinstance(value, str) or value not in rule.values
        ):
            raise ReleaseRefused("refused:release-value")
