"""Tests for preparing and retiring the test subscription."""

# ruff: noqa: S603, S607

from __future__ import annotations

import json
import os
import re
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "scripts/bootstrap-test-subscription.sh"
SUBSCRIPTION = "test-subscription"
RESOURCE_GROUP = "rg-test"
REPO = "example/test-repository"


def _run(env: dict[str, str], *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [
            "bash",
            str(SCRIPT),
            "--subscription",
            SUBSCRIPTION,
            "--resource-group",
            RESOURCE_GROUP,
            "--repo",
            REPO,
            *args,
        ],
        capture_output=True,
        check=False,
        text=True,
        env=env,
        cwd=ROOT,
        timeout=30,
    )


def _calls(env: dict[str, str], executable: str) -> list[list[str]]:
    path = Path(env["FAKE_LOG"])
    if not path.exists():
        return []
    return [
        entry["args"]
        for line in path.read_text(encoding="utf-8").splitlines()
        if (entry := json.loads(line))["command"] == executable
    ]


def _mutations(calls: list[list[str]]) -> list[list[str]]:
    return [
        call
        for call in calls
        if call[:2]
        in (
            ["account", "set"],
            ["provider", "register"],
            ["group", "create"],
            ["group", "update"],
            ["group", "delete"],
            ["identity", "create"],
        )
        or call[:3]
        in (
            ["identity", "federated-credential", "create"],
            ["role", "assignment", "create"],
            ["role", "assignment", "delete"],
        )
    ]


def _output(result: subprocess.CompletedProcess[str]) -> str:
    return result.stdout + result.stderr


@pytest.fixture
def environment(tmp_path: Path) -> dict[str, str]:
    # The stand-ins persist their resources between invocations of the setup script.
    state = tmp_path / "state.json"
    state.write_text("{}", encoding="utf-8")
    for command in ("az", "gh", "curl"):
        stand_in = tmp_path / command
        stand_in.write_text(FAKE_CLI, encoding="utf-8")
        stand_in.chmod(0o755)
    return {
        **os.environ,
        "PATH": f"{tmp_path}:{os.environ['PATH']}",
        "FAKE_STATE": str(state),
        "FAKE_LOG": str(tmp_path / "calls.jsonl"),
        "BOOTSTRAP_RETRY_SECONDS": "0",
    }


FAKE_CLI = """#!/usr/bin/env python3
import json
import os
import sys
from pathlib import Path

command = Path(sys.argv[0]).name
args = sys.argv[1:]
state_path = Path(os.environ["FAKE_STATE"])
state = json.loads(state_path.read_text(encoding="utf-8"))
with Path(os.environ["FAKE_LOG"]).open("a", encoding="utf-8") as log:
    log.write(json.dumps({"command": command, "args": args}) + "\\n")

def option(name, default=""):
    try:
        return args[args.index(name) + 1]
    except (ValueError, IndexError):
        return default

def save():
    state_path.write_text(json.dumps(state), encoding="utf-8")

def emit(value):
    if option("-o") == "tsv" or option("--output") == "tsv":
        if isinstance(value, bool):
            print(str(value).lower())
        elif value is not None:
            print(value)
    else:
        print(json.dumps(value))

rg_id = "/subscriptions/test-subscription/resourceGroups/rg-test"
identity_id = (rg_id + "/providers/Microsoft.ManagedIdentity/userAssignedIdentities/"
               "id-critical-path-github")
principal = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"
client = "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb"
tenant = "cccccccc-cccc-4ccc-8ccc-cccccccccccc"
local_id = "11111111-2222-4333-8444-555555555555"
runtime_id = "66666666-7777-4888-9999-aaaaaaaaaaaa"

if command == "curl":
    emit({"id": 456, "owner": {"id": 123}})
    sys.exit(0)
if command == "gh":
    if args[:2] == ["auth", "status"]:
        sys.exit(0)
    if args[:2] == ["variable", "set"]:
        state.setdefault("variables", {})[args[2]] = option("--body")
        save()
        sys.exit(0)
    if args[:2] == ["variable", "get"]:
        value = state.get("variables", {}).get(args[2])
        if value is None:
            sys.exit(1)
        print(value)
        sys.exit(0)
    if args[:2] == ["variable", "list"]:
        emit([{"name": name, "value": value}
              for name, value in state.get("variables", {}).items()])
        sys.exit(0)
    print("Unexpected gh command: " + repr(args), file=sys.stderr)
    sys.exit(2)
if args[:2] == ["vm", "list-skus"]:
    sizes = {
        "Standard_D4s_v6": ("standardDSv6Family", 4),
        "Standard_D8s_v6": ("standardDSv6Family", 8),
        "Standard_E32s_v6": ("standardESv6Family", 32),
    }
    if option("--size"):
        sizes = {option("--size"): sizes[option("--size")]}
    emit([{"name": size, "family": family, "resourceType": "virtualMachines",
           "capabilities": [{"name": "vCPUs", "value": str(cores)}],
           "restrictions": []} for size, (family, cores) in sizes.items()])
    sys.exit(0)
if args[:2] == ["vm", "list-usage"]:
    emit([
        {"name": {"value": "standardDSv6Family"}, "currentValue": 0,
         "limit": 12 if state.get("quota_gap") else 100},
        {"name": {"value": "standardESv6Family"}, "currentValue": 0, "limit": 100},
        {"name": {"value": "cores"}, "currentValue": 0, "limit": 200},
    ])
    sys.exit(0)
if args[:3] == ["cognitiveservices", "model", "list"]:
    model = {"kind": "OpenAI", "model": {"name": "gpt-5.4-mini",
             "version": "2026-03-17", "skus": [{"name": "DataZoneStandard"}]}}
    emit([] if state.get("model_missing") else [model])
    sys.exit(0)
if args[:3] == ["cognitiveservices", "usage", "list"]:
    quota = {"name": {"value": "OpenAI.DataZoneStandard.gpt-5.4-mini"},
             "currentValue": 0, "limit": 100}
    emit([] if state.get("ai_quota_missing") else [quota])
    sys.exit(0)
if args[:2] == ["account", "show"]:
    if option("--query") == "tenantId":
        emit(tenant)
    else:
        emit({"id": "test-subscription", "tenantId": tenant,
              "user": {"name": "owner@example.test"}})
elif args[:3] == ["role", "assignment", "list"]:
    if "--all" in args and "--scope" in args:
        print("--all and --scope cannot be used together", file=sys.stderr)
        sys.exit(2)
    if option("--assignee"):
        emit([{"roleDefinitionName": "Owner", "scope": "/subscriptions/test-subscription"}]
             if state.get("owner", True) else [])
    else:
        emit(state.get("roles", []))
elif args[:3] == ["role", "definition", "list"]:
    emit({
        "Owner": "11111111-1111-4111-8111-111111111111",
        "User Access Administrator": "22222222-2222-4222-8222-222222222222",
        "Role Based Access Control Administrator": "33333333-3333-4333-8333-333333333333",
    }[option("--name")])
elif args[:3] == ["role", "assignment", "create"]:
    roles = state.setdefault("roles", [])
    roles.append({"roleDefinitionName": option("--role"), "scope": option("--scope"),
                  "condition": option("--condition"),
                  "conditionVersion": option("--condition-version"),
                  "id": "/roleAssignments/" + str(len(roles))})
    save()
elif args[:3] == ["role", "assignment", "delete"]:
    state["roles"] = [role for role in state.get("roles", []) if role["id"] != option("--ids")]
    save()
elif args[:2] == ["provider", "register"]:
    state.setdefault("providers", []).append(option("--namespace"))
    save()
elif args[:2] == ["provider", "show"]:
    if option("--expand"):
        emit({"resourceTypes": [{"resourceType": "clusters", "locations": ["West Europe"]}]})
    else:
        status = "NotRegistered"
        if option("--namespace") in state.get("providers", []):
            status = "Registered"
        emit(status)
elif args[:2] == ["group", "show"]:
    if state.get("group_read_fails"):
        sys.exit(1)
    if not state.get("group"):
        sys.exit(3)
    emit({"id": rg_id, "location": "swedencentral", "tags": state.get("tags", {})})
elif args[:2] == ["group", "exists"]:
    emit(bool(state.get("group")))
elif args[:2] == ["group", "create"]:
    state["group"] = True
    save()
elif args[:2] == ["group", "update"]:
    tags = state.setdefault("tags", {})
    for arg in args:
        if arg.startswith("tags.") and "=" in arg:
            name, value = arg[5:].split("=", 1)
            tags[name] = value
    save()
elif args[:2] == ["group", "delete"]:
    state["group"] = False
    state["identity"] = False
    save()
elif args[:3] == ["ad", "sp", "list"]:
    emit(local_id if "1412d89f" in option("--filter") else runtime_id)
elif args[:2] == ["identity", "show"]:
    if state.get("identity_read_fails"):
        sys.exit(1)
    if not state.get("identity"):
        sys.exit(3)
    query = option("--query")
    emit({"clientId": client, "principalId": principal}.get(
        query, {"clientId": client, "principalId": principal, "id": identity_id}))
elif args[:2] == ["identity", "list"]:
    emit([{"id": identity_id, "name": "id-critical-path-github"}]
         if state.get("identity") else [])
elif args[:2] == ["identity", "create"]:
    state["identity"] = True
    save()
elif args[:3] == ["identity", "federated-credential", "show"]:
    credential = state.get("credentials", {}).get(option("--name"))
    if not credential:
        sys.exit(3)
    emit(credential)
elif args[:3] == ["identity", "federated-credential", "list"]:
    emit([dict(value, name=name) for name, value in state.get("credentials", {}).items()])
elif args[:3] == ["identity", "federated-credential", "create"]:
    state.setdefault("credentials", {})[option("--name")] = {
        "issuer": option("--issuer"), "subject": option("--subject"),
        "audiences": [option("--audiences")],
    }
    save()
elif args[:2] == ["resource", "list"]:
    if state.get("resource_list_fails"):
        sys.exit(1)
    if state.get("malformed_resources"):
        print("not-json")
        sys.exit(0)
    resources = [{"id": identity_id, "name": "id-critical-path-github",
                  "type": "Microsoft.ManagedIdentity/userAssignedIdentities"}]
    if state.get("extra_resources"):
        resources.append({"id": rg_id + "/providers/Microsoft.Storage/storageAccounts/other",
                          "name": "other", "type": "Microsoft.Storage/storageAccounts"})
    emit(resources)
elif args[:2] == ["keyvault", "list-deleted"] or args[:3] in (
    ["cognitiveservices", "account", "list-deleted"], ["apim", "deletedservice", "list"]
):
    emit(state.get("deleted", {}).get(args[0], []))
else:
    print("Unexpected az command: " + repr(args), file=sys.stderr)
    sys.exit(2)
"""


def _update_state(env: dict[str, str], **values: object) -> None:
    path = Path(env["FAKE_STATE"])
    state = json.loads(path.read_text(encoding="utf-8"))
    state.update(values)
    path.write_text(json.dumps(state), encoding="utf-8")


def test_full_setup_and_second_run_are_idempotent(environment: dict[str, str]) -> None:
    result = _run(environment)
    assert result.returncode == 0, _output(result)
    az_calls = _calls(environment, "az")
    registered = [call for call in az_calls if call[:2] == ["provider", "register"]]
    loop = re.search(r"for ns in (.*?); do", SCRIPT.read_text(encoding="utf-8"), re.S)
    assert loop is not None
    expected = re.findall(r"Microsoft\.[A-Za-z]+", loop.group(1))
    names = [call[call.index("--namespace") + 1] for call in registered]
    assert names == expected
    assert len(names) == len(set(names))
    assert {"Microsoft.AzureStackHCI", "Microsoft.KubernetesRuntime"} <= set(names)
    assert any(call[:2] == ["group", "create"] for call in az_calls)
    assert any(call[:2] == ["identity", "create"] for call in az_calls)
    credentials = [
        call for call in az_calls if call[:3] == ["identity", "federated-credential", "create"]
    ]
    assert len(credentials) == 2
    subjects = [call[call.index("--subject") + 1] for call in credentials]
    assert f"repo:{REPO}:ref:refs/heads/main" in subjects
    assert all(subject.endswith(":ref:refs/heads/main") for subject in subjects)
    assignments = [call for call in az_calls if call[:3] == ["role", "assignment", "create"]]
    assert {call[call.index("--role") + 1] for call in assignments} == {
        "Contributor",
        "Role Based Access Control Administrator",
        "Reader",
    }
    for call in assignments:
        role = call[call.index("--role") + 1]
        scope = call[call.index("--scope") + 1]
        if role == "Reader":
            assert scope == f"/subscriptions/{SUBSCRIPTION}"
        else:
            assert scope == f"/subscriptions/{SUBSCRIPTION}/resourceGroups/{RESOURCE_GROUP}"
        if role == "Role Based Access Control Administrator":
            assert "--condition" in call
    assert any(
        call[:2] == ["group", "update"]
        and "cpAzureLocalProviderObjectId" in " ".join(call)
        and "cpKubernetesRuntimeObjectId" in " ".join(call)
        for call in az_calls
    )
    variables = [call for call in _calls(environment, "gh") if call[:2] == ["variable", "set"]]
    assert {call[2] for call in variables} == {
        "AZURE_CLIENT_ID",
        "AZURE_TENANT_ID",
        "AZURE_SUBSCRIPTION_ID",
        "AZURE_RESOURCE_GROUP",
        "AZURE_LOCATION",
    }
    variable_values = {call[2]: call[call.index("--body") + 1] for call in variables}
    assert variable_values == {
        "AZURE_CLIENT_ID": "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb",
        "AZURE_TENANT_ID": "cccccccc-cccc-4ccc-8ccc-cccccccccccc",
        "AZURE_SUBSCRIPTION_ID": SUBSCRIPTION,
        "AZURE_RESOURCE_GROUP": RESOURCE_GROUP,
        "AZURE_LOCATION": "swedencentral",
    }
    first_az_count = len(az_calls)
    first_gh_count = len(_calls(environment, "gh"))
    result = _run(environment)
    assert result.returncode == 0, _output(result)
    assert not _mutations(_calls(environment, "az")[first_az_count:])
    assert not [
        call
        for call in _calls(environment, "gh")[first_gh_count:]
        if call[:2] in (["variable", "set"], ["secret", "set"])
    ]
    before_check = len(_calls(environment, "az"))
    result = _run(environment, "--check")
    assert result.returncode == 0, _output(result)
    assert not _mutations(_calls(environment, "az")[before_check:])


def test_check_mode_reports_missing_items_without_changes(environment: dict[str, str]) -> None:
    result = _run(environment, "--check")
    assert result.returncode == 1, _output(result)
    assert "missing" in _output(result).lower() or "notregistered" in _output(result).lower()
    assert not _mutations(_calls(environment, "az"))
    assert not [
        call
        for call in _calls(environment, "gh")
        if call[:2] in (["variable", "set"], ["secret", "set"])
    ]


def test_check_mode_detects_wrong_github_variable(environment: dict[str, str]) -> None:
    result = _run(environment)
    assert result.returncode == 0, _output(result)
    path = Path(environment["FAKE_STATE"])
    state = json.loads(path.read_text(encoding="utf-8"))
    state["variables"]["AZURE_RESOURCE_GROUP"] = "different-group"
    path.write_text(json.dumps(state), encoding="utf-8")
    az_before = len(_calls(environment, "az"))
    gh_before = len(_calls(environment, "gh"))
    result = _run(environment, "--check")
    row = next(line for line in result.stdout.splitlines() if "AZURE_RESOURCE_GROUP" in line)
    assert result.returncode == 1
    assert "missing" in row.lower() or "incorrect" in row.lower()
    assert not _mutations(_calls(environment, "az")[az_before:])
    assert not [
        call
        for call in _calls(environment, "gh")[gh_before:]
        if call[:2] in (["variable", "set"], ["secret", "set"])
    ]


def test_owner_denial_precedes_every_mutation(environment: dict[str, str]) -> None:
    _update_state(environment, owner=False)
    result = _run(environment)
    assert result.returncode != 0
    assert "owner" in _output(result).lower()
    assert not _mutations(_calls(environment, "az"))
    assert not [
        call
        for call in _calls(environment, "gh")
        if call[:2] in (["variable", "set"], ["secret", "set"])
    ]


def test_skip_github_prints_variables_without_calling_gh(environment: dict[str, str]) -> None:
    result = _run(environment, "--skip-github")
    assert result.returncode == 0, _output(result)
    for name in (
        "AZURE_CLIENT_ID",
        "AZURE_TENANT_ID",
        "AZURE_SUBSCRIPTION_ID",
        "AZURE_RESOURCE_GROUP",
        "AZURE_LOCATION",
    ):
        assert name in result.stdout
    assert not _calls(environment, "gh")


def test_vm_family_quota_gap_reports_needed_and_available(environment: dict[str, str]) -> None:
    _update_state(environment, quota_gap=True)
    result = _run(environment, "--check")
    output = _output(result)
    assert result.returncode == 1
    row = next(line for line in output.splitlines() if "standarddsv6family" in line.lower())
    assert "20" in row
    assert "12" in row


@pytest.mark.parametrize("gap", ["model_missing", "ai_quota_missing"])
def test_missing_model_or_ai_quota_is_reported(environment: dict[str, str], gap: str) -> None:
    _update_state(environment, **{gap: True})
    result = _run(environment, "--check")
    output = _output(result).lower()
    assert result.returncode == 1
    rows = [line for line in output.splitlines() if "gpt-5.4-mini" in line]
    target = next(line for line in rows if ("quota" in line) == (gap == "ai_quota_missing"))
    assert "missing" in target or "unavailable" in target or "not available" in target


def test_remove_refuses_nonempty_group_without_calling_github(environment: dict[str, str]) -> None:
    assert _run(environment).returncode == 0
    _update_state(environment, extra_resources=True)
    az_before = len(_calls(environment, "az"))
    gh_before = len(_calls(environment, "gh"))
    result = _run(environment, "--remove", "--yes")
    assert result.returncode != 0
    assert "resource" in _output(result).lower()
    assert not _mutations(_calls(environment, "az")[az_before:])
    assert not _calls(environment, "gh")[gh_before:]


@pytest.mark.parametrize(
    "failure",
    ["resource_list_fails", "group_read_fails", "identity_read_fails", "malformed_resources"],
)
def test_remove_fails_closed_on_read_error(environment: dict[str, str], failure: str) -> None:
    assert _run(environment).returncode == 0
    _update_state(environment, **{failure: True})
    az_before = len(_calls(environment, "az"))
    gh_before = len(_calls(environment, "gh"))
    result = _run(environment, "--remove", "--yes")
    assert result.returncode != 0
    assert not _mutations(_calls(environment, "az")[az_before:])
    assert not _calls(environment, "gh")[gh_before:]


def test_remove_dry_run_changes_nothing_and_does_not_call_github(
    environment: dict[str, str],
) -> None:
    assert _run(environment).returncode == 0
    az_before = len(_calls(environment, "az"))
    gh_before = len(_calls(environment, "gh"))
    _run(environment, "--remove")
    assert not _mutations(_calls(environment, "az")[az_before:])
    assert not _calls(environment, "gh")[gh_before:]


def test_remove_empty_group_deletes_assignments_and_group_without_github(
    environment: dict[str, str],
) -> None:
    assert _run(environment).returncode == 0
    az_before = len(_calls(environment, "az"))
    gh_before = len(_calls(environment, "gh"))
    result = _run(environment, "--remove", "--yes")
    assert result.returncode == 0, _output(result)
    calls = _calls(environment, "az")[az_before:]
    deletions = [
        index for index, call in enumerate(calls) if call[:3] == ["role", "assignment", "delete"]
    ]
    group_delete = next(
        index for index, call in enumerate(calls) if call[:2] == ["group", "delete"]
    )
    assert deletions
    assert max(deletions) < group_delete
    assert not _calls(environment, "gh")[gh_before:]


def test_force_removes_nonempty_group_without_purging_or_calling_github(
    environment: dict[str, str],
) -> None:
    assert _run(environment).returncode == 0
    _update_state(environment, extra_resources=True)
    az_before = len(_calls(environment, "az"))
    gh_before = len(_calls(environment, "gh"))
    result = _run(environment, "--remove", "--yes", "--force")
    assert result.returncode == 0, _output(result)
    calls = _calls(environment, "az")[az_before:]
    assert any(call[:2] == ["group", "delete"] for call in calls)
    assert not any("purge" in call for call in calls)
    assert not _calls(environment, "gh")[gh_before:]


def test_remove_lists_soft_deleted_resources_without_purging(environment: dict[str, str]) -> None:
    result = _run(environment)
    assert result.returncode == 0, _output(result)
    _update_state(
        environment,
        deleted={
            "keyvault": [
                {"name": "old-vault", "location": "swedencentral"},
                {"name": "other-region-vault", "location": "westus"},
            ],
            "cognitiveservices": [
                {"name": "old-ai", "location": "swedencentral", "resourceGroup": RESOURCE_GROUP}
            ],
            "apim": [{"name": "old-apim", "location": "swedencentral"}],
        },
    )
    az_before = len(_calls(environment, "az"))
    gh_before = len(_calls(environment, "gh"))
    result = _run(environment, "--remove", "--yes")
    assert result.returncode == 0, _output(result)
    for expected in (
        "old-vault",
        "old-ai",
        "old-apim",
        "keyvault purge",
        "account purge",
        "deletedservice purge",
    ):
        assert expected in result.stdout
    assert "other-region-vault" not in result.stdout
    assert not any("purge" in call for call in _calls(environment, "az")[az_before:])
    assert not _calls(environment, "gh")[gh_before:]
