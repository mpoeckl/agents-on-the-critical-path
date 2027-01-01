"""Tests for the global name availability check of the deployment preflight."""

# ruff: noqa: S603, S607

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
LIBRARY = ROOT / "scripts/azure-ops.d/lib.sh"
TYPE = "Microsoft.CognitiveServices/accounts"
NAME = "oai-cp-test1234"
RESOURCE_ID = f"/subscriptions/test-subscription/resourceGroups/rg-test/providers/{TYPE}/{NAME}"
NAME_CHECK = f"cp_deployment_name_available test-subscription {TYPE} {NAME}"
PREFLIGHT = "cp_deployment_soft_delete_preflight rg-test main.bicep parameters.json swedencentral"
REFUSED = (
    'ERROR: Forbidden({"error":{"code":"AuthorizationFailed","message":"The client has no '
    "authorization to perform action "
    "'Microsoft.CognitiveServices/checkDomainAvailability/action' at the subscription.\"}})"
)
INVALID = "ERROR: (BadRequest) The request is invalid."
UNVERIFIED = (
    f"Availability of {NAME} was not verified: the signed-in identity may not call "
    "Microsoft.CognitiveServices/checkDomainAvailability at the subscription scope."
)
FAILED = f"Could not check availability of {NAME}"
FAKE_AZ = """#!/bin/bash
case "$1 $2 $3" in
  "deployment group what-if")
    printf '%s\\n' "$FAKE_WHAT_IF" ;;
  "cognitiveservices account show-deleted")
    echo "ERROR: (ResourceNotFound) The deleted account was not found." >&2
    exit 3 ;;
  "rest --method post")
    printf 'post\\n' >>"$FAKE_CALLS"
    printf '%s\\n' "$FAKE_REST_ERROR" >&2
    exit 1 ;;
  *)
    echo "Unexpected az command: $*" >&2
    exit 2 ;;
esac
"""


def _run(tmp_path: Path, command: str, error: str) -> subprocess.CompletedProcess[str]:
    fake_az = tmp_path / "az"
    fake_az.write_text(FAKE_AZ, encoding="utf-8")
    fake_az.chmod(0o755)
    what_if = {"changes": [{"changeType": "Create", "resourceId": RESOURCE_ID}]}
    environment = {
        **os.environ,
        "PATH": f"{tmp_path}:{os.environ['PATH']}",
        "FAKE_WHAT_IF": json.dumps(what_if),
        "FAKE_REST_ERROR": error,
        "FAKE_CALLS": str(tmp_path / "calls"),
    }
    return subprocess.run(
        ["/bin/bash", "-c", f'source "$1"; {command}', "test", str(LIBRARY)],
        env=environment,
        capture_output=True,
        text=True,
        check=False,
        timeout=60,
    )


@pytest.mark.parametrize(
    ("error", "status", "message"),
    [
        (REFUSED, 0, UNVERIFIED),
        (INVALID, 1, FAILED),
    ],
)
def test_refused_name_check_leaves_the_name_unverified(
    tmp_path: Path, error: str, status: int, message: str
) -> None:
    result = _run(tmp_path, NAME_CHECK, error)
    assert result.returncode == status, result.stdout + result.stderr
    assert message in result.stderr
    assert (tmp_path / "calls").read_text(encoding="utf-8") == "post\n"


def test_soft_delete_preflight_continues_after_refused_name_check(tmp_path: Path) -> None:
    result = _run(tmp_path, PREFLIGHT, REFUSED)
    assert result.returncode == 0, result.stdout + result.stderr
    assert UNVERIFIED in result.stderr
