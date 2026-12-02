import copy
import json
import shutil
from pathlib import Path
from typing import Any

import pytest
import yaml
from critical_path.exchange.catalogue import MessageType, load_message_types

ROOT = Path(__file__).parents[3]
CONFIG = ROOT / "config/exchange/message-types.yaml"
CONTRACTS = ROOT / "contracts"


def _write_catalogue(path: Path, config: dict[str, Any]) -> None:
    path.write_text(yaml.safe_dump(config, sort_keys=False), encoding="utf-8")


def _load_config() -> dict[str, Any]:
    return yaml.safe_load(CONFIG.read_text(encoding="utf-8"))


def test_repository_catalogue_loads_types_queues_and_sessions() -> None:
    catalogue = load_message_types(CONFIG, CONTRACTS)

    partner_request = catalogue.type("org.example.exchange.partner-request.v1")
    assert isinstance(partner_request, MessageType)
    assert partner_request.sessions == "partner"
    assert catalogue.max_bytes() == 65536
    assert catalogue.queue(partner_request.type) == "l2c-partner-request"
    assert catalogue.types_for_queue("l2c-partner-request") == (partner_request,)
    assert catalogue.type("org.example.exchange.notification-request.v1").sessions == "none"
    assert catalogue.queue("org.example.exchange.candidate-event.v1") == "c2l-candidate-event"
    assert catalogue.type("org.example.exchange.partner-report.v1").time_to_live_seconds == 1209600
    assert catalogue.validator(partner_request.type).is_valid(
        {
            "requestRef": "ref-00000000000000000000000000",
            "partner": "partner-017",
            "code": "C-12",
            "value": 2,
            "dueDate": "2026-12-04",
        }
    )
    with pytest.raises(KeyError):
        catalogue.type("org.example.exchange.unknown.v1")


def test_message_types_preserve_catalogue_order(tmp_path: Path) -> None:
    config = _load_config()
    config["messageTypes"].reverse()
    path = tmp_path / "message-types.yaml"
    _write_catalogue(path, config)
    catalogue = load_message_types(path, CONTRACTS)

    types = catalogue.message_types()
    assert isinstance(types, tuple)
    assert types == tuple(catalogue.type(entry["type"]) for entry in config["messageTypes"])


@pytest.mark.parametrize(
    "mutate",
    [
        lambda config: config["messageTypes"][0].pop("request"),
        lambda config: config["messageTypes"][0].update(unknown=True),
        lambda config: config["messageTypes"][0].update(type="invalid"),
        lambda config: config["messageTypes"][0].update(type="org.example.exchange.other.v1"),
        lambda config: config["messageTypes"][0].update(schema="../partner-request.schema.json"),
        lambda config: config["messageTypes"][0].update(dataClass="DC5"),
        lambda config: config["messageTypes"][0].update(restrictions=["", "restricted"]),
        lambda config: config["messageTypes"][0].update(restrictions=["restricted", "restricted"]),
        lambda config: config["messageTypes"][0].update(maxBytes=0),
        lambda config: config["messageTypes"][0].update(maxBytes=262145),
        lambda config: config["messageTypes"][0].update(sessions="case"),
        lambda config: config["messageTypes"][0].update(request=False),
        lambda config: config["messageTypes"][0].update(timeToLiveSeconds=120),
        lambda config: config["messageTypes"][1].update(direction="cloud-to-local"),
        lambda config: config["messageTypes"][0].update(releaseContract="not a contract"),
        lambda config: config["messageTypes"][2].pop("timeToLiveSeconds"),
        lambda config: config["messageTypes"][2].update(releaseContract="candidate-event@1"),
        lambda config: config["messageTypes"][2].update(timeToLiveSeconds=0),
    ],
)
def test_invalid_catalogue_entries_are_refused(tmp_path: Path, mutate: Any) -> None:
    config = _load_config()
    mutate(config)
    path = tmp_path / "message-types.yaml"
    _write_catalogue(path, config)

    with pytest.raises(ValueError, match="^Invalid message catalogue$"):
        load_message_types(path, CONTRACTS)


@pytest.mark.parametrize(
    "duplicate",
    [
        lambda config: config["messageTypes"].append(copy.deepcopy(config["messageTypes"][0])),
        lambda config: config["messageTypes"][1].update(name="partner-request"),
    ],
)
def test_duplicate_types_and_names_are_refused(tmp_path: Path, duplicate: Any) -> None:
    config = _load_config()
    duplicate(config)
    path = tmp_path / "message-types.yaml"
    _write_catalogue(path, config)

    with pytest.raises(ValueError, match="^Invalid message catalogue$"):
        load_message_types(path, CONTRACTS)


@pytest.mark.parametrize(
    ("schema_change", "config_change"),
    [
        (
            lambda schema: schema.update({"$id": "urn:schema:other:1"}),
            lambda entry: None,
        ),
        (
            lambda schema: schema.update(
                {"$schema": "https://json-schema.org/draft/2019-09/schema"}
            ),
            lambda entry: None,
        ),
        (
            lambda schema: schema.update(
                {"$schema": "https://json-schema.org/draft/2020-12/schema", "type": "unknown"}
            ),
            lambda entry: None,
        ),
    ],
)
def test_invalid_payload_schemas_are_refused(
    tmp_path: Path, schema_change: Any, config_change: Any
) -> None:
    contracts = tmp_path / "contracts"
    shutil.copytree(CONTRACTS / "exchange", contracts / "exchange")
    shutil.copy2(CONTRACTS / "common.schema.json", contracts / "common.schema.json")
    config = _load_config()
    entry = config["messageTypes"][0]
    config_change(entry)
    schema_path = contracts / "exchange" / entry["schema"]
    schema = json.loads(schema_path.read_text(encoding="utf-8"))
    schema_change(schema)
    schema_path.write_text(json.dumps(schema), encoding="utf-8")
    path = tmp_path / "message-types.yaml"
    _write_catalogue(path, config)

    with pytest.raises(ValueError, match="^Invalid message catalogue$"):
        load_message_types(path, contracts)


def test_message_type_is_immutable() -> None:
    catalogue = load_message_types(CONFIG, CONTRACTS)
    message = catalogue.type("org.example.exchange.partner-request.v1")

    with pytest.raises((AttributeError, TypeError)):
        message.name = "changed"  # type: ignore[misc]


def test_release_contract_version_is_independent_of_message_major_version(
    tmp_path: Path,
) -> None:
    config = _load_config()
    config["messageTypes"][0]["releaseContract"] = "partner-request@9"
    path = tmp_path / "message-types.yaml"
    _write_catalogue(path, config)

    catalogue = load_message_types(path, CONTRACTS)

    assert (
        catalogue.type("org.example.exchange.partner-request.v1").release_contract
        == "partner-request@9"
    )
