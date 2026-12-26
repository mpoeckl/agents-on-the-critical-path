"""Focused tests for Tier B RBAC and Kubernetes upgrade progress waits."""

# ruff: noqa: S603, S607

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SCRIPTS = ROOT / "scripts" / "azure-ops.d"


def _bash(script: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["bash", "-c", script],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
        timeout=20,
    )


def _source(name: str) -> str:
    text = (SCRIPTS / name).read_text(encoding="utf-8")
    text = text.replace(
        'source "$(dirname "${BASH_SOURCE[0]}")/_tier_b_site.sh"',
        f"source '{SCRIPTS / '_tier_b_site.sh'}'",
    )
    return text.rsplit("\n", 2)[0] + "\n"


@pytest.mark.parametrize(
    ("namespaces", "secrets", "expected"),
    [("no", "no", 1), ("yes", "no", 1), ("yes", "yes", 0)],
)
def test_admin_progress_reports_both_permissions(
    namespaces: str, secrets: str, expected: int
) -> None:
    result = _bash(
        _source("tier-b-site-up.sh")
        + f"""
kubectl() {{
  if [[ "$*" == *namespaces && "$*" != *all-namespaces ]]; then
    echo {namespaces}
  else
    echo {secrets}
  fi
}}
set +e
tier_b_site_admin_progress /unused
exit $?
"""
    )
    assert result.returncode == expected, result.stderr
    assert result.stdout.strip() == f"{namespaces} {secrets if namespaces == 'yes' else 'unknown'}"


@pytest.mark.parametrize(
    "mode",
    [
        "normal",
        "resume",
        "resume-explicit",
        "resume-mismatch",
        "resume-long",
        "pool-updating",
        "continuation",
        "transient",
        "stalled",
    ],
)
def test_upgrade_start_and_resume(mode: str) -> None:
    result = _bash(
        _source("tier-b-k8s-upgrade.sh")
        + f"""
mode={mode}
count=0
upgrade_started=false
cp_init() {{ RG_SITE=rg; }}
cp_deadline() {{ :; }}
tier_b_site_install_extensions() {{ :; }}
cp_stack_state() {{ echo succeeded; }}
upgrade_table() {{ :; }}
upgrade_report_final() {{ UPGRADE_CONNECTION=Connected; }}
upgrade_read_cluster() {{
  count=$((count + 1))
  UPGRADE_READ_TRANSIENT=false
  if [[ "$mode" == transient && $count -eq 2 ]]; then
    UPGRADE_READ_TRANSIENT=true
    return 1
  fi
  local state=Succeeded pool_state=Succeeded version=1.34.2
  if [[ "$mode" == normal && $count -eq 1 ]]; then version=1.33.5; fi
  if [[ "$mode" != normal && $count -le 2 ]]; then state=Updating; version=1.33.5; fi
  if [[ "$mode" == stalled ]]; then state=Updating; version=1.33.5; fi
  if [[ "$mode" == resume-long && $count -le 4 ]]; then state=Updating; version=1.33.5; fi
  if [[ "$mode" == pool-updating && $count -eq 3 ]]; then pool_state=Updating; fi
  UPGRADE_CLUSTER='{{"kubernetesVersion":"'$version'","provisioningState":"'$state'"}}'
  UPGRADE_POOLS='[{{"name":"system","kubernetesVersion":"'$version'","provisioningState":"'$pool_state'"}}]'
}}
az() {{
  case "$1 $2" in
    'connectedk8s show') return 0 ;;
    'aksarc get-upgrades')
      [[ "$mode" == normal ]] || return 1
      echo '{{"controlPlaneProfile":{{"upgrades":[{{"kubernetesVersion":"1.34.2"}}]}}}}' ;;
    'aksarc upgrade') upgrade_started=true ;;
    *) return 1 ;;
  esac
}}
cp_wait_progress() {{
  shift 2
  [[ "$mode" != continuation ]] || return 75
  local attempts=0 status
  while (( attempts < 6 )); do
    attempts=$((attempts + 1))
    CP_WAIT_ACTIVE=false
    if "$@"; then return 0; else status=$?; fi
    [[ "$status" == 1 ]] || return "$status"
    [[ "$CP_WAIT_ACTIVE" == false ]] || return 90
  done
  return 4
}}
set +e
case "$mode" in
  resume-explicit) main r1a2b3c 1.34.2 ;;
  resume-mismatch) main r1a2b3c 1.35.1 ;;
  *) main r1a2b3c ;;
esac
status=$?
echo "upgrade-started=$upgrade_started"
exit "$status"
"""
    )
    if mode == "continuation":
        assert result.returncode == 75
    elif mode == "stalled":
        assert result.returncode == 4
    else:
        assert (result.returncode == 0) == (mode != "resume-mismatch"), (
            result.stdout + result.stderr
        )
    assert ("upgrade-started=true" in result.stdout) == (mode == "normal")
    assert ("Resuming" in result.stdout) == (mode != "normal")


@pytest.mark.parametrize(
    ("error", "transient"),
    [
        ("ERROR: (ServiceUnavailable) private-detail", "true"),
        ("ERROR: (Forbidden) private-detail", "false"),
    ],
)
def test_azure_read_errors_are_classified_without_details(error: str, transient: str) -> None:
    result = _bash(
        _source("tier-b-k8s-upgrade.sh")
        + f"""
UPGRADE_READ_TRANSIENT=false
upgrade_read_error "cluster read failed" <(printf '%s\\n' '{error}')
echo "$UPGRADE_READ_TRANSIENT"
"""
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines()[-1] == transient
    assert "private-detail" not in result.stdout + result.stderr


def test_upgrade_progress_tracks_nodes_and_preserves_signal_on_read_failure(tmp_path: Path) -> None:
    (tmp_path / "kubeconfig").touch()
    result = _bash(
        _source("tier-b-k8s-upgrade.sh")
        + f"""
UPGRADE_TEMP_DIR='{tmp_path}'
upgrade_read_cluster() {{
  UPGRADE_CLUSTER='{{"kubernetesVersion":"1.33.5","provisioningState":"Updating"}}'
  UPGRADE_POOLS='[{{"name":"system","provisioningState":"Updating"}}]'
}}
version=1.33.5
kubectl() {{
  [ "$version" != unavailable ] || return 1
  printf '%s%s%s\\n' \\
    '{{"items":[{{"metadata":{{"name":"node1"}},"status":' \\
    '{{"nodeInfo":{{"kubeletVersion":"v'$version'"}},' \\
    '"conditions":[{{"type":"Ready","status":"True"}}]}}}}]}}'
}}
set +e
upgrade_progress
version=1.34.2
upgrade_progress
version=unavailable
upgrade_progress
"""
    )
    assert result.returncode == 1, result.stderr
    tokens = result.stdout.splitlines()
    assert len(tokens) == 3
    assert tokens[0] != tokens[1]
    assert tokens[1] == tokens[2]
    assert "v1.34.2" in tokens[1]
