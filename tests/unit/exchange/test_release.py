import copy
import shutil
from dataclasses import replace
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

import pytest
import yaml
from critical_path.core.errors import ContentFreeError
from critical_path.exchange.catalogue import load_message_types
from critical_path.exchange.release import (
    FieldRule,
    ReleaseRefused,
    build_data,
    check_release,
    load_release_contracts,
    recipient_of,
)

ROOT = Path(__file__).parents[3]
CONFIG = ROOT / "config/release-contracts"
CATALOGUE = load_message_types(ROOT / "config/exchange/message-types.yaml", ROOT / "contracts")
NOW = datetime(2026, 12, 2, 6, 0, tzinfo=UTC)
REF = "ref-00000000000000000000000000"
DEC = "dec-00000000000000000000000000"
PARTNER = {
    "requestRef": REF,
    "partner": "partner-017",
    "code": "C-12",
    "value": 2,
    "dueDate": "2026-12-04",
}
NOTIFICATION = {
    "recipient": "HelloApprover",
    "decisionId": DEC,
    "deadline": "2026-12-03T06:00:00Z",
}


class References:
    def __init__(self, entries: dict[tuple[str, str], str]) -> None:
        self.entries = entries

    def recipient_of(self, reference: str, message_type: str) -> str | None:
        return self.entries.get((reference, message_type))


@pytest.fixture
def contracts() -> Any:
    return load_release_contracts(CONFIG, CATALOGUE)


def _check(contract: Any, data: dict[str, Any], **overrides: Any) -> None:
    recipient = "partner-017" if contract.name == "partner-request" else "notification-service"
    reference = data.get("requestRef", data.get("decisionId"))
    options = {
        "recipient": recipient,
        "data_class": contract.resulting_data_class,
        "references": References({(reference, contract.message_type): recipient}),
        "now": NOW,
        "sent_today": 0,
    }
    options.update(overrides)
    check_release(contract, data, **options)


def test_repository_contracts_load(contracts: Any) -> None:
    assert set(contracts) == {"partner-request@1", "notification-request@1"}
    assert contracts["partner-request@1"].review_by == date(2027, 6, 30)
    assert contracts["partner-request@1"].fields["value"].source == "request.quantity"


@pytest.mark.parametrize(
    "mutate",
    [
        lambda c: c.pop("recipient"),
        lambda c: c.update(unknown="secret"),
        lambda c: c.update(messageType="org.example.exchange.partner-report.v1"),
        lambda c: c.update(messageType="org.example.exchange.unknown.v1"),
        lambda c: c.update(schema="urn:schema:other:1"),
        lambda c: c.update(resultingDataClass="DC1"),
        lambda c: c.update(direction="cloud-to-local"),
        lambda c: c.update(reviewBy="not a date"),
        lambda c: c["fields"].pop("dueDate"),
        lambda c: c["fields"]["code"].update(kind="text"),
        lambda c: c["fields"]["code"].update(minimum=1),
        lambda c: c["fields"]["code"].update(codeList="missing"),
        lambda c: c["fields"]["requestRef"].update(releasedTo="other"),
        lambda c: c["fields"]["value"].update(minimum=True),
        lambda c: c["fields"]["value"].update(minimum=101),
        lambda c: c["fields"]["dueDate"].update(windowDays=-1),
        lambda c: c["recipients"].update(codeList="missing"),
        lambda c: c.update(recipient="partner"),
        lambda c: c.update(forbidden=[]),
        lambda c: c["combinations"].update(forbidden=[["partner", "unknown"]]),
        lambda c: c["volumeLimit"].update(perRecipientPerDay=0),
        lambda c: c.update(approvedBy=[]),
        lambda c: c.update(version=2),
    ],
)
def test_invalid_contracts_are_refused(tmp_path: Path, mutate: Any) -> None:
    shutil.copytree(CONFIG, tmp_path / "releases")
    path = tmp_path / "releases/partner-request-1.yaml"
    config = yaml.safe_load(path.read_text(encoding="utf-8"))
    mutate(config)
    path.write_text(yaml.safe_dump(config), encoding="utf-8")
    with pytest.raises(ValueError, match="^Invalid release contract configuration$"):
        load_release_contracts(path.parent, CATALOGUE)


def test_missing_contract_and_invalid_code_lists_are_refused(tmp_path: Path) -> None:
    shutil.copytree(CONFIG, tmp_path / "releases")
    path = tmp_path / "releases"
    (path / "notification-request-1.yaml").unlink()
    with pytest.raises(ValueError, match="^Invalid release contract configuration$"):
        load_release_contracts(path, CATALOGUE)
    shutil.copy2(CONFIG / "notification-request-1.yaml", path)
    (path / "code-lists.yaml").write_text("codeLists: {released-partners: []}", encoding="utf-8")
    with pytest.raises(ValueError, match="^Invalid release contract configuration$"):
        load_release_contracts(path, CATALOGUE)


def test_contract_version_independent_of_type_version(tmp_path: Path) -> None:
    shutil.copytree(CONFIG, tmp_path / "releases")
    path = tmp_path / "releases/partner-request-1.yaml"
    config = yaml.safe_load(path.read_text(encoding="utf-8"))
    config["version"] = 9
    path.write_text(yaml.safe_dump(config), encoding="utf-8")
    catalogue_data = yaml.safe_load(
        (ROOT / "config/exchange/message-types.yaml").read_text(encoding="utf-8")
    )
    catalogue_data["messageTypes"][0]["releaseContract"] = "partner-request@9"
    catalogue_path = tmp_path / "catalogue.yaml"
    catalogue_path.write_text(yaml.safe_dump(catalogue_data), encoding="utf-8")
    catalogue = load_message_types(catalogue_path, ROOT / "contracts")
    assert "partner-request@9" in load_release_contracts(path.parent, catalogue)


def test_shared_reference_cannot_hide_an_outbound_type(tmp_path: Path) -> None:
    shutil.copytree(CONFIG, tmp_path / "releases")
    (tmp_path / "releases/notification-request-1.yaml").unlink()
    catalogue_data = yaml.safe_load(
        (ROOT / "config/exchange/message-types.yaml").read_text(encoding="utf-8")
    )
    catalogue_data["messageTypes"][1]["releaseContract"] = "partner-request@1"
    catalogue_path = tmp_path / "catalogue.yaml"
    catalogue_path.write_text(yaml.safe_dump(catalogue_data), encoding="utf-8")
    catalogue = load_message_types(catalogue_path, ROOT / "contracts")
    with pytest.raises(ValueError, match="^Invalid release contract configuration$"):
        load_release_contracts(tmp_path / "releases", catalogue)


@pytest.mark.parametrize(
    ("name", "record", "data", "recipient"),
    [
        (
            "partner-request@1",
            {
                "request": {
                    "requestRef": REF,
                    "partner": "partner-017",
                    "code": "C-12",
                    "quantity": 2,
                    "dueDate": "2026-12-04",
                }
            },
            PARTNER,
            "partner-017",
        ),
        (
            "notification-request@1",
            {
                "decision": {
                    "notificationRecipient": "notification-service",
                    "approverRole": "HelloApprover",
                    "decisionId": DEC,
                    "deadline": "2026-12-03T06:00:00Z",
                }
            },
            NOTIFICATION,
            "notification-service",
        ),
    ],
)
def test_mapping_and_valid_messages(
    contracts: Any, name: str, record: dict[str, Any], data: dict[str, Any], recipient: str
) -> None:
    contract = contracts[name]
    assert build_data(contract, record) == data
    assert recipient_of(contract, record) == recipient
    _check(contract, data)
    with pytest.raises(ReleaseRefused) as exc:
        build_data(contract, {})
    assert exc.value.code == "refused:release-field"
    with pytest.raises(ReleaseRefused) as exc:
        recipient_of(contract, {})
    assert exc.value.code == "refused:release-field"


@pytest.mark.parametrize(
    ("change", "code"),
    [
        (lambda data: data.update(note="unreleased content"), "refused:release-field"),
        (lambda data: data.pop("dueDate"), "refused:release-field"),
        (lambda data: data.update(code="C-99"), "refused:release-value"),
        (lambda data: data.update(code=["C-12"]), "refused:release-value"),
        (lambda data: data.update(value=101), "refused:release-value"),
        (lambda data: data.update(value=True), "refused:release-value"),
        (lambda data: data.update(value=1.5), "refused:release-value"),
        (lambda data: data.update(dueDate="2027-01-02"), "refused:release-value"),
        (lambda data: data.update(dueDate="2026-12-01"), "refused:release-value"),
        (lambda data: data.update(dueDate="not a date"), "refused:release-value"),
        (lambda data: data.update(requestRef="internal"), "refused:release-reference"),
    ],
)
def test_refused_fields_and_values(contracts: Any, change: Any, code: str) -> None:
    data = copy.deepcopy(PARTNER)
    change(data)
    with pytest.raises(ReleaseRefused) as exc:
        _check(contracts["partner-request@1"], data)
    assert isinstance(exc.value, ContentFreeError)
    assert exc.value.code == code
    assert "unreleased content" not in str(exc.value)


def test_recipient_reference_class_volume_and_combinations(contracts: Any) -> None:
    contract = contracts["partner-request@1"]
    cases = [
        ({"recipient": "not-released"}, "refused:release-recipient"),
        ({"data_class": "DC1"}, "refused:release-class"),
        ({"sent_today": 200}, "refused:release-volume"),
        ({"references": References({})}, "refused:release-reference"),
        (
            {"references": References({(REF, contract.message_type): "another"})},
            "refused:release-reference",
        ),
    ]
    for options, code in cases:
        with pytest.raises(ReleaseRefused) as exc:
            _check(contract, PARTNER, **options)
        assert exc.value.code == code
    with pytest.raises(ReleaseRefused) as exc:
        _check(contract, {**PARTNER, "partner": "partner-018"})
    assert exc.value.code == "refused:release-recipient"
    partner_list = {
        "released-partners": ("partner-017", "partner-018"),
        "released-codes": ("C-12",),
    }
    contract = replace(contract, code_lists=partner_list)
    with pytest.raises(ReleaseRefused) as exc:
        _check(contract, {**PARTNER, "partner": "partner-018"})
    assert exc.value.code == "refused:release-recipient"
    contract = replace(contract, forbidden_combinations=(("partner", "code"),))
    with pytest.raises(ReleaseRefused) as exc:
        _check(contract, PARTNER)
    assert exc.value.code == "refused:release-combination"


@pytest.mark.parametrize("deadline", ["2027-01-02T06:00:01Z", "2026-12-01T06:00:00Z", 5])
def test_notification_date_time_refused(contracts: Any, deadline: Any) -> None:
    with pytest.raises(ReleaseRefused) as exc:
        _check(contracts["notification-request@1"], {**NOTIFICATION, "deadline": deadline})
    assert exc.value.code == "refused:release-value"


def test_enumeration_value(contracts: Any) -> None:
    contract = contracts["partner-request@1"]
    fields = dict(contract.fields)
    fields["code"] = FieldRule(kind="enumeration", source="request.code", values=("C-12",))
    contract = replace(contract, fields=fields)
    _check(contract, PARTNER)
    with pytest.raises(ReleaseRefused) as exc:
        _check(contract, {**PARTNER, "code": "C-99"})
    assert exc.value.code == "refused:release-value"


def test_loaded_combination_and_enumeration_rules(tmp_path: Path) -> None:
    shutil.copytree(CONFIG, tmp_path / "releases")
    path = tmp_path / "releases/partner-request-1.yaml"
    config = yaml.safe_load(path.read_text(encoding="utf-8"))
    config["fields"]["code"] = {
        "kind": "enumeration",
        "source": "request.code",
        "values": ["C-12"],
    }
    config["combinations"]["forbidden"] = [["partner", "code"]]
    path.write_text(yaml.safe_dump(config), encoding="utf-8")
    contract = load_release_contracts(path.parent, CATALOGUE)["partner-request@1"]
    assert contract.fields["code"].values == ("C-12",)
    with pytest.raises(ReleaseRefused) as exc:
        _check(contract, PARTNER)
    assert exc.value.code == "refused:release-combination"


def test_release_is_independent_of_schema_validation(contracts: Any) -> None:
    contract = contracts["partner-request@1"]
    validator = CATALOGUE.validator(contract.message_type)
    not_released = {**PARTNER, "value": 101}
    assert validator.is_valid(not_released)
    with pytest.raises(ReleaseRefused) as exc:
        _check(contract, not_released)
    assert exc.value.code == "refused:release-value"
    different_prefix = {**PARTNER, "requestRef": DEC}
    assert not validator.is_valid(different_prefix)
    _check(contract, different_prefix)
