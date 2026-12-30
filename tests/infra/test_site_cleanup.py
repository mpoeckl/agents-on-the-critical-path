from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

from tests.infra.test_cloud_site import ROOT

SITE_LIB = ROOT / "scripts/azure-ops.d/_site.sh"


def run_shell(
    script: str, extra_env: dict[str, str] | None = None
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(  # noqa: S603 - fixed executable, scripts are test fixtures
        ["/bin/bash", "-c", script, "bash", str(SITE_LIB)],
        capture_output=True,
        check=False,
        text=True,
        env=os.environ | {"CP_WAIT_INTERVAL": "0", "CP_STALL_SECONDS": "1"} | (extra_env or {}),
        timeout=10,
    )


@pytest.mark.parametrize(
    ("error", "retry"),
    [
        ("ERROR: (Conflict) Resource already exists", False),
        ("ERROR: (Conflict) No operation is in progress", False),
        ("ERROR: (Conflict) OperationInProgress", True),
        ("ERROR: (HCRP409) Resource already exists", True),
        ("ERROR: (Forbidden) HCRP409 OperationInProgress", False),
        ("ERROR: (ResourceNotFound) OperationInProgress", False),
        ("ERROR: HTTP 429 throttled", True),
    ],
)
def test_site_wait_classifies_transient_conflicts(error: str, retry: bool) -> None:
    result = run_shell(
        r"""
source "$1"
calls=0
probe() {
  calls=$((calls + 1))
  if (( calls == 1 )); then echo "$ERROR" >&2; return 2; fi
  if (( calls == 2 )); then CP_WAIT_ACTIVE=true; echo running; return 1; fi
  return 0
}
cp_sleep() { SECONDS=$((SECONDS + 2)); }
site_wait_progress "site operation" 1 probe
""",
        {"ERROR": error, "CP_PROGRESS_SECONDS": "1"},
    )
    assert result.returncode == (0 if retry else 1), result.stdout + result.stderr
    if retry:
        assert "operation running" in result.stdout
        assert result.stderr == ""
    else:
        assert result.stderr.count("probe failed") == 1
        assert "stalled" not in result.stderr


def test_site_wait_does_not_override_shared_classifier() -> None:
    result = run_shell(
        r"""
source "$1"
if cp_wait_transient_error 'ERROR: (Conflict) Resource already exists'; then exit 3; fi
probe() { echo 'ERROR: (Conflict) Resource already exists' >&2; return 2; }
site_wait_progress "site operation" 1 probe
status=$?
if cp_wait_transient_error 'ERROR: (Conflict) Resource already exists'; then exit 2; fi
exit "$status"
"""
    )
    assert result.returncode == 1
    assert result.stderr.count("probe failed") == 1


def test_site_wait_hides_classification_carrier_on_stall() -> None:
    result = run_shell(
        r"""
source "$1"
CP_RUN_ID=r1a2b3c
RG_SITE=rg
cp_sleep() { SECONDS=$((SECONDS + 2)); }
az() {
  printf 'ERROR: (Conflict) attempt 4\nERROR: OperationInProgress private\n' >&2
  return 1
}
site_wait_progress "Flux deletion" 1 site_flux_deletion_probe platform
"""
    )
    assert result.returncode == 4
    assert "stalled" in result.stderr
    assert "ERROR: (Conflict) OperationInProgress" not in result.stderr
    assert "private" not in result.stderr


@pytest.mark.parametrize(
    ("message", "retry"),
    [
        ("ERROR: (Conflict) attempt 4\nERROR: OperationInProgress private", True),
        ("ERROR: (Conflict) attempt 4\nERROR: Resource already exists", False),
        ("ERROR: (Conflict) attempt 4\nERROR: Forbidden OperationInProgress", False),
    ],
)
def test_flux_probe_preserves_retry_classification(
    tmp_path: Path, message: str, retry: bool
) -> None:
    result = run_shell(
        r"""
source "$1"
CP_RUN_ID=r1a2b3c
RG_SITE=rg
az() {
  if [ ! -f "$SEEN" ]; then
    : > "$SEEN"; printf '%s\n' "$MESSAGE" >&2; return 1
  fi
  echo 'ERROR: (ResourceNotFound) absent' >&2
  return 1
}
site_wait_progress "Flux deletion" 5 site_flux_deletion_probe platform
""",
        {"MESSAGE": message, "SEEN": str(tmp_path / "seen")},
    )
    assert result.returncode == (0 if retry else 1), result.stdout + result.stderr
    assert "private" not in result.stdout + result.stderr
    if not retry:
        assert result.stderr.count("probe failed") == 1


@pytest.mark.parametrize("probe", ["cluster", "power", "flux"])
def test_site_probe_ignores_retry_notice_on_success(probe: str) -> None:
    result = run_shell(
        r"""
source "$1"
CP_RUN_ID=r1a2b3c
RG_SITE=rg
CP_SITE_CLUSTER_NAME=arc-cp-r1a2b3c
SITE_ARC_POLLS=1
az() {
  case "$1 $2" in
    "vm list") echo '[{"name":"vm-cp-site-r1a2b3c-0"}]' ;;
    "vm get-instance-view") echo 'ERROR: (429) attempt 1' >&2; echo PowerState/running ;;
    "connectedk8s show") echo 'ERROR: (429) attempt 1' >&2; echo Connected ;;
    "k8s-configuration flux") echo 'ERROR: (429) attempt 1' >&2
      echo '{"provisioningState":"Deleting"}' ;;
  esac
}
case "$PROBE" in
  cluster) site_cluster_connected ;;
  power) site_nodes_running ;;
  flux) site_flux_deletion_probe platform; [ "$?" -eq 1 ] && [ "$CP_SITE_FLUX_STATE" = deleting ] ;;
esac
""",
        {"PROBE": probe},
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "429" not in result.stdout + result.stderr


@pytest.mark.parametrize("fail_extension", [False, True])
@pytest.mark.parametrize("extension_version", ["", "1.9.4"])
def test_site_install_extensions_pins_k8s_extension_and_propagates_failure(
    fail_extension: bool,
    extension_version: str,
) -> None:
    result = run_shell(
        r"""
source "$1"
cp_az_extension() {
  printf '%s %s\n' "$1" "$2"
  if [ "$1" = k8s-extension ] && [ "$FAIL_EXTENSION" = 1 ]; then return 7; fi
}
site_install_extensions
""",
        {
            "FAIL_EXTENSION": "1" if fail_extension else "0",
            "CP_K8S_EXTENSION_VERSION": extension_version,
        },
    )
    assert result.returncode == (7 if fail_extension else 0)
    assert result.stdout.splitlines()[-1] == f"k8s-extension {extension_version or '1.9.5'}"


@pytest.mark.parametrize("failure", ["", "flux", "extension"])
def test_site_cluster_removal_deletes_flux_extension_and_cluster(
    tmp_path: Path, failure: str
) -> None:
    result = run_shell(
        r"""
source "$1"
exec 9>&1
CP_RUN_ID=r1a2b3c
RG_SITE=rg-site
CP_SITE_CLUSTER_NAME=arc-cp-r1a2b3c
az() {
  printf '%s\n' "$*" >&9
  case "$1 $2 $3" in
    "connectedk8s list "*)
      if [ -f "$STATE_DIR/cluster-deleted" ]; then echo '[]'; else
        echo '[{"id":"/cluster","name":"arc-cp-r1a2b3c","tags":{"run":"r1a2b3c"}}]'
      fi ;;
    "k8s-configuration flux list") echo '[{"name":"platform"},{"name":"release"}]' ;;
    "k8s-extension list "*) echo '[{"name":"flux"},{"name":"other"}]' ;;
    "k8s-configuration flux delete")
      if [ "$FAILURE" = flux ]; then echo 'ERROR: (Forbidden) denied' >&2; return 1; fi ;;
    "k8s-configuration flux show")
      if [ "$FAILURE" = flux ]; then echo '{"provisioningState":"Succeeded"}'
      else echo 'ERROR: (ResourceNotFound) not found' >&2; return 1; fi ;;
    "k8s-extension delete "*)
      if [ "$FAILURE" = extension ]; then echo 'ERROR: (Forbidden) denied' >&2; return 1; fi ;;
    "resource delete --ids") : > "$STATE_DIR/cluster-deleted" ;;
    *) ;;
  esac
}
site_remove_cluster
""",
        {"STATE_DIR": str(tmp_path), "FAILURE": failure},
    )
    assert result.returncode == (0 if not failure else 1), result.stdout + result.stderr
    commands = result.stdout.splitlines()
    flux = [
        i for i, line in enumerate(commands) if line.startswith("k8s-configuration flux delete")
    ]
    extensions = [i for i, line in enumerate(commands) if line.startswith("k8s-extension delete")]
    cluster = next(i for i, line in enumerate(commands) if line.startswith("resource delete --ids"))
    assert len(flux) == len(extensions) == 2
    assert all("--force" in commands[i] and "--no-wait" in commands[i] for i in flux + extensions)
    assert max(flux) < min(extensions) <= max(extensions) < cluster
    assert any(line.startswith("connectedk8s list") for line in commands[cluster + 1 :])


@pytest.mark.parametrize(
    ("code", "expected"), [("ResourceNotFound", 0), ("ResourceGroupNotFound", 1)]
)
def test_site_cluster_removal_treats_missing_cluster_as_success(code: str, expected: int) -> None:
    result = run_shell(
        r"""
source "$1"
exec 9>&1
CP_RUN_ID=r1a2b3c
RG_SITE=rg-site
az() {
  printf '%s\n' "$*" >&9
  echo "ERROR: ($CODE) connected cluster not found" >&2
  return 1
}
site_remove_cluster
""",
        {"CODE": code},
    )
    assert result.returncode == expected, result.stdout + result.stderr
    if expected:
        assert code in result.stderr
    assert result.stdout.splitlines() == [
        "connectedk8s list --resource-group rg-site -o json --only-show-errors"
    ]


@pytest.mark.parametrize(
    ("scenario", "expected", "deleted", "cleanup"),
    [
        ("pending", 0, True, True),
        ("running", 0, True, True),
        ("resume", 0, False, True),
        ("race", 0, True, True),
        ("race-permanent", 1, True, True),
        ("race-forbidden", 1, True, True),
        ("race-75", 75, True, False),
        ("transient", 0, True, True),
        ("race-missing", 0, True, True),
        ("missing", 0, True, True),
        ("list-missing", 0, False, True),
        ("list-error", 1, False, True),
        ("list-group-missing", 1, False, True),
        ("list-75", 75, False, False),
        ("delete-75", 75, True, False),
        ("delete-error", 1, True, True),
        ("delete-invalid", 1, True, True),
        ("delete-group-missing", 1, True, True),
        ("show-75", 75, True, False),
        ("show-error", 1, True, True),
        ("show-conflict", 1, True, True),
        ("show-group-missing", 1, True, True),
        ("show-failed", 1, True, True),
        ("show-invalid", 1, True, True),
        ("stalled", 1, True, True),
    ],
)
def test_flux_deletion_settles_before_cluster_cleanup(
    tmp_path: Path, scenario: str, expected: int, deleted: bool, cleanup: bool
) -> None:
    result = run_shell(
        r"""
source "$1"
exec 9>&1
CP_RUN_ID=r1a2b3c
RG_SITE=rg-site
CP_SITE_CLUSTER_NAME=arc-cp-r1a2b3c
cp_sleep() { SECONDS=$((SECONDS + 2)); }
az() {
  printf '%s\n' "$*" >&9
  case "$1 $2 $3" in
    "connectedk8s list "*)
      if [ -f "$STATE_DIR/cluster-deleted" ]; then echo '[]'
      else echo '[{"id":"/cluster","name":"arc-cp-r1a2b3c"}]'; fi ;;
    "k8s-configuration flux list")
      case "$SCENARIO" in
        list-missing) echo 'ERROR: (ResourceNotFound) not found' >&2; return 1 ;;
        list-error) echo 'ERROR: (Forbidden) denied' >&2; return 1 ;;
        list-group-missing) echo 'ERROR: (ResourceGroupNotFound) not found' >&2; return 1 ;;
        list-75) return 75 ;;
        resume) echo '[{"name":"platform","provisioningState":"Deleting"}]' ;;
        *) echo '[{"name":"platform","provisioningState":"Succeeded"}]' ;;
      esac ;;
    "k8s-configuration flux delete")
      case "$SCENARIO" in
        delete-75) return 75 ;;
        delete-error) echo 'ERROR: (Forbidden) denied' >&2; return 1 ;;
        delete-invalid) echo 'ERROR: (InvalidInput) invalid' >&2; return 1 ;;
        delete-group-missing) echo 'ERROR: (ResourceGroupNotFound) not found' >&2; return 1 ;;
        race|race-75|race-missing|race-permanent)
          echo 'ERROR: (Conflict) already deleting' >&2; return 1 ;;
        race-forbidden) echo 'ERROR: (Forbidden) Conflict' >&2; return 1 ;;
        transient) echo 'ERROR: (ServiceUnavailable) unavailable' >&2; return 1 ;;
        missing) echo 'ERROR: (ResourceNotFound) not found' >&2; return 1 ;;
      esac ;;
    "k8s-configuration flux show")
      case "$SCENARIO" in
        show-75|race-75) return 75 ;;
        show-error) echo 'ERROR: (Forbidden) denied' >&2; return 1 ;;
        show-conflict) echo 'ERROR: (Conflict) Resource already exists' >&2; return 1 ;;
        show-group-missing) echo 'ERROR: (ResourceGroupNotFound) not found' >&2; return 1 ;;
        race-missing) echo 'ERROR: (ResourceNotFound) not found' >&2; return 1 ;;
        show-failed) echo '{"properties":{"provisioningState":"Failed"}}'; return ;;
        show-invalid) echo '[]'; return ;;
        stalled|delete-error|race-permanent) echo '{"provisioningState":"Succeeded"}'; return ;;
      esac
      count=0
      [ ! -f "$STATE_DIR/show-count" ] || count="$(cat "$STATE_DIR/show-count")"
      count=$((count + 1))
      echo "$count" > "$STATE_DIR/show-count"
      if [ "$count" -le 3 ]; then
        if [ "$SCENARIO" = running ]; then state=Running; else state=Deleting; fi
        echo '{"properties":{"provisioningState":"'"$state"'"}}'
      else echo 'ERROR: (ResourceNotFound) not found' >&2; return 1; fi ;;
    "k8s-extension list "*) echo '[{"name":"flux"}]' ;;
    "resource delete --ids") : > "$STATE_DIR/cluster-deleted" ;;
  esac
}
site_remove_cluster
""",
        {"STATE_DIR": str(tmp_path), "SCENARIO": scenario, "CP_PROGRESS_SECONDS": "1"},
    )
    assert result.returncode == expected, result.stdout + result.stderr
    lines = result.stdout.splitlines()
    flux_deletes = [line for line in lines if line.startswith("k8s-configuration flux delete")]
    assert bool(flux_deletes) is deleted
    assert all("--no-wait" in line for line in flux_deletes)
    extension = [i for i, line in enumerate(lines) if line.startswith("k8s-extension delete")]
    cluster = [i for i, line in enumerate(lines) if line.startswith("resource delete --ids")]
    assert bool(extension) is bool(cluster) is cleanup
    if cleanup:
        assert extension[0] < cluster[0]
        assert all(
            i < extension[0]
            for i, line in enumerate(lines)
            if line.startswith("k8s-configuration flux show")
        )
    if scenario in {"pending", "running", "resume", "race", "transient"}:
        assert int((tmp_path / "show-count").read_text()) == 4
        assert "operation running" in result.stdout
        assert "site Flux configuration platform deletion" in result.stdout
    if scenario in {"delete-error", "show-error", "list-error"}:
        assert "Forbidden" in result.stderr
    if scenario == "delete-error":
        assert "Could not remove site Flux configuration platform" in result.stderr
    if scenario in {"show-error", "stalled"}:
        assert "site Flux configuration platform deletion" in result.stderr
    if scenario == "show-conflict":
        assert result.stderr.count("probe failed") == 1
    if scenario in {"delete-error", "delete-invalid", "delete-group-missing"}:
        assert not any(line.startswith("k8s-configuration flux show") for line in lines)
    if scenario in {"delete-group-missing", "show-group-missing", "list-group-missing"}:
        assert "ResourceGroupNotFound" in result.stderr
    if scenario == "delete-invalid":
        assert "InvalidInput" in result.stderr
    if scenario == "race-permanent":
        assert "Could not remove site Flux configuration platform" in result.stderr
        assert sum(line.startswith("k8s-configuration flux show") for line in lines) == 1
    if scenario == "race-forbidden":
        assert "Forbidden" in result.stderr
        assert not any(line.startswith("k8s-configuration flux show") for line in lines)
    if scenario == "stalled":
        assert "stalled" in result.stderr


@pytest.mark.parametrize(
    ("name", "display"), [("platform", "platform"), ("127.0.0.1", "<ip>"), ("a" * 40, "<redacted>")]
)
def test_flux_deletion_progress_masks_configuration_name(
    tmp_path: Path, name: str, display: str
) -> None:
    result = run_shell(
        r"""
source "$1"
CP_RUN_ID=r1a2b3c
RG_SITE=rg-site
CP_SITE_CLUSTER_NAME=arc-cp-r1a2b3c
cp_sleep() { :; }
az() {
  case "$1 $2 $3" in
    "connectedk8s list "*)
      if [ -f "$STATE_DIR/cluster-deleted" ]; then echo '[]'
      else echo '[{"id":"/cluster","name":"arc-cp-r1a2b3c"}]'; fi ;;
    "k8s-configuration flux list") jq -cn --arg name "$FLUX_NAME" '[{name:$name}]' ;;
    "k8s-configuration flux show")
      if [ ! -f "$STATE_DIR/shown" ]; then
        : > "$STATE_DIR/shown"; echo '{"provisioningState":"Deleting"}'
      else echo 'ERROR: (ResourceNotFound) not found' >&2; return 1; fi ;;
    "k8s-extension list "*) echo '[]' ;;
    "resource delete --ids") : > "$STATE_DIR/cluster-deleted" ;;
  esac
}
site_remove_cluster
""",
        {"STATE_DIR": str(tmp_path), "FLUX_NAME": name},
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert f"site Flux configuration {display} deletion" in result.stdout
    if display != name:
        assert name not in result.stdout + result.stderr


def test_flux_deletion_resumes_after_interruption(tmp_path: Path) -> None:
    result = run_shell(
        r"""
source "$1"
exec 9>&1
CP_RUN_ID=r1a2b3c
RG_SITE=rg-site
CP_SITE_CLUSTER_NAME=arc-cp-r1a2b3c
az() {
  printf '%s\n' "$*" >&9
  case "$1 $2 $3" in
    "connectedk8s list "*)
      if [ -f "$STATE_DIR/cluster-deleted" ]; then echo '[]'
      else echo '[{"id":"/cluster","name":"arc-cp-r1a2b3c"}]'; fi ;;
    "k8s-configuration flux list")
      if [ -f "$STATE_DIR/deleting" ]; then
        echo '[{"name":"platform","provisioningState":"Deleting"}]'
      else echo '[{"name":"platform","provisioningState":"Succeeded"}]'; fi ;;
    "k8s-configuration flux delete") : > "$STATE_DIR/deleting" ;;
    "k8s-configuration flux show")
      if [ ! -f "$STATE_DIR/interrupted" ]; then
        : > "$STATE_DIR/interrupted"; return 75
      fi
      echo 'ERROR: (ResourceNotFound) not found' >&2; return 1 ;;
    "k8s-extension list "*) echo '[{"name":"flux"}]' ;;
    "resource delete --ids") : > "$STATE_DIR/cluster-deleted" ;;
  esac
}
site_remove_cluster
status=$?
printf 'first status %s\n' "$status" >&9
[ "$status" = 75 ] || exit 1
site_remove_cluster
""",
        {"STATE_DIR": str(tmp_path)},
    )
    assert result.returncode == 0, result.stdout + result.stderr
    lines = result.stdout.splitlines()
    first_end = lines.index("first status 75")
    assert sum(line.startswith("k8s-configuration flux delete") for line in lines) == 1
    assert not any(line.startswith("k8s-extension") for line in lines[:first_end])
    assert any(line.startswith("k8s-extension delete") for line in lines[first_end:])
    assert any(line.startswith("resource delete --ids") for line in lines[first_end:])


def test_run_cleanup_verifies_run_scoped_residuals_without_deleting() -> None:
    # Verification is read-only and reports only run-owned resources in the shared group.
    result = run_shell(
        r"""
source "$1"
exec 9>&1
CP_RUN_ID=r1a2b3c
RG_SITE=rg-site
az() {
  printf '%s\n' "$*" >&9
  case "$1 $2 $3" in
    "account show --query") echo sub ;;
    "resource list --resource-group")
      echo '[{"id":"/disk","type":"Microsoft.Compute/disks",
        "name":"osdisk-cp-site-r1a2b3c-0","tags":{"run":"r1a2b3c"}},
        {"id":"/hub","type":"Microsoft.Network/virtualNetworks",
        "name":"hub","tags":{"layer":"platform"}}]' ;;
    "identity list --resource-group")
      echo '[{"name":"id-cp-site-r1a2b3c",
        "principalId":"aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa","tags":{"run":"r1a2b3c"}}]' ;;
    "disk list --resource-group") echo '[]' ;;
    "role assignment list")
      echo '[{"id":"/assignments/run","scope":"/subscriptions/sub/resourcegroups/rg-site",
        "principalId":"aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa",
        "description":"cp-run=r1a2b3c/t123456"},
        {"id":"/assignments/other-group","scope":"/subscriptions/sub/resourceGroups/rg-other",
        "principalId":"aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa",
        "description":"cp-run=r1a2b3c/t123456"},
        {"id":"/assignments/unlabelled","scope":"/subscriptions/sub/resourceGroups/rg-site",
        "principalId":"aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa"},
        {"id":"/assignments/other-run","scope":"/subscriptions/sub/resourceGroups/rg-site",
        "principalId":"aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa",
        "description":"cp-run=r654321/t123456"},
        {"id":"/assignments/unknown","scope":"/subscriptions/sub/resourceGroups/rg-site",
        "principalId":"bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb",
        "principalType":"Unknown","description":"cp-run=r1a2b3c/t123456"},
        {"id":"/assignments/unrelated","scope":"/subscriptions/sub/resourceGroups/rg-site",
        "principalId":"cccccccc-cccc-cccc-cccc-cccccccccccc","principalType":"Unknown"}]' ;;
    "identity federated-credential list") echo '[{"name":"boundary-gateway-r1a2b3c"}]' ;;
    "network vnet peering")
      echo '[{"id":"/hub/peer-platform-to-site-r1a2b3c",
        "name":"peer-platform-to-site-r1a2b3c",
        "properties":{"remoteVirtualNetwork":{"id":"/site-r1a2b3c"}}}]' ;;
    *) echo '{}' ;;
  esac
}
site_tagged_resources
""",
    )
    assert result.returncode == 0, result.stdout + result.stderr
    lines = result.stdout.splitlines()
    assert any(
        line.startswith("/assignments/run\tMicrosoft.Authorization/roleAssignments")
        for line in lines
    )
    assert any(
        line.startswith("/assignments/unknown\tMicrosoft.Authorization/roleAssignments")
        for line in lines
    )
    assert not any(line.startswith("/assignments/unrelated\t") for line in lines)
    assert not any(line.startswith("/assignments/unlabelled\t") for line in lines)
    assert not any(line.startswith("/assignments/other-run\t") for line in lines)
    assert not any(line.startswith("/assignments/other-group\t") for line in lines)
    assert any(line.startswith("boundary-gateway-r1a2b3c\t") for line in lines)
    assert any(line.startswith("osdisk-cp-site-r1a2b3c-0\t") for line in lines)
    assert any(line.startswith("/hub/peer-platform-to-site-r1a2b3c\t") for line in lines)
    assert not any(" delete " in line for line in lines)
    assert not any(line.startswith("rest --method delete") for line in lines)


@pytest.mark.parametrize("mode", ["retry-notice", "duplicate", "malformed", "forbidden"])
def test_run_cleanup_verifies_untagged_disks(mode: str) -> None:
    result = run_shell(
        r"""
source "$1"
CP_RUN_ID=r1a2b3c
CP_NAME_PREFIX=cp
RG_SITE=rg-site
SITE_PHASE="verify run cleanup"
az() {
  case "$1 $2" in
    "account show") echo sub ;;
    "resource list")
      if [ "$MODE" = duplicate ]; then
        echo '[{"id":"/disk","name":"osdisk-cp-site-r1a2b3c-node",
          "type":"Microsoft.Compute/disks"}]'
      else echo '[]'; fi ;;
    "disk list")
      case "$MODE" in
        malformed) echo '{}' ;;
        forbidden) echo 'ERROR: (Forbidden) denied' >&2; return 1 ;;
        *) echo 'ERROR: (429) retrying' >&2
          echo '[{"id":"/disk","name":"osdisk-cp-site-r1a2b3c-node"},
            {"id":"/other","name":"osdisk-cp-site-r1a2b3c-other-run-node"},
            {"id":"/unrelated","name":"osdisk-cp-site-r999999-node"}]' ;;
      esac ;;
    "identity list"|"role assignment") echo '[]' ;;
    *) return 1 ;;
  esac
}
site_tagged_resources
""",
        {"MODE": mode},
    )
    if mode in {"retry-notice", "duplicate"}:
        assert result.returncode == 0, result.stderr
        assert result.stdout.count("osdisk-cp-site-r1a2b3c-node\t") == 1
        assert "osdisk-cp-site-r999999-node" not in result.stdout
        assert "429" not in result.stdout + result.stderr
    else:
        assert result.returncode == 1
        assert "Could not verify" in result.stderr


def test_unlabelled_unknown_role_report_is_scoped_and_accepts_nested_scopes() -> None:
    result = run_shell(
        r"""
source "$1"
RG_SITE=rg-site
site_unlabelled_unknown_role_assignments "$ASSIGNMENTS" \
  /subscriptions/sub/resourceGroups/rg-site
""",
        {
            "ASSIGNMENTS": (
                '[{"id":"/subscriptions/sub/resourceGroups/rg-site/providers/'
                "Microsoft.KeyVault/vaults/kv/providers/Microsoft.Authorization/"
                'roleAssignments/unknown","scope":"/subscriptions/sub/resourceGroups/'
                'RG-SITE/providers/Microsoft.KeyVault/vaults/kv/secrets/secret",'
                '"principalType":"Unknown"},'
                '{"id":"/subscriptions/sub/resourceGroups/rg-other/providers/'
                'Microsoft.Authorization/roleAssignments/outside","scope":'
                '"/subscriptions/sub/resourceGroups/rg-other","principalType":"Unknown"},'
                '{"id":"/subscriptions/sub/resourceGroups/rg-site/providers/'
                'Microsoft.Authorization/roleAssignments/labelled","scope":'
                '"/subscriptions/sub/resourceGroups/rg-site","principalType":"Unknown",'
                '"description":"cp-run=r1a2b3c/role"},'
                '{"id":"/subscriptions/sub/resourceGroups/rg-site/providers/'
                'Microsoft.Authorization/roleAssignments/known","scope":'
                '"/subscriptions/sub/resourceGroups/rg-site","principalType":"ServicePrincipal"}]'
            )
        },
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert result.stdout.splitlines() == [
        "/subscriptions/sub/resourceGroups/rg-site/providers/Microsoft.KeyVault/"
        "vaults/kv/providers/Microsoft.Authorization/roleAssignments/unknown\t"
        "/subscriptions/sub/resourceGroups/RG-SITE/providers/Microsoft.KeyVault/"
        "vaults/kv/secrets/secret\tUnknown\treview and remove manually"
    ]


def test_unlabelled_unknown_role_report_rejects_malformed_candidate() -> None:
    result = run_shell(
        r"""
source "$1"
site_unlabelled_unknown_role_assignments "$ASSIGNMENTS" \
  /subscriptions/sub/resourceGroups/rg-site
""",
        {
            "ASSIGNMENTS": (
                '[{"id":"/invalid","scope":"/subscriptions/sub/resourceGroups/rg-site",'
                '"principalType":"Unknown"}]'
            )
        },
    )
    assert result.returncode == 1
    assert result.stdout == ""
    assert "Could not validate unlabelled Unknown role assignments." in result.stderr


@pytest.mark.parametrize("vault_group", ["rg-site", "rg-other", "discovery-failed"])
@pytest.mark.parametrize("assignment_remains", [False, True])
def test_site_run_cleanup_removes_assignments_before_stack_and_secrets_after(
    tmp_path: Path,
    vault_group: str,
    assignment_remains: bool,
) -> None:
    # Direct cleanup replaces redeployment and is confined to the shared resource group.
    result = run_shell(
        r"""
source "$1"
exec 9>&1
CP_RUN_ID=r1a2b3c
SITE_STACK=cp-site-r1a2b3c
RG_SITE=rg-site
RG_PLATFORM=rg-site
RG_CLOUD=rg-site
cp_stack_state() { echo succeeded; }
cp_stack_settle() { :; }
site_stack_setting() {
  [ "$VAULT_GROUP" != discovery-failed ] || return 1
  echo "\"/subscriptions/sub/resourceGroups/$VAULT_GROUP/providers/"\
"Microsoft.KeyVault/vaults/kv-test\""
}
site_remove_cluster() { echo 'cluster delete' >&9; }
cp_stack_down() {
  [ "$CP_STACK_NO_WAIT" = true ] || return 1
  : > "$STATE_DIR/stack-deleted"; echo 'stack delete' >&9
}
az() {
  printf '%s\n' "$*" >&9
  case "$1 $2 $3" in
    "account show --query") echo sub ;;
    "resource list --resource-group")
      if [ "$VAULT_GROUP" = discovery-failed ] && [ ! -f "$STATE_DIR/stack-deleted" ]; then
        echo 'ERROR: (AuthorizationFailed) vault discovery denied' >&2
        return 1
      fi
      if [ -f "$STATE_DIR/stack-deleted" ] && [ ! -f "$STATE_DIR/disk-deleted" ]; then
        disk='{"id":"/disk","type":"Microsoft.Compute/disks","name":"disk-r1a2b3c","tags":{"run":"r1a2b3c"}},'
      else disk=''; fi
      vault=/subscriptions/sub/resourceGroups/rg-site/providers/Microsoft.KeyVault/vaults/kv-test
      workspace=/subscriptions/sub/resourceGroups/rg-site/providers/Microsoft.OperationalInsights
      workspace+=/workspaces/logs
      echo "[$disk{\"id\":\"/hub\",\"type\":\"Microsoft.Network/virtualNetworks\",
        \"name\":\"hub\",\"tags\":{\"layer\":\"platform\"}},
        {\"id\":\"$vault\",\"type\":\"Microsoft.KeyVault/vaults\",
        \"name\":\"kv-test\",\"tags\":{\"layer\":\"platform\"}},
        {\"id\":\"$workspace\",\"type\":\"Microsoft.OperationalInsights/workspaces\",
        \"name\":\"logs\",\"tags\":{\"layer\":\"platform\"}}]" ;;
    "identity list --resource-group")
      if [ -f "$STATE_DIR/stack-deleted" ]; then echo '[]'; else
        echo '[{"name":"id-cp-site-r1a2b3c",
          "principalId":"aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa","tags":{"run":"r1a2b3c"}}]'
      fi ;;
    "disk list --resource-group") echo '[]' ;;
    "role assignment list")
      if [ -f "$STATE_DIR/stack-deleted" ]; then
        unowned_id=/subscriptions/sub/resourceGroups/rg-site/providers/
        unowned_id+=Microsoft.Authorization/roleAssignments/unowned-unknown
        retained=''
        if [ "$ASSIGNMENT_REMAINS" = true ]; then
          retained='{"id":"/assignments/unknown",
            "scope":"/subscriptions/sub/resourceGroups/rg-site",
            "principalType":"Unknown","description":"cp-run=r1a2b3c/t123456"},'
        fi
        echo '['"$retained"'{"id":"'"$unowned_id"'",
          "scope":"/subscriptions/sub/resourceGroups/rg-site",
          "principalType":"Unknown"}]'
      else
        echo '[{"id":"/assignments/run","scope":"/subscriptions/sub/resourcegroups/rg-site",
          "principalId":"aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa",
          "description":"cp-run=r1a2b3c/t123456"},
          {"id":"/assignments/other-group","scope":"/subscriptions/sub/resourceGroups/rg-other",
          "principalId":"aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa",
          "description":"cp-run=r1a2b3c/t123456"},
          {"id":"/assignments/unlabelled","scope":"/subscriptions/sub/resourceGroups/rg-site",
          "principalId":"aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa"},
          {"id":"/assignments/other-run","scope":"/subscriptions/sub/resourceGroups/rg-site",
          "principalId":"aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa",
          "description":"cp-run=r654321/t123456"},
          {"id":"/assignments/unknown","scope":"/subscriptions/sub/resourceGroups/rg-site",
          "principalId":"bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb","principalType":"Unknown",
          "description":"cp-run=r1a2b3c/t123456"},
          {"id":"/assignments/unrelated","scope":"/subscriptions/sub/resourceGroups/rg-site",
          "principalId":"cccccccc-cccc-cccc-cccc-cccccccccccc","principalType":"Unknown"}]'
      fi ;;
    "identity federated-credential list")
      if [ -f "$STATE_DIR/stack-deleted" ]; then echo '[]'
      else echo '[{"name":"boundary-gateway-r1a2b3c"}]'; fi ;;
    "network vnet peering")
      if [ -f "$STATE_DIR/peering-deleted" ]; then echo '[]'; else
        echo '[{"id":"/peer-old","name":"peer-platform-to-site-r333333",
          "properties":{"remoteVirtualNetwork":{"id":"/deleted"}}},
          {"id":"/peer-unrelated","name":"unrelated","properties":
          {"remoteVirtualNetwork":{"id":"/deleted"}}}]'
      fi ;;
    "resource show --ids") echo 'ERROR: (ResourceNotFound) not found' >&2; return 1 ;;
    "resource delete --ids")
      case "$4" in
        /disk) : > "$STATE_DIR/disk-deleted" ;;
        /peer-old) : > "$STATE_DIR/peering-deleted" ;;
      esac ;;
    *) ;;
  esac
}
site_remove_run
""",
        {
            "STATE_DIR": str(tmp_path),
            "VAULT_GROUP": vault_group,
            "ASSIGNMENT_REMAINS": str(assignment_remains).lower(),
        },
    )
    assert result.returncode == (0 if vault_group == "rg-site" and not assignment_remains else 1), (
        result.stdout + result.stderr
    )
    assert ("Remaining resource: /assignments/unknown" in result.stdout) == assignment_remains
    commands = result.stdout.splitlines()
    role_deletes = [
        i for i, line in enumerate(commands) if line.startswith("role assignment delete")
    ]
    stack = commands.index("stack delete")
    disk = next(
        i for i, line in enumerate(commands) if line.startswith("resource delete --ids /disk")
    )
    secret_deletes = [
        i for i, line in enumerate(commands) if line.startswith("rest --method delete")
    ]
    assert len(role_deletes) == 2 and max(role_deletes) < stack < disk
    assert "unowned-unknown" in result.stderr
    assert "possible deleted identity; review and remove manually" in result.stderr
    assert not any(
        "role assignment delete --ids" in line and "unowned-unknown" in line for line in commands
    )
    assert not any(
        "role assignment delete --ids /assignments/unrelated" in line for line in commands
    )
    assert not any(
        "role assignment delete --ids /assignments/other-group" in line for line in commands
    )
    assert not any(
        "role assignment delete --ids /assignments/unlabelled" in line
        or "role assignment delete --ids /assignments/other-run" in line
        for line in commands
    )
    assert any("role assignment delete --ids /assignments/run" in line for line in commands)
    assert any("resource delete --ids /peer-old" in line for line in commands)
    assert not any("resource delete --ids /peer-unrelated" in line for line in commands)
    assert not any(
        line.startswith("resource delete --ids ")
        and ("Microsoft.KeyVault/vaults" in line or "Microsoft.OperationalInsights" in line)
        for line in commands
    )
    if vault_group == "rg-site":
        assert len(secret_deletes) == 3 and all(i > stack for i in secret_deletes)
    elif vault_group == "rg-other":
        assert not secret_deletes
        assert "vault is outside the resource group" in result.stderr + result.stdout
    else:
        assert not secret_deletes
        assert "Could not discover the site run vault" in result.stderr + result.stdout
        assert "vault discovery denied" in result.stderr + result.stdout
    assert (
        next(
            i
            for i, line in enumerate(commands)
            if line.startswith("identity federated-credential delete")
        )
        < stack
    )
