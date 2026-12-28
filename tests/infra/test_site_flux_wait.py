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
PLATFORM_SCRIPT = """
source "$1"
RG_SITE=rg-test
CP_NAME_PREFIX=cp
CP_RUN_ID=r1a2b3c
SITE_FLUX_VERIFICATION_FAILED=false
if site_flux_platform_settled; then status=0; else status=$?; fi
printf '%s %s %s\\n' "$status" "$SITE_FLUX_VERIFICATION_FAILED" "${SITE_VERIFICATION_SINCE:-none}"
"""


def _configuration(
    state: str,
    reason: str | None = None,
    *,
    kind: str = "OCIRepository",
    condition: str = "Ready",
    name: str = "platform",
) -> dict[str, object]:
    statuses: list[dict[str, object]] = []
    if reason is not None:
        statuses.append(
            {
                "kind": kind,
                "name": name,
                "namespace": "flux-system",
                "complianceState": state,
                "statusConditions": [{"type": condition, "status": "False", "reason": reason}],
            }
        )
    return {"name": name, "complianceState": state, "statuses": statuses}


def _settle(
    tmp_path: Path,
    configurations: list[dict[str, object]],
    grace: str,
    *,
    platform_only: bool = False,
) -> list[str]:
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
        [
            "bash",
            "-c",
            PLATFORM_SCRIPT if platform_only else SCRIPT,
            "bash",
            str(COMMANDS / "_site.sh"),
        ],
        capture_output=True,
        check=False,
        text=True,
        env=env,
        timeout=60,
    )
    assert result.returncode == 0, result.stderr
    return result.stdout.splitlines()[-1].split()


def test_wait_ends_when_every_configuration_is_compliant(tmp_path: Path) -> None:
    configurations = [_configuration("Compliant"), _configuration("Compliant")]
    assert _settle(tmp_path, configurations, "600") == ["0", "false", "none"]


def test_platform_wait_ignores_release_compliance_and_verification_errors(
    tmp_path: Path,
) -> None:
    configurations = [
        _configuration("Compliant"),
        _configuration("Non-Compliant", "VerificationError", name="release-decision-service"),
    ]
    assert _settle(tmp_path, configurations, "0", platform_only=True) == [
        "0",
        "false",
        "none",
    ]


def test_platform_wait_ends_early_after_a_lasting_verification_error(
    tmp_path: Path,
) -> None:
    configurations = [_configuration("Non-Compliant", "VerificationError")]
    status, failed, since = _settle(tmp_path, configurations, "0", platform_only=True)
    assert (status, failed) == ("0", "true")
    assert since.isdigit()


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


def test_failure_summary_masks_untrusted_fields() -> None:
    configurations = [
        _configuration("Pending", "host-10.42.0.9", kind="user@example.test"),
    ]
    result = subprocess.run(
        [
            "bash",
            "-c",
            'source "$1"; site_flux_summary <<<"$FAKE_FLUX"',
            "bash",
            str(COMMANDS / "_site.sh"),
        ],
        capture_output=True,
        check=False,
        text=True,
        env=os.environ | {"FAKE_FLUX": json.dumps(configurations)},
        timeout=10,
    )
    assert result.returncode == 0, result.stderr
    assert "<email> host-<ip>" in result.stdout
    assert "user@example.test" not in result.stdout
    assert "10.42.0.9" not in result.stdout


@pytest.mark.parametrize("remove_on_failure", [None, "true", "false"])
def test_failure_report_and_cleanup_get_a_fresh_30_minute_deadline(
    remove_on_failure: str | None,
) -> None:
    script = """
source "$1"
SITE_CREATED=true
CP_DEADLINE=1
CP_MAX_END_EPOCH=1
site_report_failure() {
  echo failure-report
  (( CP_DEADLINE - SECONDS >= 1790 && CP_MAX_END_EPOCH - $(date +%s) >= 1790 )) ||
    { echo invalid-budget >&2; return 1; }
}
site_remove_run() {
  echo removed
  (( CP_DEADLINE - SECONDS >= 1790 && CP_MAX_END_EPOCH - $(date +%s) >= 1790 )) ||
    { echo invalid-budget >&2; return 1; }
}
site_on_exit 1
printf '%s\\n' "$((CP_DEADLINE - SECONDS))"
"""
    env = dict(os.environ)
    env.pop("CP_SITE_REMOVE_ON_FAILURE", None)
    if remove_on_failure is not None:
        env["CP_SITE_REMOVE_ON_FAILURE"] = remove_on_failure
    result = subprocess.run(
        ["bash", "-c", script, "bash", str(COMMANDS / "_site.sh")],
        capture_output=True,
        check=False,
        text=True,
        env=env,
    )
    assert result.returncode == 0, result.stderr
    assert "invalid-budget" not in result.stderr
    lines = result.stdout.splitlines()
    assert lines[0] == "failure-report"
    assert ("removed" in lines) == (remove_on_failure != "false")
    assert 1790 <= int(lines[-1]) <= 1800


def test_site_up_fails_when_the_wait_ended_on_a_verification_error() -> None:
    source = (COMMANDS / "site-up.sh").read_text(encoding="utf-8")
    assert "cp_deadline 0" in source
    assert 'site_wait "Flux platform configuration to become Compliant"' in source
    assert 'site_wait "Flux configurations to become Compliant" site_flux_settled' in source
    assert 'if [ "$SITE_FLUX_VERIFICATION_FAILED" = true ]; then' in source


@pytest.mark.parametrize(
    "phase",
    [
        "wait for Azure Arc connection",
        "wait for Flux platform compliance",
        "wait for Flux compliance",
    ],
)
def test_site_wait_propagates_resumable_stop(phase: str) -> None:
    source = (COMMANDS / "site-up.sh").read_text(encoding="utf-8")
    site_wait = source.split("site_wait() {", 1)[1].split("\nsite_write_run_secret()", 1)[0]
    script = f"""
site_wait() {{{site_wait}
cp_wait_progress() {{ printf '%s %s %s\\n' "$@"; return 75; }}
SITE_PHASE="$1"
site_wait "$SITE_PHASE" true
"""
    result = subprocess.run(
        ["bash", "-c", script, "bash", phase],
        capture_output=True,
        check=False,
        text=True,
    )
    assert result.returncode == 75
    assert phase in result.stdout
    assert "1200 true" in result.stdout


def test_site_up_wait_uses_tier_a_conflict_rule() -> None:
    source = (COMMANDS / "site-up.sh").read_text(encoding="utf-8")
    site_wait = source.split("site_wait() {", 1)[1].split("\nsite_write_run_secret()", 1)[0]
    script = f"""
source "$1"
site_wait() {{{site_wait}
probe() {{ echo 'ERROR: (Conflict) Resource already exists' >&2; return 2; }}
site_wait "site up" probe
"""
    result = subprocess.run(
        ["bash", "-c", script, "bash", str(COMMANDS / "_site.sh")],
        capture_output=True,
        check=False,
        text=True,
    )
    assert result.returncode == 1
    assert result.stderr.count("probe failed") == 1
