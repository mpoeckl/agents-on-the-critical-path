# ruff: noqa: S603, S607
"""Recovery Services vault removal command tests."""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
COMMAND = ROOT / "scripts/azure-ops.d/vault-remove.sh"
SUB = "11111111-1111-1111-1111-111111111111"
VAULT = (
    f"/subscriptions/{SUB}/resourceGroups/rg-test/providers/"
    "Microsoft.RecoveryServices/vaults/vault1"
)


@pytest.fixture
def azure(tmp_path: Path) -> tuple[dict[str, str], Path]:
    fake = tmp_path / "az"
    fake.write_text(
        """#!/usr/bin/env python3
import json, os, sys
args = sys.argv[1:]
state_file = os.environ["STATE_FILE"]
with open(state_file) as file:
    state = json.load(file)
with open(os.environ["CALLS"], "a") as log:
    log.write(json.dumps(args) + "\\n")
if args[:2] == ["resource", "list"]:
    print(json.dumps(state["vaults"]))
elif args[:3] == ["backup", "item", "list"]:
    vault = args[args.index("--vault-name") + 1]
    print(json.dumps([i for i in state["items"] if f"/vaults/{vault.lower()}/" in i["id"].lower()]))
elif args[:3] == ["backup", "container", "list"]:
    kind = args[args.index("--backup-management-type") + 1]
    print(json.dumps([c for c in state["containers"] if c["kind"] == kind]))
elif args[:4] == ["backup", "vault", "backup-properties", "show"]:
    print(json.dumps([{}, {"properties": {"softDeleteFeatureState": state["soft_state"]}}]))
elif args[:4] == ["backup", "vault", "backup-properties", "set"]:
    state["soft_state"] = "Disabled"
elif args[:3] == ["backup", "protection", "undelete"]:
    item = next(i for i in state["items"] if i["id"] == args[args.index("--ids") + 1])
    item["properties"]["resourceState"] = "Registered"
    item["properties"].pop("deferredDeleteTimeInUTC", None)
elif args[:3] == ["backup", "protection", "disable"]:
    target = args[args.index("--ids") + 1]
    state["items"] = [i for i in state["items"] if i["id"] != target]
elif args[:3] == ["backup", "vault", "delete"]:
    state["vaults"] = []
elif args[:2] == ["account", "show"]:
    print(json.dumps({"user": {"type": "servicePrincipal", "name": "test-principal"}}))
elif args[:3] == ["ad", "sp", "show"]:
    print("22222222-2222-2222-2222-222222222222")
elif args[:3] == ["role", "assignment", "list"]:
    print(json.dumps(state["roles"]))
with open(state_file, "w") as file:
    json.dump(state, file)
""",
        encoding="utf-8",
    )
    fake.chmod(0o755)
    state = tmp_path / "state.json"
    state.write_text(
        json.dumps(
            {
                "vaults": [
                    {"id": VAULT, "name": "vault1", "type": "Microsoft.RecoveryServices/vaults"}
                ],
                "items": [],
                "containers": [],
                "soft_state": "Enabled",
                "roles": [
                    {
                        "roleDefinitionId": (
                            "/subscriptions/"
                            f"{SUB}/providers/Microsoft.Authorization/roleDefinitions/"
                            "b24988ac-6180-42a0-ab88-20f7382dd24c"
                        ),
                        "scope": VAULT,
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    env = os.environ | {
        "PATH": f"{tmp_path}:{os.environ['PATH']}",
        "AZURE_SUBSCRIPTION_ID": SUB,
        "AZURE_RESOURCE_GROUP": "rg-test",
        "AZURE_LOCATION": "eastus",
        "CP_DEPLOYER_OBJECT_ID": "22222222-2222-2222-2222-222222222222",
        "STATE_FILE": str(state),
        "CALLS": str(tmp_path / "calls"),
        "CP_AZ_RETRY_DELAYS": "0 0 0",
        "CP_WAIT_INTERVAL": "0",
        "CP_VAULT_SKIP_VERIFY": "true",
    }
    return env, state


def item(name: str, soft: bool = False) -> dict[str, object]:
    return {
        "id": f"{VAULT}/backupFabrics/Azure/protectionContainers/vm/protectedItems/{name}",
        "name": name,
        "kind": "AzureIaasVM",
        "properties": {
            "resourceState": "SoftDeleted" if soft else "Registered",
            "backupManagementType": "DPM" if name.endswith("-dpm") else "AzureIaasVM",
            **({"deferredDeleteTimeInUTC": "2027-02-20T00:00:00Z"} if soft else {}),
        },
    }


def run(env: dict[str, str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["/bin/bash", str(COMMAND)],
        capture_output=True,
        text=True,
        env=env,
        timeout=15,
        check=False,
    )


def calls(env: dict[str, str]) -> list[list[str]]:
    return [json.loads(line) for line in Path(env["CALLS"]).read_text().splitlines()]


def test_preview_is_read_only(azure: tuple[dict[str, str], Path]) -> None:
    env, state = azure
    data = json.loads(state.read_text())
    data["items"] = [item("active"), item("deleted", True)]
    state.write_text(json.dumps(data))
    result = run(env)
    assert result.returncode == 0, result.stdout + result.stderr
    assert 'protected: "active"' in result.stdout and 'soft-deleted: "deleted"' in result.stdout
    assert json.loads(state.read_text()) == data
    assert not any(command[:3] == ["backup", "protection", "disable"] for command in calls(env))


def test_removes_active_and_soft_items_in_order(azure: tuple[dict[str, str], Path]) -> None:
    env, state = azure
    data = json.loads(state.read_text())
    data["items"] = [item("active"), item("deleted", True)]
    state.write_text(json.dumps(data))
    env["CP_ASSUME_YES"] = "true"
    result = run(env)
    assert result.returncode == 0, result.stdout + result.stderr
    operations = [c[:3] for c in calls(env)]
    active = operations.index(["backup", "protection", "disable"])
    undelete = operations.index(["backup", "protection", "undelete"])
    deleted = operations.index(["backup", "protection", "disable"], active + 1)
    vault = operations.index(["backup", "vault", "delete"])
    assert active < undelete < deleted < vault


def test_backup_contributor_alone_cannot_delete_vault(
    azure: tuple[dict[str, str], Path],
) -> None:
    env, state = azure
    data = json.loads(state.read_text())
    data["items"] = [item("active")]
    data["roles"] = [
        {
            "roleDefinitionId": (
                "/subscriptions/"
                f"{SUB}/providers/Microsoft.Authorization/roleDefinitions/"
                "5e467623-bb1f-42f4-a55d-6e525e11384b"
            ),
            "scope": VAULT,
        }
    ]
    state.write_text(json.dumps(data))
    env["CP_ASSUME_YES"] = "true"
    result = run(env)
    assert result.returncode == 3
    assert "Backup Contributor alone cannot delete the vault" in result.stdout + result.stderr
    assert json.loads(state.read_text()) == data
    mutations = (
        ["backup", "vault", "backup-properties", "set"],
        ["backup", "protection", "undelete"],
        ["backup", "protection", "disable"],
        ["backup", "vault", "delete"],
    )
    assert not any(c[: len(mutation)] == mutation for c in calls(env) for mutation in mutations)


def test_vault_preflight_accepts_owner_and_is_read_only(
    azure: tuple[dict[str, str], Path],
) -> None:
    env, state = azure
    data = json.loads(state.read_text())
    data["roles"] = [
        {
            "roleDefinitionId": (
                "/subscriptions/"
                f"{SUB}/providers/Microsoft.Authorization/roleDefinitions/"
                "8e3af657-a8ff-443c-a75c-2fe8c4bcb635"
            ),
            "scope": f"/subscriptions/{SUB}/resourceGroups/rg-test",
        }
    ]
    state.write_text(json.dumps(data))
    result = subprocess.run(
        ["/bin/bash", str(COMMAND), "--preflight"],
        capture_output=True,
        text=True,
        env=env,
        timeout=15,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert json.loads(state.read_text()) == data
    assert any(c[:3] == ["role", "assignment", "list"] for c in calls(env))
    mutations = (
        ["backup", "vault", "backup-properties", "set"],
        ["backup", "protection", "undelete"],
        ["backup", "protection", "disable"],
        ["backup", "vault", "delete"],
    )
    assert not any(c[: len(mutation)] == mutation for c in calls(env) for mutation in mutations)


def test_does_not_read_other_group(azure: tuple[dict[str, str], Path]) -> None:
    env, state = azure
    data = json.loads(state.read_text())
    data["vaults"][0]["id"] = VAULT.replace("rg-test", "other-group")
    state.write_text(json.dumps(data))
    env["CP_ASSUME_YES"] = "true"
    result = run(env)
    assert result.returncode == 0, result.stdout + result.stderr
    assert not any(c[:2] == ["backup", "item"] for c in calls(env))


def test_retention_returns_resume_date(azure: tuple[dict[str, str], Path]) -> None:
    env, state = azure
    data = json.loads(state.read_text())
    data["items"] = [item("deleted", True)]
    data["soft_state"] = "AlwaysOn"
    state.write_text(json.dumps(data))
    env["CP_ASSUME_YES"] = "true"
    result = run(env)
    assert result.returncode == 75
    assert "2027-02-20" in result.stdout
    assert "./deploy.sh --yes vault-remove" in result.stdout


def test_expired_deadline_is_resumable(azure: tuple[dict[str, str], Path]) -> None:
    env, _ = azure
    env.update(CP_MAX_MINUTES="1", CP_MAX_END_EPOCH="1")
    result = run(env)
    assert result.returncode == 75


def test_preview_escapes_item_names(azure: tuple[dict[str, str], Path]) -> None:
    env, state = azure
    data = json.loads(state.read_text())
    entry = item("valid")
    entry["name"] = "sql/database\nnext"
    data["items"] = [entry]
    state.write_text(json.dumps(data))
    result = run(env)
    assert result.returncode == 0
    assert r"sql/database\nnext" in result.stdout


def test_preview_does_not_filter_management_types(azure: tuple[dict[str, str], Path]) -> None:
    env, state = azure
    data = json.loads(state.read_text())
    entry = item("other")
    entry["properties"]["backupManagementType"] = "DPM"
    data["items"] = [entry]
    state.write_text(json.dumps(data))
    result = run(env)
    assert result.returncode == 0
    assert 'manual: DPM "other"' in result.stdout
    assert not any(
        c[:3] == ["backup", "item", "list"] and "--backup-management-type" in c for c in calls(env)
    )


@pytest.mark.parametrize("management", ["AzureStorage", "AzureWorkload"])
def test_item_types_with_manual_container_are_also_marked_manual(
    azure: tuple[dict[str, str], Path], management: str
) -> None:
    env, state = azure
    data = json.loads(state.read_text())
    entry = item("needs-manual-container")
    entry["properties"]["backupManagementType"] = management
    data["items"] = [entry]
    state.write_text(json.dumps(data))
    result = run(env)
    assert result.returncode == 0
    assert f'manual: {management} "needs-manual-container"' in result.stdout


def test_unsupported_soft_item_stops_before_mutation(azure: tuple[dict[str, str], Path]) -> None:
    env, state = azure
    data = json.loads(state.read_text())
    entry = item("deleted", True)
    entry["properties"]["backupManagementType"] = "MAB"
    data["items"] = [entry]
    state.write_text(json.dumps(data))
    env["CP_ASSUME_YES"] = "true"
    result = run(env)
    assert result.returncode == 1
    assert "manual fallback" in result.stdout
    assert not any(c[:3] == ["backup", "protection", "undelete"] for c in calls(env))


@pytest.mark.parametrize("soft", [False, True])
def test_unsupported_items_are_preflighted_before_mutation(
    azure: tuple[dict[str, str], Path], soft: bool
) -> None:
    env, state = azure
    data = json.loads(state.read_text())
    entry = item("protected-dpm", soft)
    entry["properties"]["backupManagementType"] = "DPM"
    data["items"] = [entry]
    state.write_text(json.dumps(data))
    env["CP_ASSUME_YES"] = "true"
    result = run(env)
    assert result.returncode == 1
    assert "manual cleanup required" in result.stdout.lower()
    mutations = (
        ["backup", "vault", "backup-properties", "set"],
        ["backup", "protection", "undelete"],
        ["backup", "protection", "disable"],
        ["backup", "vault", "delete"],
    )
    assert not any(c[: len(mutation)] == mutation for c in calls(env) for mutation in mutations)


def test_all_vaults_are_preflighted_before_any_mutation(
    azure: tuple[dict[str, str], Path],
) -> None:
    env, state = azure
    data = json.loads(state.read_text())
    second_vault = VAULT.replace("vault1", "vault2")
    data["vaults"].append(
        {
            "id": second_vault,
            "name": "vault2",
            "type": "Microsoft.RecoveryServices/vaults",
        }
    )
    supported = item("active")
    unsupported = item("legacy")
    unsupported["id"] = unsupported["id"].replace("vault1", "vault2")
    unsupported["properties"]["backupManagementType"] = "DPM"
    data["items"] = [supported, unsupported]
    state.write_text(json.dumps(data))
    env["CP_ASSUME_YES"] = "true"
    result = run(env)
    assert result.returncode == 1
    calls_made = calls(env)
    mutations = (
        ["backup", "vault", "backup-properties", "set"],
        ["backup", "protection", "undelete"],
        ["backup", "protection", "disable"],
        ["backup", "vault", "delete"],
    )
    assert not any(c[: len(mutation)] == mutation for c in calls_made for mutation in mutations)
    assert sum(c[:3] == ["backup", "item", "list"] for c in calls_made) == 2


def test_preview_marks_unsupported_items_and_containers_manual(
    azure: tuple[dict[str, str], Path],
) -> None:
    env, state = azure
    data = json.loads(state.read_text())
    entry = item("unsupported")
    entry["properties"]["backupManagementType"] = "MAB"
    data["items"] = [entry]
    data["containers"] = [
        {
            "name": "mars-server",
            "kind": "MAB",
            "properties": {"backupManagementType": "MAB"},
        }
    ]
    state.write_text(json.dumps(data))
    before = json.loads(state.read_text())
    result = run(env)
    assert result.returncode == 0
    assert 'manual: MAB "unsupported"' in result.stdout
    assert 'manual: MAB "mars-server"' in result.stdout
    assert "Manual fallback: section 16.6" in result.stdout
    assert json.loads(state.read_text()) == before
    assert not any(c[:3] == ["backup", "protection", "disable"] for c in calls(env))


@pytest.mark.parametrize("container_type", ["MAB", "AzureStorage", "AzureWorkload"])
def test_registered_container_blocks_before_mutation(
    azure: tuple[dict[str, str], Path], container_type: str
) -> None:
    env, state = azure
    data = json.loads(state.read_text())
    data["containers"] = [
        {
            "name": "registered-resource",
            "kind": container_type,
            "properties": {"backupManagementType": container_type},
        }
    ]
    state.write_text(json.dumps(data))
    env["CP_ASSUME_YES"] = "true"
    result = run(env)
    assert result.returncode == 1
    assert "registered-resource" in result.stdout
    mutations = (
        ["backup", "protection", "undelete"],
        ["backup", "protection", "disable"],
        ["backup", "vault", "backup-properties", "set"],
        ["backup", "vault", "delete"],
    )
    assert not any(c[: len(mutation)] == mutation for c in calls(env) for mutation in mutations)


def test_retention_uses_original_resume_command(azure: tuple[dict[str, str], Path]) -> None:
    env, state = azure
    data = json.loads(state.read_text())
    data["items"] = [item("deleted", True)]
    data["soft_state"] = "AlwaysOn"
    state.write_text(json.dumps(data))
    env.update(CP_ASSUME_YES="true", CP_VAULT_RESUME="./deploy.sh --yes down --all")
    result = run(env)
    assert result.returncode == 75
    assert "Resume with ./deploy.sh --yes down --all" in result.stdout
