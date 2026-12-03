from __future__ import annotations

import re
from datetime import date
from pathlib import Path
from typing import Any

import pytest
from critical_path.core.configuration import load_yaml

ROOT = Path(__file__).resolve().parents[2]
SECTIONS = (
    "tools",
    "platform",
    "cloudZone",
    "site",
    "cluster",
    "thirdParty",
    "models",
    "azureLocal",
)
TIERS = {"tier-0", "tier-a", "tier-b", "tier-c"}


@pytest.fixture(scope="module")
def bom() -> dict[str, Any]:
    return load_yaml(ROOT / "infra/bom.yaml")


def test_bill_of_materials_has_all_sections_and_valid_entries(bom: dict[str, Any]) -> None:
    assert tuple(bom) == SECTIONS
    for section in SECTIONS:
        entries = bom[section]
        assert isinstance(entries, list)
        names: set[str] = set()
        for entry in entries:
            assert isinstance(entry, dict)
            assert {"name", "version", "source", "supportEnd", "owner", "validatedIn"} <= set(entry)
            assert set(entry) <= {
                "name",
                "version",
                "source",
                "digest",
                "supportEnd",
                "owner",
                "validatedIn",
            }
            assert all(
                isinstance(entry[key], str) and entry[key] for key in ("name", "source", "owner")
            )
            assert str(entry["version"])
            assert entry["name"] not in names
            names.add(entry["name"])
            support_end = entry["supportEnd"]
            assert support_end == "unknown" or isinstance(support_end, date)
            assert isinstance(entry["validatedIn"], list)
            assert entry["validatedIn"]
            assert set(entry["validatedIn"]) <= TIERS
            if "digest" in entry:
                assert re.fullmatch(r"sha256:[0-9a-fA-F]{64}", entry["digest"])


def test_image_digests_are_recorded_in_bill_of_materials(bom: dict[str, Any]) -> None:
    recorded = {
        entry["digest"].lower()
        for section in SECTIONS
        for entry in bom[section]
        if "digest" in entry
    }
    files = [
        *ROOT.joinpath("deploy").rglob("*.yaml"),
        *ROOT.joinpath("infra").rglob("*.bicep"),
        *ROOT.joinpath("infra").rglob("*.bicepparam"),
    ]
    for path in files:
        for digest in re.findall(r"@sha256:([0-9a-fA-F]{64})", path.read_text(encoding="utf-8")):
            assert f"sha256:{digest.lower()}" in recorded, path


def test_gpu_driver_and_toolkit_versions_are_recorded(bom: dict[str, Any]) -> None:
    site = {entry["name"]: entry["version"] for entry in bom["site"]}
    assert site["linux-modules-nvidia-580-server for running azure kernel"] == "580.173.02"
    for package in (
        "nvidia-utils-580-server",
        "nvidia-compute-utils-580-server",
        "libnvidia-compute-580-server",
    ):
        assert site[package] == "580.173.02-0ubuntu0.24.04.1"
    for package in (
        "nvidia-container-toolkit",
        "nvidia-container-toolkit-base",
        "libnvidia-container-tools",
        "libnvidia-container1",
    ):
        assert site[package] == "1.20.2-1"
