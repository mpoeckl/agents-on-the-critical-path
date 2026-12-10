from __future__ import annotations

import re
from datetime import date
from pathlib import Path
from typing import Any

import pytest
import yaml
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
UNVALIDATED_ENTRIES = {
    "AKS Arc monitoring extension (Microsoft.AKSArc.AzureMonitor)",
    "Azure Policy extension (microsoft.policyinsights)",
    "Qwen2.5-7B-Instruct",
}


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
                "mirror",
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
            assert entry["validatedIn"] or entry["name"] in UNVALIDATED_ENTRIES
            assert set(entry["validatedIn"]) <= TIERS
            if "digest" in entry:
                assert re.fullmatch(r"sha256:[0-9a-fA-F]{64}", entry["digest"])
            if "mirror" in entry:
                assert section == "thirdParty"
                assert re.fullmatch(r"thirdparty/[a-z0-9][a-z0-9._/-]*", entry["mirror"])
                assert "digest" in entry
                assert not entry["source"].startswith("https://")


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
        ROOT / "src/services/Dockerfile",
        ROOT / "tests/tier_a/Dockerfile",
    ]
    for path in files:
        for digest in re.findall(r"@sha256:([0-9a-fA-F]{64})", path.read_text(encoding="utf-8")):
            assert f"sha256:{digest.lower()}" in recorded, path


def test_python_image_stages_match_bill_of_materials(bom: dict[str, Any]) -> None:
    entry = next(
        entry
        for entry in bom["thirdParty"]
        if entry["name"] == "Python 3.12 slim base image on Debian 13"
    )
    reference = f"{entry['source'].removeprefix('docker.io/library/')}@{entry['digest']}"
    assert entry["source"].endswith(f":{entry['version']}")
    for path in (ROOT / "src/services/Dockerfile", ROOT / "tests/tier_a/Dockerfile"):
        stages = [
            line.split()[1]
            for line in path.read_text(encoding="utf-8").splitlines()
            if line.startswith("FROM ")
        ]
        assert stages == [reference, reference], path


def test_dated_support_ends_have_source_comments() -> None:
    lines = (ROOT / "infra/bom.yaml").read_text(encoding="utf-8").splitlines()
    entries = [index for index, line in enumerate(lines) if line.lstrip().startswith("- name:")]
    for position, start in enumerate(entries):
        end = entries[position + 1] if position + 1 < len(entries) else len(lines)
        if any(re.match(r"\s+supportEnd: \d{4}-\d{2}-\d{2}$", line) for line in lines[start:end]):
            assert start > 0
            assert re.match(r"\s*# Support end: https://\S+", lines[start - 1]), lines[start]


def test_gpu_driver_and_toolkit_versions_are_recorded(bom: dict[str, Any]) -> None:
    site = {entry["name"]: entry["version"] for entry in bom["site"]}
    assert site["GPU site agent VM size"] == "Standard_NC24ads_A100_v4"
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


def test_tier_b_site_versions_are_pinned_to_the_bill_of_materials(bom: dict[str, Any]) -> None:
    versions = {entry["name"]: entry["version"] for entry in bom["azureLocal"]}
    assert versions["AKS on Azure Local Kubernetes"] == "1.33.5"
    assert versions["Azure Arc networking extension"] == "0.2.15"
    assert versions["WindowsAgent.SqlServer extension"] == "1.1.3518.465"


def test_site_policy_and_flux_versions_match_the_bill_of_materials(
    bom: dict[str, Any],
) -> None:
    versions = {entry["name"]: entry["version"] for entry in bom["cluster"]}
    expected = {
        "fluxExtensionVersion": versions["Azure Arc Flux extension (microsoft.flux)"],
        "policyExtensionVersion": versions["Azure Policy extension (microsoft.policyinsights)"],
    }
    parameter_files = (
        "infra/local-zone/example.bicepparam",
        "infra/sites/azure-local/example.bicepparam",
        "infra/sites/cloud/test.bicepparam",
        "infra/sites/cloud/gpu.bicepparam",
        "infra/sites/cloud/fidelity.bicepparam",
    )
    for relative_path in parameter_files:
        path = ROOT / relative_path
        assignments = dict(
            re.findall(
                r"^param (fluxExtensionVersion|policyExtensionVersion) = '([^']*)'$",
                path.read_text(encoding="utf-8"),
                re.MULTILINE,
            )
        )
        assert assignments == expected, relative_path


def test_site_registry_references_match_mirrored_bom_entries(bom: dict[str, Any]) -> None:
    mirrors = {entry["mirror"]: entry["digest"] for entry in bom["thirdParty"] if "mirror" in entry}
    assert len(mirrors) == sum("mirror" in entry for entry in bom["thirdParty"])
    prefix = "${SITE_REGISTRY}/thirdparty/"
    found: list[tuple[str, str]] = []

    def visit(value: Any) -> None:
        if isinstance(value, dict):
            for key, item in value.items():
                if (
                    key in {"image", "repository", "newName", "url"}
                    and isinstance(item, str)
                    and item.removeprefix("oci://").startswith(prefix)
                ):
                    reference = item.removeprefix("oci://")
                    if "@" in reference:
                        reference, digest = reference.split("@", 1)
                    elif key == "url":
                        digest = value["ref"]["digest"]
                    else:
                        digest = value["digest"]
                    found.append((reference.removeprefix("${SITE_REGISTRY}/"), digest))
                else:
                    visit(item)
        elif isinstance(value, list):
            for item in value:
                visit(item)

    for path in ROOT.joinpath("deploy").rglob("*.yaml"):
        for document in yaml.safe_load_all(path.read_text(encoding="utf-8")):
            visit(document)
    assert found
    for repository, digest in found:
        assert mirrors[repository] == digest
