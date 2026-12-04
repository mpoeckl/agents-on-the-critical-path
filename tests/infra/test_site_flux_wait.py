"""Tests for the Flux wait of site-up."""

# ruff: noqa: S603, S607

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
COMMANDS = ROOT / "scripts/azure-ops.d"
FAKE_AZ = """#!/usr/bin/env bash
if [ "$1 $2 $3" = "k8s-configuration flux list" ]; then
  printf '%s\\n' "$FAKE_FLUX"
fi
"""
SCRIPT = """
source "$1"
RG_SITE=rg-test
CP_NAME_PREFIX=cp
CP_RUN_ID=r1a2b3c
SITE_FLUX_VERIFICATION_FAILED=false
if site_flux_settled; then status=0; else status=$?; fi
printf '%s %s %s\\n' "$status" "$SITE_FLUX_VERIFICATION_FAILED" "${SITE_VERIFICATION_SINCE:-none}"
"""


def _configuration(
    state: str,
    reason: str | None = None,
    *,
    kind: str = "OCIRepository",
    condition: str = "Ready",
) -> dict[str, object]:
    statuses: list[dict[str, object]] = []
    if reason is not None:
        statuses.append(
            {
                "kind": kind,
                "name": "platform",
                "namespace": "flux-system",
                "complianceState": state,
                "statusConditions": [{"type": condition, "status": "False", "reason": reason}],
            }
        )
    return {"name": "platform", "complianceState": state, "statuses": statuses}


def _settle(tmp_path: Path, configurations: list[dict[str, object]], grace: str) -> list[str]:
    az = tmp_path / "az"
    az.write_text(FAKE_AZ, encoding="utf-8")
    az.chmod(0o755)
    env = {
        **os.environ,
        "FAKE_FLUX": json.dumps(configurations),
        "SITE_VERIFICATION_GRACE": grace,
        "PATH": f"{tmp_path}:{os.environ['PATH']}",
    }
    result = subprocess.run(
        ["bash", "-c", SCRIPT, "bash", str(COMMANDS / "_site.sh")],
        capture_output=True,
        check=False,
        text=True,
        env=env,
        timeout=60,
    )
    assert result.returncode == 0, result.stderr
    return result.stdout.split()


def test_wait_ends_when_every_configuration_is_compliant(tmp_path: Path) -> None:
    configurations = [_configuration("Compliant"), _configuration("Compliant")]
    assert _settle(tmp_path, configurations, "600") == ["0", "false", "none"]


@pytest.mark.parametrize("reason", [None, "ArtifactFailed"])
def test_wait_continues_while_configurations_are_not_compliant(
    tmp_path: Path, reason: str | None
) -> None:
    configurations = [_configuration("Compliant"), _configuration("Non-Compliant", reason)]
    assert _settle(tmp_path, configurations, "0") == ["1", "false", "none"]


def test_wait_continues_during_the_grace_period_of_a_verification_error(tmp_path: Path) -> None:
    configurations = [_configuration("Non-Compliant", "VerificationError")]
    status, failed, since = _settle(tmp_path, configurations, "600")
    assert (status, failed) == ("1", "false")
    assert since.isdigit()


def test_wait_ends_early_after_a_lasting_verification_error(tmp_path: Path) -> None:
    configurations = [_configuration("Non-Compliant", "VerificationError")]
    status, failed, since = _settle(tmp_path, configurations, "0")
    assert (status, failed) == ("0", "true")
    assert since.isdigit()


@pytest.mark.parametrize(
    ("kind", "condition"), [("OCIRepository", "SourceVerified"), ("OciRepository", "Ready")]
)
def test_wait_ends_early_on_a_verification_error_of_any_reported_condition(
    tmp_path: Path, kind: str, condition: str
) -> None:
    configurations = [
        _configuration("Non-Compliant", "VerificationError", kind=kind, condition=condition)
    ]
    status, failed, _since = _settle(tmp_path, configurations, "0")
    assert (status, failed) == ("0", "true")


def test_failure_summary_names_kinds_and_reasons_without_messages(tmp_path: Path) -> None:
    configurations = [
        {
            "name": "platform",
            "complianceState": "Compliant",
            "statuses": [
                {"kind": "OCIRepository", "complianceState": "Compliant"},
                {"kind": "Kustomization", "complianceState": "Compliant"},
            ],
        },
        {
            "name": "release-decision-service",
            "complianceState": "Non-Compliant",
            "statuses": [
                {
                    "kind": "OCIRepository",
                    "complianceState": "Non-Compliant",
                    "statusConditions": [
                        {
                            "type": "Ready",
                            "status": "False",
                            "reason": "VerificationError",
                            "message": "no matching signatures for registry.example.test",
                        }
                    ],
                },
                {
                    "kind": "Kustomization",
                    "complianceState": "Non-Compliant",
                    "statusConditions": [{"type": "Ready", "reason": "ArtifactFailed"}],
                },
                {"kind": "Kustomization", "complianceState": "Pending"},
            ],
        },
        {"name": "release-tool-gateway", "complianceState": "Pending"},
    ]
    script = 'source "$1"\nsite_flux_summary <<<"$FAKE_FLUX"\n'
    result = subprocess.run(
        ["bash", "-c", script, "bash", str(COMMANDS / "_site.sh")],
        capture_output=True,
        check=False,
        text=True,
        env={**os.environ, "FAKE_FLUX": json.dumps(configurations)},
        timeout=60,
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines() == [
        "Flux platform: Compliant (2 objects)",
        "Flux release-decision-service: Non-Compliant (3 objects; not compliant: "
        "Kustomization ArtifactFailed, Kustomization without Ready reason, "
        "OCIRepository VerificationError)",
        "Flux release-tool-gateway: Pending (0 objects)",
    ]
    assert "registry.example.test" not in result.stdout


def test_site_up_fails_when_the_wait_ended_on_a_verification_error() -> None:
    source = (COMMANDS / "site-up.sh").read_text(encoding="utf-8")
    assert 'cp_wait "Flux configurations to become Compliant" 2400 site_flux_settled' in source
    assert 'if [ "$SITE_FLUX_VERIFICATION_FAILED" = true ]; then' in source
