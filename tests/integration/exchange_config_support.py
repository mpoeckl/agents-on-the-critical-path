"""Build isolated exchange configuration for section 7.7 integration tests."""

import shutil
from dataclasses import dataclass
from pathlib import Path

import yaml
from critical_path.exchange.catalogue import MessageCatalogue, load_message_types
from critical_path.exchange.release import ReleaseContract, load_release_contracts

ROOT = Path(__file__).resolve().parents[2]


@dataclass(frozen=True)
class ExchangeConfiguration:
    """Provide a catalogue and releases for one test's recipient."""

    catalogue: MessageCatalogue
    contracts: dict[str, ReleaseContract]
    partner: str


def exchange_configuration(
    tmp_path: Path,
    *,
    partner: str,
    code: str = "C-12",
    volume_limit: int | None = None,
    more_partners: tuple[str, ...] = (),
) -> ExchangeConfiguration:
    """Add test-specific release values without changing repository configuration."""
    exchange = tmp_path / "exchange"
    releases = tmp_path / "release-contracts"
    tmp_path.mkdir(parents=True, exist_ok=True)
    shutil.copytree(ROOT / "config" / "exchange", exchange)
    shutil.copytree(ROOT / "config" / "release-contracts", releases)

    lists_path = releases / "code-lists.yaml"
    lists = yaml.safe_load(lists_path.read_text(encoding="utf-8"))
    released_partners = lists["codeLists"]["released-partners"]
    for recipient in (partner, *more_partners):
        if recipient not in released_partners:
            released_partners.append(recipient)
    released_codes = lists["codeLists"]["released-codes"]
    if code not in released_codes:
        released_codes.append(code)
    lists_path.write_text(yaml.safe_dump(lists, sort_keys=False), encoding="utf-8")

    if volume_limit is not None:
        contract_path = releases / "partner-request-1.yaml"
        contract = yaml.safe_load(contract_path.read_text(encoding="utf-8"))
        contract["volumeLimit"]["perRecipientPerDay"] = volume_limit
        contract_path.write_text(yaml.safe_dump(contract, sort_keys=False), encoding="utf-8")

    catalogue = load_message_types(exchange / "message-types.yaml", ROOT / "contracts")
    return ExchangeConfiguration(catalogue, load_release_contracts(releases, catalogue), partner)
