"""Tests for preparing and retiring the test subscription."""

# ruff: noqa: S603, S607

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from tests.infra import tools
from tests.infra.tools import compiled_parameter_file, compiled_template, provider_names

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "scripts/bootstrap-test-subscription.sh"
SUBSCRIPTION = "test-subscription"
RESOURCE_GROUP = "rg-test"
REPO = "example/test-repository"
_STANDARD_SETUP_STATE: str | None = None


def _real_bicep() -> str:
    executable = shutil.which("bicep")
    if executable is None:
        raise RuntimeError("Bicep CLI is required for bootstrap subscription tests.")
    return executable


def _run(env: dict[str, str], *args: str) -> subprocess.CompletedProcess[str]:
    federation = []
    if "--no-federation" not in args and "--remove" not in args:
        federation = ["--github-federation"]
        if "--check" not in args:
            federation.append("--confirm-subjects")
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
            *federation,
            *args,
        ],
        capture_output=True,
        check=False,
        text=True,
        env=env,
        cwd=ROOT,
        timeout=180,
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


def test_provider_wait_reads_delayed_output(tmp_path: Path) -> None:
    az = tmp_path / "az"
    az.write_text("#!/usr/bin/env bash\nsleep 2\nprintf 'Registered\\n'\n", encoding="utf-8")
    az.chmod(0o755)
    source = SCRIPT.read_text(encoding="utf-8").split("provider_state_before_deadline() {", 1)[1]
    source = "provider_state_before_deadline() {" + source.split("\ninspect() {", 1)[0]
    result = subprocess.run(
        [
            "bash",
            "-c",
            "set -euo pipefail\nSUBSCRIPTION=test-subscription\n"
            + source
            + '\nprovider_state_before_deadline Example 30\nprintf "%s" "$state"\n',
        ],
        capture_output=True,
        check=False,
        text=True,
        env={**os.environ, "PATH": f"{tmp_path}:{os.environ['PATH']}"},
        cwd=ROOT,
        timeout=60,
    )
    assert result.returncode == 0
    assert result.stdout == "Registered"
    assert "Bad file descriptor" not in result.stderr


def test_setup_reports_provider_query_timeout(tmp_path: Path) -> None:
    az = tmp_path / "az"
    az.write_text(
        '#!/usr/bin/env bash\nif [ ! -e "$MARKER" ]; then\n'
        '  touch "$MARKER"\n  echo Registered\nelse\n  sleep 30\nfi\n',
        encoding="utf-8",
    )
    az.chmod(0o755)
    source = SCRIPT.read_text(encoding="utf-8")
    provider = source.split("provider_state_before_deadline() {", 1)[1].split("\ninspect() {", 1)[0]
    setup = source.split("setup() {", 1)[1].split("\nsoft_deleted() {", 1)[0]
    source = "provider_state_before_deadline() {" + provider + "\nsetup() {" + setup
    result = subprocess.run(
        [
            "bash",
            "-c",
            "set -euo pipefail\nSUBSCRIPTION=test-subscription\nNO_FEDERATION=1\n"
            + source
            + "\npreflight() { :; }\nget_repo_subjects() { :; }\n"
            + "role_condition() { :; }\nproviders=(Example)\nsetup\n",
        ],
        capture_output=True,
        check=False,
        text=True,
        env={
            **os.environ,
            "PATH": f"{tmp_path}:{os.environ['PATH']}",
            "MARKER": str(tmp_path / "called"),
            "CP_AZ_CALL_TIMEOUT": "2",
        },
        cwd=ROOT,
        timeout=60,
    )
    assert result.returncode != 0
    assert "Provider registration timed out or could not be read" in result.stderr
    assert "Example" in result.stderr


def test_provider_wait_continues_when_pending_set_shrinks() -> None:
    source = SCRIPT.read_text(encoding="utf-8").split("wait_for_providers() {", 1)[1]
    source = "wait_for_providers() {" + source.split("\ninspect() {", 1)[0]
    result = subprocess.run(
        [
            "bash",
            "-c",
            "set -euo pipefail\n"
            + source
            + "\nproviders=(One Two Three)\n"
            + "provider_state_before_deadline() { "
            + 'state=Registering; if (( SECONDS >= 600 )) && [ "$1" = One ]; then '
            + "state=Registered; fi; "
            + 'if (( SECONDS >= 1200 )) && [ "$1" = Two ]; then '
            + "state=Registered; fi; "
            + "if (( SECONDS >= 1800 )); then state=Registered; fi; }\n"
            + "sleep() { SECONDS=$((SECONDS + 600)); }\n"
            + "SECONDS=0\nwait_for_providers\n",
        ],
        capture_output=True,
        check=False,
        text=True,
        cwd=ROOT,
        timeout=10,
    )
    assert result.returncode == 0, result.stderr
    assert "Three" in result.stdout


def test_provider_wait_reports_stalled_pending_providers() -> None:
    source = SCRIPT.read_text(encoding="utf-8").split("wait_for_providers() {", 1)[1]
    source = "wait_for_providers() {" + source.split("\ninspect() {", 1)[0]
    result = subprocess.run(
        [
            "bash",
            "-c",
            "set -euo pipefail\n"
            + source
            + "\nproviders=(Example)\nCP_STALL_SECONDS=1200\n"
            + "provider_state_before_deadline() { state=Registering; }\n"
            + "sleep() { SECONDS=$((SECONDS + 600)); }\n"
            + "SECONDS=0\nwait_for_providers\n",
        ],
        capture_output=True,
        check=False,
        text=True,
        cwd=ROOT,
        timeout=10,
    )
    assert result.returncode == 4
    assert "stalled: Example" in result.stderr


def test_bootstrap_fixture_requires_real_bicep(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(shutil, "which", lambda _: None)
    with pytest.raises(RuntimeError, match="Bicep CLI is required"):
        _real_bicep()


def test_parameter_cache_respects_environment(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[list[str]] = []

    def build(command: list[str]) -> str:
        calls.append(command)
        return os.environ["CP_GENERATION"]

    monkeypatch.setenv("PYTEST_XDIST_TESTRUNUID", "parameter-values")
    monkeypatch.setattr(tools.tempfile, "gettempdir", lambda: str(tmp_path))
    monkeypatch.setattr(tools, "_run_bicep", build)
    monkeypatch.setenv("CP_GENERATION", "first")
    path = str(tmp_path / "test.bicepparam")
    assert compiled_parameter_file(path, "bicep") == "first"
    assert compiled_parameter_file(path, "bicep") == "first"
    monkeypatch.setenv("CP_GENERATION", "second")
    assert compiled_parameter_file(path, "bicep") == "second"
    assert len(calls) == 2
    assert not (tmp_path / "critical-path-bicep-parameter-values").exists()


def test_parameter_cache_is_shared_without_environment_values(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[list[str]] = []

    def build(command: list[str]) -> str:
        calls.append(command)
        return "compiled parameters"

    for name in tuple(os.environ):
        if name.startswith("CP_") or name == "AZURE_LOCATION":
            monkeypatch.delenv(name)
    monkeypatch.setenv("PYTEST_XDIST_TESTRUNUID", "parameter-cache")
    monkeypatch.setattr(tools.tempfile, "gettempdir", lambda: str(tmp_path))
    monkeypatch.setattr(tools, "_run_bicep", build)
    path = str(tmp_path / "test.bicepparam")
    assert compiled_parameter_file(path, "bicep") == "compiled parameters"
    tools._cached_bicep.cache_clear()
    assert compiled_parameter_file(path, "bicep") == "compiled parameters"
    assert len(calls) == 1


@pytest.fixture(scope="session")
def compiled_templates() -> dict[str, dict[str, object]]:
    templates = {}
    bicep = _real_bicep()
    for name in ("platform", "cloud-zone"):
        templates[name] = json.loads(
            compiled_template(str(ROOT / f"infra/{name}/main.bicep"), bicep)
        )
    return templates


@pytest.fixture(scope="session")
def compiled_parameters() -> dict[str, str]:
    parameters = {}
    bicep = _real_bicep()
    for name in ("platform", "cloud-zone"):
        parameters[name] = compiled_parameter_file(
            str(ROOT / f"infra/{name}/test.bicepparam"), bicep
        )
    return parameters


@pytest.fixture
def environment(
    tmp_path: Path,
    compiled_templates: dict[str, dict[str, object]],
    compiled_parameters: dict[str, str],
) -> dict[str, str]:
    # The stand-ins persist their resources between invocations of the setup script.
    state = tmp_path / "state.json"
    state.write_text("{}", encoding="utf-8")
    for command in ("az", "gh", "curl"):
        stand_in = tmp_path / command
        stand_in.write_text(FAKE_CLI, encoding="utf-8")
        stand_in.chmod(0o755)
    template_paths = {}
    for name, template in compiled_templates.items():
        template_path = tmp_path / f"{name}.json"
        template_path.write_text(json.dumps(template), encoding="utf-8")
        template_paths[name] = template_path
    parameter_paths = {}
    for name, parameters in compiled_parameters.items():
        parameter_path = tmp_path / f"{name}-parameters.json"
        parameter_path.write_text(parameters, encoding="utf-8")
        parameter_paths[name] = parameter_path
    bicep = tmp_path / "bicep"
    bicep.write_text(
        "#!/usr/bin/env bash\n"
        'if [ "$1" = "build" ] && [ "$2" = "--stdout" ]; then\n'
        '  if [[ "$3" == *"${FAKE_FAIL_TEMPLATE:-__no_failure__}" ]]; then exit 1; fi\n'
        '  case "$3" in\n'
        '    */platform/main.bicep) cat "$FAKE_PLATFORM_TEMPLATE"; exit $? ;;\n'
        '    */cloud-zone/main.bicep) cat "$FAKE_CLOUD_ZONE_TEMPLATE"; exit $? ;;\n'
        "  esac\n"
        "fi\n"
        'if [ "$#" -eq 3 ] && [ "$1" = "build-params" ] && [ "$3" = "--stdout" ]; then\n'
        '  case "$2" in\n'
        f'    "{ROOT}/infra/platform/test.bicepparam") '
        'cat "$FAKE_PLATFORM_PARAMETERS"; exit $? ;;\n'
        f'    "{ROOT}/infra/cloud-zone/test.bicepparam") '
        'cat "$FAKE_CLOUD_ZONE_PARAMETERS"; exit $? ;;\n'
        "  esac\n"
        "fi\n"
        'if [ -z "$FAKE_REAL_BICEP" ] || [ ! -x "$FAKE_REAL_BICEP" ]; then\n'
        '  echo "Real Bicep executable is unavailable." >&2; exit 127\n'
        "fi\n"
        'exec "$FAKE_REAL_BICEP" "$@"\n',
        encoding="utf-8",
    )
    bicep.chmod(0o755)
    return {
        **os.environ,
        "PATH": f"{tmp_path}:{os.environ['PATH']}",
        "FAKE_STATE": str(state),
        "FAKE_LOG": str(tmp_path / "calls.jsonl"),
        "FAKE_PLATFORM_TEMPLATE": str(template_paths["platform"]),
        "FAKE_CLOUD_ZONE_TEMPLATE": str(template_paths["cloud-zone"]),
        "FAKE_PLATFORM_PARAMETERS": str(parameter_paths["platform"]),
        "FAKE_CLOUD_ZONE_PARAMETERS": str(parameter_paths["cloud-zone"]),
        "FAKE_REAL_BICEP": _real_bicep(),
        "BOOTSTRAP_RETRY_SECONDS": "0",
        "BOOTSTRAP_PRINCIPAL_RETRY_SECONDS": "0",
        "GITHUB_REPOSITORY": "",
    }


@pytest.fixture
def prepared_environment(environment: dict[str, str]) -> dict[str, str]:
    global _STANDARD_SETUP_STATE

    state_path = Path(environment["FAKE_STATE"])
    log_path = Path(environment["FAKE_LOG"])
    if _STANDARD_SETUP_STATE is None:
        result = _run(environment)
        assert result.returncode == 0, _output(result)
        _STANDARD_SETUP_STATE = state_path.read_text(encoding="utf-8")
    else:
        state_path.write_text(_STANDARD_SETUP_STATE, encoding="utf-8")
    log_path.write_text("", encoding="utf-8")
    return environment


FAKE_CLI = """#!/usr/bin/env -S python3 -I -S
import json
import os
import sys

command = os.path.basename(sys.argv[0])
args = sys.argv[1:]
state_path = os.environ["FAKE_STATE"]
with open(state_path, encoding="utf-8") as source:
    state = json.load(source)
log_path = os.environ["FAKE_LOG"]
with open(log_path, "a", encoding="utf-8") as log:
    log.write(json.dumps({"command": command, "args": args}) + "\\n")
    log.flush()

def option(name, default=""):
    try:
        return args[args.index(name) + 1]
    except (ValueError, IndexError):
        return default

def save():
    serialized = json.dumps(state)
    with open(state_path, "w", encoding="utf-8") as destination:
        destination.write(serialized)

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
               + state.get("identity_name", "id-critical-path-github"))
principal = state.get("identity_principal", "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa")
client = "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb"
tenant = "cccccccc-cccc-4ccc-8ccc-cccccccccccc"
local_id = "11111111-2222-4333-8444-555555555555"
runtime_id = "66666666-7777-4888-9999-aaaaaaaaaaaa"

if command == "curl":
    if state.get("repo_read_fails"):
        sys.exit(1)
    emit({"id": 456, "owner": {"id": 123}})
    sys.exit(0)
if command == "gh":
    if args[:2] == ["auth", "status"]:
        sys.exit(1 if state.get("gh_signed_out") else 0)
    if args[:2] == ["repo", "view"]:
        if not state.get("configured_repo"):
            sys.exit(1)
        print(state["configured_repo"])
        sys.exit(0)
    if args[:1] == ["api"]:
        if state.get("repo_read_fails"):
            sys.exit(1)
        emit({"id": 456, "owner": {"id": 123}})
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
           "restrictions": state.get("restrictions", [])}
          for size, (family, cores) in sizes.items()])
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
    # Azure returns the usage of Azure OpenAI models as decimals.
    quota = {"name": {"value": "OpenAI.DataZoneStandard.gpt-5.4-mini"},
             "currentValue": float(state.get("ai_used", 0)),
             "limit": float(state.get("ai_limit", 100))}
    emit([] if state.get("ai_quota_missing") else [quota])
    sys.exit(0)
if args[:1] == ["version"]:
    emit({"azure-cli": "2.70.0"})
elif args[:3] == ["stack", "group", "--help"]:
    print("Azure deployment stack commands")
elif args[:3] == ["stack", "group", "list"]:
    emit(state.get("stacks", []))
elif args[:3] == ["stack", "group", "show"]:
    print("(DeploymentStackNotFound) Deployment stack not found.", file=sys.stderr)
    sys.exit(1)
elif args[:3] == ["backup", "item", "list"]:
    if state.get("backup_list_fails"):
        print("ERROR: (ServiceUnavailable) Backup inventory is unavailable.", file=sys.stderr)
        sys.exit(1)
    emit(state.get("backup_items", []))
elif args[:2] == ["account", "show"]:
    if state.get("account_read_fails"):
        sys.exit(1)
    if option("--query") == "tenantId":
        emit(tenant)
    elif option("--query") == "id":
        emit("test-subscription")
    else:
        emit({"id": "test-subscription", "tenantId": tenant,
              "user": {"name": state.get("sign_in_name", "owner@example.test"),
                       "type": state.get("principal_type", "user")}})
elif args[:3] == ["ad", "signed-in-user", "show"] or args[:3] == ["ad", "sp", "show"]:
    if state.get("principal_read_fails"):
        sys.exit(1)
    emit("dddddddd-dddd-4ddd-8ddd-dddddddddddd")
elif args[:3] == ["role", "assignment", "list"]:
    if "--all" in args and "--scope" in args:
        print("--all and --scope cannot be used together", file=sys.stderr)
        sys.exit(2)
    if option("--assignee"):
        if state.get("assignment_read_fails"):
            sys.exit(1)
        if option("--assignee") != "dddddddd-dddd-4ddd-8ddd-dddddddddddd":
            sys.exit(1)
        effective_roles = state.get(
            "effective_roles",
            [{"roleDefinitionName": "Owner", "scope": "/subscriptions/test-subscription"}]
            if state.get("owner", True) else [],
        )
        requested_scope = option("--scope")
        if requested_scope:
            requested_scope = requested_scope.lower()
            resource_group_scope = "/subscriptions/test-subscription/resourcegroups/rg-test"
            subscription_scope = "/subscriptions/test-subscription"

            def inherited_role(role):
                scope = (role.get("scope") or "").lower()
                if scope == requested_scope:
                    return True
                if "--include-inherited" not in args:
                    return False
                ancestors = ["/"]
                if requested_scope == resource_group_scope:
                    ancestors.append(subscription_scope)
                ancestors.append(
                    "/providers/microsoft.management/managementgroups/root"
                )
                return scope in ancestors

            effective_roles = [role for role in effective_roles if inherited_role(role)]
        emit(effective_roles)
    elif option("--assignee-object-id") and "--scope" in args and "--all" not in args:
        if state.get("assignment_read_fails"):
            sys.exit(1)
        if option("--assignee-object-id") != "dddddddd-dddd-4ddd-8ddd-dddddddddddd":
            sys.exit(1)
        effective_roles = state.get(
            "effective_roles",
            [{"roleDefinitionName": "Owner", "scope": "/subscriptions/test-subscription"}]
            if state.get("owner", True) else [],
        )
        requested_scope = option("--scope").lower()
        resource_group_scope = "/subscriptions/test-subscription/resourcegroups/rg-test"
        subscription_scope = "/subscriptions/test-subscription"

        def inherited_role(role):
            scope = (role.get("scope") or "").lower()
            if scope == requested_scope:
                return True
            if "--include-inherited" not in args:
                return False
            ancestors = ["/"]
            if requested_scope == resource_group_scope:
                ancestors.append(subscription_scope)
            ancestors.append("/providers/microsoft.management/managementgroups/root")
            return scope in ancestors

        effective_roles = [role for role in effective_roles if inherited_role(role)]
        if state.get("malformed_effective_roles"):
            effective_roles.append({"scope": requested_scope})
        emit(effective_roles)
    else:
        emit(state.get("roles", []))
elif args[:3] == ["role", "definition", "list"]:
    builtin_roles = {
        "Owner": "11111111-1111-4111-8111-111111111111",
        "User Access Administrator": "22222222-2222-4222-8222-222222222222",
        "Role Based Access Control Administrator": "33333333-3333-4333-8333-333333333333",
    }
    if option("--name") in builtin_roles:
        emit(builtin_roles[option("--name")])
    else:
        emit([
            role for role in state.get("role_definitions", [])
            if role.get("roleName", role.get("Name")) == option("--name")
        ])
elif args[:3] == ["role", "definition", "create"]:
    role_definition = json.loads(option("--role-definition"))
    state.setdefault("role_definitions", []).append(role_definition)
    save()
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
elif args[:2] == ["provider", "list"]:
    emit([{"namespace": name, "registrationState": "Registered"}
          for name in state.get("providers", [])])
elif args[:2] == ["provider", "show"]:
    if option("--expand"):
        provider = option("--namespace")
        if provider == "Microsoft.AzureStackHCI":
            types = ["clusters"]
            locations = ["West Europe"]
        else:
            import subprocess
            from pathlib import Path

            type_map = state.setdefault("regional_resource_types", {})
            if not type_map:
                for template_path in (
                    Path.cwd() / "infra/platform/main.bicep",
                    Path.cwd() / "infra/cloud-zone/main.bicep",
                ):
                    result = subprocess.run(
                        ["bicep", "build", "--stdout", str(template_path)],
                        check=False,
                        capture_output=True,
                        text=True,
                    )
                    if result.returncode:
                        sys.exit(2)
                    template = json.loads(result.stdout)

                    def visit(value):
                        if isinstance(value, dict):
                            resource_type = value.get("type")
                            if (
                                isinstance(resource_type, str)
                                and isinstance(value.get("apiVersion"), str)
                                and "location" in value
                                and resource_type.startswith("Microsoft.")
                            ):
                                namespace, resource_type = resource_type.split("/", 1)
                                type_map.setdefault(namespace, set()).add(resource_type)
                            for child in value.values():
                                visit(child)
                        elif isinstance(value, list):
                            for child in value:
                                visit(child)

                    visit(template)
                type_map = {
                    namespace: sorted(types) for namespace, types in type_map.items()
                }
                state["regional_resource_types"] = type_map
                save()
            types = type_map.get(provider, [])
            if provider == "Microsoft.ApiManagement" and state.get("apim_region_missing"):
                locations = ["westeurope"]
            elif provider == "Microsoft.ContainerRegistry" and state.get("registry_global"):
                locations = []
            else:
                locations = ["swedencentral"]
        registrations = [
            {"resourceType": resource_type, "locations": locations}
            for resource_type in types
        ]
        if provider == "Microsoft.Network":
            for registration in registrations:
                if registration["resourceType"].lower() in (
                    "privatednszones", "privatednszones/virtualnetworklinks"
                ):
                    registration["locations"] = [" Global "]
        if provider == "Microsoft.RecoveryServices":
            registrations = [{"resourceType": "vaults", "locations": ["swedencentral"]}]
        registrations = state.get("provider_registrations", {}).get(provider, registrations)
        if provider in state.get("provider_metadata_fails", []):
            sys.exit(1)
        emit({"resourceTypes": registrations})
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
    group = {"id": rg_id, "location": "swedencentral", "tags": state.get("tags", {})}
    emit(group["id"] if option("--query") == "id" else group)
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
elif args[:2] == ["tag", "update"]:
    tags = state.setdefault("tags", {})
    tag_values = args[args.index("--tags") + 1:] if "--tags" in args else []
    if option("--operation") == "Delete":
        for name in tag_values:
            tags.pop(name, None)
    else:
        for value in tag_values:
            name, separator, tag_value = value.partition("=")
            if separator:
                tags[name] = tag_value
    save()
elif args[:3] == ["ad", "sp", "list"]:
    if state.get("service_principal_not_found"):
        emit("")
        sys.exit(0)
    elif state.get("service_principal_missing"):
        print(
            "ERROR: (Authorization_RequestDenied) Insufficient privileges "
            "to complete the operation. Request ID: a503b.",
            file=sys.stderr,
        )
        sys.exit(1)
    if state.get("service_principal_error"):
        print(state["service_principal_error"], file=sys.stderr)
        sys.exit(1)
    transient_failures = int(state.get("service_principal_transient_failures", 0))
    filter_value = option("--filter")
    with open(log_path, encoding="utf-8") as log:
        logged_calls = log.read().splitlines()
    attempts = sum(
        1 for line in logged_calls
        if (entry := json.loads(line))["command"] == "az"
        and entry["args"][:3] == ["ad", "sp", "list"]
        and filter_value in entry["args"]
    )
    if attempts <= transient_failures:
        print("ERROR: (ServiceUnavailable) temporary Azure service failure.", file=sys.stderr)
        sys.exit(1)
    emit(local_id if "1412d89f" in option("--filter") else runtime_id)
elif args[:2] == ["identity", "show"]:
    if state.get("identity_read_fails"):
        sys.exit(1)
    if not state.get("identity") or option("--name") != state.get(
            "identity_name", "id-critical-path-github"):
        sys.exit(3)
    query = option("--query")
    emit({"clientId": client, "principalId": principal}.get(
        query, {"clientId": client, "principalId": principal, "id": identity_id}))
elif args[:2] == ["identity", "list"]:
    emit([{"id": identity_id, "name": state.get("identity_name", "id-critical-path-github")}]
         if state.get("identity") else [])
elif args[:2] == ["identity", "create"]:
    state["identity"] = True
    state["identity_name"] = option("--name")
    save()
elif args[:3] == ["identity", "federated-credential", "show"]:
    credential = state.get("credentials", {}).get(option("--name"))
    if not credential:
        sys.exit(3)
    emit(credential)
elif args[:3] == ["identity", "federated-credential", "list"]:
    if not state.get("identity") or state.get("credential_list_fails"):
        sys.exit(1)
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
    resources = [{"id": identity_id, "name": state.get("identity_name", "id-critical-path-github"),
                  "type": "Microsoft.ManagedIdentity/userAssignedIdentities"}]
    if state.get("extra_resources"):
        resources.append({"id": rg_id + "/providers/Microsoft.Storage/storageAccounts/other",
                          "name": "other", "type": "Microsoft.Storage/storageAccounts"})
    if state.get("recovery_vault"):
        resources.append({"id": rg_id + "/providers/Microsoft.RecoveryServices/vaults/"
                          + state["recovery_vault"], "name": state["recovery_vault"],
                          "type": "Microsoft.RecoveryServices/vaults"})
    emit(resources)
elif args[:2] == ["keyvault", "list-deleted"] or args[:3] in (
    ["cognitiveservices", "account", "list-deleted"], ["apim", "deletedservice", "list"]
):
    emit(state.get("deleted", {}).get(args[0], []))
elif args[:4] == ["monitor", "log-analytics", "workspace", "list-deleted-workspaces"]:
    emit(state.get("deleted", {}).get("loganalytics", []))
else:
    print("Unexpected az command: " + repr(args), file=sys.stderr)
    sys.exit(2)
"""


def _update_state(env: dict[str, str], **values: object) -> None:
    path = Path(env["FAKE_STATE"])
    state = json.loads(path.read_text(encoding="utf-8"))
    state.update(values)
    path.write_text(json.dumps(state), encoding="utf-8")


def test_no_federation_prepares_resources_without_github(environment: dict[str, str]) -> None:
    result = _run(environment, "--no-federation")
    assert result.returncode == 0, _output(result)
    calls = _calls(environment, "az")
    assert any(call[:2] == ["group", "create"] for call in calls)
    assert any(call[:2] == ["group", "update"] for call in calls)
    assert not any(call[:2] == ["identity", "create"] for call in calls)
    assert not any(call[:3] == ["identity", "federated-credential", "create"] for call in calls)
    assert not any(call[:2] == ["role", "assignment"] and call[2:3] == ["create"] for call in calls)
    assert not _calls(environment, "gh")
    assert not _calls(environment, "curl")


def test_custom_identity_is_tagged_and_reused(environment: dict[str, str]) -> None:
    result = _run(environment, "--identity-name", "custom-pipeline")
    assert result.returncode == 0, _output(result)
    state = json.loads(Path(environment["FAKE_STATE"]).read_text(encoding="utf-8"))
    assert state["tags"]["cpPipelineIdentityName"] == "custom-pipeline"
    assert state["identity_name"] == "custom-pipeline"
    before = len(_calls(environment, "az"))
    result = _run(environment)
    assert result.returncode == 0, _output(result)
    assert not _mutations(_calls(environment, "az")[before:])
    result = _run(environment, "--check")
    assert result.returncode == 0, _output(result)
    result = _run(environment, "--remove")
    assert result.returncode == 0, _output(result)
    assert "custom-pipeline" in result.stdout
    result = _run(environment, "--identity-name", "other-pipeline", "--remove")
    assert result.returncode == 1
    assert "differs from the resource group identity tag" in _output(result)


def test_default_setup_does_not_create_federation(environment: dict[str, str]) -> None:
    result = subprocess.run(
        ["bash", str(SCRIPT), "--subscription", SUBSCRIPTION, "--resource-group", RESOURCE_GROUP],
        capture_output=True,
        check=False,
        text=True,
        env=environment,
        cwd=ROOT,
        timeout=180,
    )
    assert result.returncode == 0, _output(result)
    assert not any(call[:2] == ["identity", "create"] for call in _calls(environment, "az"))
    assert not _calls(environment, "gh")
    assert not _calls(environment, "curl")


@pytest.mark.parametrize(
    ("args", "message"),
    [
        (["--github-federation"], "--repo is required"),
        (["--github-federation", "--repo", REPO], "--confirm-subjects"),
        (["--github-federation", "--repo", REPO, "--no-federation"], "cannot be combined"),
    ],
)
def test_federation_requires_explicit_consent(
    environment: dict[str, str], args: list[str], message: str
) -> None:
    result = subprocess.run(
        ["bash", str(SCRIPT), "--subscription", SUBSCRIPTION, *args],
        capture_output=True,
        check=False,
        text=True,
        env=environment,
        cwd=ROOT,
        timeout=30,
    )
    assert result.returncode != 0
    assert message in _output(result)
    assert not _mutations(_calls(environment, "az"))


@pytest.mark.parametrize("foreign_name", ["other", "github-main"])
def test_foreign_credentials_block_setup_and_check(
    environment: dict[str, str], foreign_name: str
) -> None:
    assert _run(environment).returncode == 0
    path = Path(environment["FAKE_STATE"])
    state = json.loads(path.read_text(encoding="utf-8"))
    state["credentials"][foreign_name] = {
        "issuer": "https://token.actions.githubusercontent.com",
        "subject": "repo:foreign/repository:ref:refs/heads/main",
        "audiences": ["api://AzureADTokenExchange"],
    }
    state["roles"] = []
    path.write_text(json.dumps(state), encoding="utf-8")
    before = len(_calls(environment, "az"))
    setup = _run(environment)
    assert setup.returncode != 0
    assert "Unexpected or incorrect federated credentials" in _output(setup)
    assert not _mutations(_calls(environment, "az")[before:])
    before = len(_calls(environment, "az"))
    check = _run(environment, "--check")
    assert check.returncode == 1
    assert "foreign-or-unavailable" in _output(check)
    assert not _mutations(_calls(environment, "az")[before:])


def test_missing_identity_or_unreadable_credential_inventory_is_a_check_gap(
    environment: dict[str, str],
) -> None:
    missing = _run(environment, "--check")
    assert missing.returncode == 1
    assert "foreign-or-unavailable" in _output(missing)
    assert _run(environment).returncode == 0
    _update_state(environment, credential_list_fails=True)
    check = _run(environment, "--check")
    assert check.returncode == 1
    assert "foreign-or-unavailable" in _output(check)


@pytest.mark.parametrize("yes", [False, True])
def test_deploy_federation_command_checks_explicit_repository(
    environment: dict[str, str], tmp_path: Path, yes: bool
) -> None:
    env = environment | {
        "AZURE_SUBSCRIPTION_ID": SUBSCRIPTION,
        "AZURE_RESOURCE_GROUP": RESOURCE_GROUP,
        "AZURE_LOCATION": "swedencentral",
        "CP_LOG_DIR": str(tmp_path / "logs"),
    }
    result = subprocess.run(
        [
            "bash",
            str(ROOT / "deploy.sh"),
            *(["--yes"] if yes else []),
            "github-federation",
            "--repo",
            REPO,
            "--check",
        ],
        capture_output=True,
        check=False,
        text=True,
        env=env,
        cwd=ROOT,
        timeout=180,
    )
    assert result.returncode == 1, _output(result)
    assert "--confirm-subjects requires setup" not in _output(result)
    assert ["api", f"repos/{REPO}"] in _calls(environment, "gh")
    assert not _mutations(_calls(environment, "az"))


@pytest.mark.parametrize("source", ["environment", "configured"])
def test_federation_check_rejects_mismatched_repository(
    environment: dict[str, str], source: str
) -> None:
    if source == "environment":
        environment["GITHUB_REPOSITORY"] = "foreign/repository"
    else:
        _update_state(environment, configured_repo="foreign/repository")
    result = _run(environment, "--check")
    assert result.returncode == 1
    assert "differs from" in _output(result)
    assert "GitHub repository subjects" in _output(result)
    assert not _mutations(_calls(environment, "az"))


def test_default_check_reports_existing_unverified_trust_without_github(
    environment: dict[str, str],
) -> None:
    assert _run(environment).returncode == 0
    before_gh = len(_calls(environment, "gh"))
    before_curl = len(_calls(environment, "curl"))
    check = _run(environment, "--check", "--no-federation")
    assert check.returncode == 1
    assert "Existing federation trust | present-or-unavailable" in _output(check)
    assert len(_calls(environment, "gh")) == before_gh
    assert len(_calls(environment, "curl")) == before_curl


def test_check_accepts_federation_trust_of_the_signed_in_identity(
    environment: dict[str, str],
) -> None:
    assert _run(environment).returncode == 0
    _update_state(environment, identity_principal="dddddddd-dddd-4ddd-8ddd-dddddddddddd")
    check = _run(environment, "--check", "--no-federation")
    assert check.returncode == 0, _output(check)
    assert "| Existing federation trust | in use by the signed-in identity;" in check.stdout


def test_no_federation_check_does_not_call_github(environment: dict[str, str]) -> None:
    setup = _run(environment, "--no-federation")
    assert setup.returncode == 0, _output(setup)
    result = _run(environment, "--check", "--no-federation")
    assert result.returncode == 0, _output(result)
    assert (
        "| Microsoft.Network/privateDnsZones/virtualNetworkLinks in swedencentral "
        "| offered | global | OK |"
    ) in result.stdout
    assert (
        "| Microsoft.RecoveryServices/vaults/backupFabrics/protectionContainers/protectedItems "
        "in swedencentral (registered as Microsoft.RecoveryServices/vaults) "
        "| offered | offered | OK |"
    ) in result.stdout
    assert not _calls(environment, "gh")
    assert not _calls(environment, "curl")


def test_deploy_check_accepts_global_and_parent_registrations(
    environment: dict[str, str], tmp_path: Path
) -> None:
    assert _run(environment, "--no-federation").returncode == 0
    result = subprocess.run(
        [
            "bash",
            str(ROOT / "deploy.sh"),
            "--subscription",
            SUBSCRIPTION,
            "--resource-group",
            RESOURCE_GROUP,
            "--location",
            "swedencentral",
            "--log-dir",
            str(tmp_path / "logs"),
            "check",
        ],
        capture_output=True,
        check=False,
        text=True,
        env=environment,
        cwd=ROOT,
        timeout=180,
    )
    assert result.returncode == 0, _output(result)
    assert (
        "privateDnsZones/virtualNetworkLinks in swedencentral | offered | global | OK"
        in result.stdout
    )
    assert (
        "registered as Microsoft.RecoveryServices/vaults) | offered | offered | OK" in result.stdout
    )


@pytest.mark.parametrize(
    ("registrations", "matched", "available", "exit_code"),
    [
        (
            [
                {"resourceType": "vaults", "locations": ["swedencentral"]},
                {"resourceType": "vaults/backupFabrics", "locations": ["westeurope"]},
            ],
            " (registered as Microsoft.RecoveryServices/vaults/backupFabrics)",
            "unavailable | unavailable",
            1,
        ),
        ([], "", "unavailable | unavailable", 1),
        (
            [{"resourceType": "vaults"}],
            " (registered as Microsoft.RecoveryServices/vaults)",
            "global | OK",
            0,
        ),
        (
            [{"resourceType": "vaults", "locations": [" GLOBAL ", "global"]}],
            " (registered as Microsoft.RecoveryServices/vaults)",
            "global | OK",
            0,
        ),
        (
            [{"resourceType": "vaults", "locations": ["global", "westeurope"]}],
            " (registered as Microsoft.RecoveryServices/vaults)",
            "unavailable | unavailable",
            1,
        ),
    ],
)
def test_nested_resource_registration(
    environment: dict[str, str],
    registrations: list[dict[str, object]],
    matched: str,
    available: str,
    exit_code: int,
) -> None:
    assert _run(environment, "--no-federation").returncode == 0
    _update_state(environment, provider_registrations={"Microsoft.RecoveryServices": registrations})
    result = _run(environment, "--check", "--no-federation")
    assert result.returncode == exit_code, _output(result)
    assert (
        "| Microsoft.RecoveryServices/vaults/backupFabrics/protectionContainers/protectedItems "
        f"in swedencentral{matched} | offered | {available} |"
    ) in result.stdout


def test_unreadable_provider_metadata_is_a_gap(environment: dict[str, str]) -> None:
    assert _run(environment, "--no-federation").returncode == 0
    _update_state(environment, provider_metadata_fails=["Microsoft.RecoveryServices"])
    result = _run(environment, "--check", "--no-federation")
    assert result.returncode == 1, _output(result)
    assert (
        "| Microsoft.RecoveryServices/vaults/backupFabrics/protectionContainers/protectedItems "
        "in swedencentral | offered | unavailable | unavailable |"
    ) in result.stdout


def test_no_federation_preflight_uses_deployer_override(environment: dict[str, str]) -> None:
    environment["CP_DEPLOYER_OBJECT_ID"] = "dddddddd-dddd-4ddd-8ddd-dddddddddddd"
    _update_state(environment, principal_type="servicePrincipal", principal_read_fails=True)
    result = _run(environment, "--no-federation")
    assert result.returncode == 0, _output(result)
    result = _run(environment, "--check", "--no-federation")
    assert result.returncode == 0, _output(result)
    assert not any(call[:3] == ["ad", "sp", "show"] for call in _calls(environment, "az"))
    assert not _calls(environment, "gh")
    assert not _calls(environment, "curl")


def _run_cli_step(environment: dict[str, str], step: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["/bin/bash", str(ROOT / f"scripts/azure-ops.d/{step}.sh")],
        capture_output=True,
        text=True,
        check=False,
        timeout=180,
        env=environment
        | {
            "AZURE_SUBSCRIPTION_ID": SUBSCRIPTION,
            "AZURE_RESOURCE_GROUP": RESOURCE_GROUP,
            "AZURE_LOCATION": "swedencentral",
        },
        cwd=ROOT,
    )


def test_prepare_and_check_use_no_federation(environment: dict[str, str]) -> None:
    prepare = _run_cli_step(environment, "prepare")
    assert prepare.returncode == 0, _output(prepare)
    before_check = len(_calls(environment, "az"))
    check = _run_cli_step(environment, "check")
    assert check.returncode == 0, _output(check)
    assert not _mutations(_calls(environment, "az")[before_check:])
    assert not _calls(environment, "gh")
    assert not _calls(environment, "curl")
    assert not any(call[:2] == ["identity", "create"] for call in _calls(environment, "az"))


def test_check_refuses_unregistered_provider(environment: dict[str, str]) -> None:
    assert _run_cli_step(environment, "prepare").returncode == 0
    state_path = Path(environment["FAKE_STATE"])
    state = json.loads(state_path.read_text(encoding="utf-8"))
    state["providers"] = []
    state_path.write_text(json.dumps(state), encoding="utf-8")
    result = _run_cli_step(environment, "check")
    assert result.returncode == 3, _output(result)
    assert "NotRegistered" in _output(result)
    assert not _calls(environment, "gh")
    assert not _calls(environment, "curl")


@pytest.mark.parametrize("missing", ["", "Microsoft.KeyVault"])
def test_check_and_platform_provider_preflight_agree(
    environment: dict[str, str], missing: str
) -> None:
    prepare = _run_cli_step(environment, "prepare")
    assert prepare.returncode == 0, _output(prepare)
    state_path = Path(environment["FAKE_STATE"])
    state = json.loads(state_path.read_text(encoding="utf-8"))
    state["providers"] = [provider for provider in state["providers"] if provider != missing]
    state_path.write_text(json.dumps(state), encoding="utf-8")
    check = _run_cli_step(environment, "check")
    preflight = subprocess.run(
        [
            "bash",
            "-c",
            "source scripts/azure-ops.d/lib.sh; cp_deployment_provider_preflight platform",
        ],
        capture_output=True,
        check=False,
        text=True,
        cwd=ROOT,
        env=environment,
    )
    assert (check.returncode == 0) == (preflight.returncode == 0) == (not missing)
    for name in ("Microsoft.Automanage", "Microsoft.DevTestLab", "Microsoft.SecurityInsights"):
        assert f"{name}: not registered, used only by an optional module resource" in _output(check)
        assert f"{name}: not registered, used only by an optional module resource" in _output(
            preflight
        )
        assert name not in state["providers"]


@pytest.mark.parametrize(
    "gap",
    [
        {"owner": False},
        {"quota_gap": True},
        {"restrictions": [{"type": "Location", "reasonCode": "NotAvailableForSubscription"}]},
    ],
)
def test_check_refuses_permission_quota_and_region_gaps(
    environment: dict[str, str], gap: dict[str, object]
) -> None:
    assert _run_cli_step(environment, "prepare").returncode == 0
    _update_state(environment, **gap)
    result = _run_cli_step(environment, "check")
    assert result.returncode == 3, _output(result)
    assert not _calls(environment, "gh")
    assert not _calls(environment, "curl")


def test_check_reports_api_management_region_gap(
    environment: dict[str, str], compiled_templates: dict[str, dict[str, object]]
) -> None:
    def has_global_private_dns_zone(
        template: dict[str, object], parameters: dict[str, object] | None = None
    ) -> bool:
        parameters = parameters or {}
        resources = template.get("resources", [])
        resources = resources.values() if isinstance(resources, dict) else resources
        for resource in resources:
            if not isinstance(resource, dict):
                continue
            properties = resource.get("properties")
            if isinstance(resource.get("type"), str) and (
                resource["type"].lower() == "microsoft.network/privatednszones"
            ):
                location = resource.get("location")
                match = re.fullmatch(r"\[parameters\('([^']+)'\)\]", location or "", re.I)
                if match:
                    location = parameters.get(match.group(1).lower(), location)
                if isinstance(location, str) and location.lower() == "global":
                    return True
            if not isinstance(properties, dict):
                continue
            nested = properties.get("template")
            if not isinstance(nested, dict):
                continue
            defaults = nested.get("parameters", {})
            values = (
                {
                    name.lower(): item.get("defaultValue")
                    for name, item in defaults.items()
                    if isinstance(defaults, dict) and isinstance(item, dict)
                }
                if isinstance(defaults, dict)
                else {}
            )
            passed = properties.get("parameters", {})
            if isinstance(passed, dict):
                for name, item in passed.items():
                    if isinstance(item, dict) and "value" in item:
                        value = item["value"]
                        if isinstance(value, str):
                            match = re.fullmatch(r"\[parameters\('([^']+)'\)\]", value, re.I)
                            if match:
                                value = parameters.get(match.group(1).lower(), value)
                        values[name.lower()] = value
            if has_global_private_dns_zone(nested, values):
                return True
        return False

    assert has_global_private_dns_zone(compiled_templates["platform"])
    assert _run(environment, "--no-federation").returncode == 0
    _update_state(environment, apim_region_missing=True, registry_global=True)
    result = _run(environment, "--check", "--no-federation")
    assert result.returncode == 1, _output(result)
    assert (
        "| Microsoft.ApiManagement/service in swedencentral | offered | unavailable | unavailable |"
    ) in result.stdout
    assert "Microsoft.Network/privateDnsZones in swedencentral" not in _output(result)
    registry = "| Microsoft.ContainerRegistry/registries in swedencentral | offered | global | OK |"
    assert registry in _output(result)


@pytest.mark.parametrize("layer", ["platform", "cloud-zone"])
def test_check_names_template_that_fails_compilation(
    prepared_environment: dict[str, str], layer: str
) -> None:
    prepared_environment["FAKE_FAIL_TEMPLATE"] = f"/{layer}/main.bicep"
    result = _run_cli_step(prepared_environment, "check")
    assert result.returncode == 3, _output(result)
    assert (
        f"| Compiled regional resource types ({ROOT}/infra/{layer}/main.bicep) "
        "| available | unavailable | unavailable |"
    ) in _output(result)


def test_check_refuses_missing_tool(environment: dict[str, str], tmp_path: Path) -> None:
    fake_bin = tmp_path / "limited-bin"
    fake_bin.mkdir()
    for name in (
        "bash",
        "date",
        "dirname",
        "sed",
        "jq",
        "python3",
        "bicep",
        "openssl",
        "timeout",
    ):
        executable = shutil.which(name)
        assert executable
        (fake_bin / name).symlink_to(executable)
    (fake_bin / "az").symlink_to(tmp_path / "az")
    environment["PATH"] = str(fake_bin)
    result = _run_cli_step(environment, "check")
    assert result.returncode == 3, _output(result)
    assert "Tool git: missing" in _output(result)
    assert not _calls(environment, "gh")
    assert not _calls(environment, "curl")


def test_full_setup_and_second_run_are_idempotent(environment: dict[str, str]) -> None:
    result = _run(environment)
    assert result.returncode == 0, _output(result)
    az_calls = _calls(environment, "az")
    registered = [call for call in az_calls if call[:2] == ["provider", "register"]]
    expected = list(provider_names())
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


def test_setup_optionally_grants_narrow_subscription_purge_role(
    environment: dict[str, str],
) -> None:
    result = _run(environment, "--subscription-purge-role")
    assert result.returncode == 0, _output(result)

    calls = _calls(environment, "az")
    definitions = [call for call in calls if call[:3] == ["role", "definition", "create"]]
    assignments = [call for call in calls if call[:3] == ["role", "assignment", "create"]]
    assert len(definitions) == 1
    definition = json.loads(definitions[0][definitions[0].index("--role-definition") + 1])
    assert set(definition["Actions"]) == {
        "Microsoft.KeyVault/locations/deletedVaults/purge/action",
        "Microsoft.CognitiveServices/locations/resourceGroups/deletedAccounts/delete",
        "Microsoft.ApiManagement/locations/deletedservices/delete",
    }
    assert definition["AssignableScopes"] == [f"/subscriptions/{SUBSCRIPTION}"]
    purge_assignment = next(
        call
        for call in assignments
        if call[call.index("--role") + 1] == "Critical Path Soft-Deleted Resource Purger"
    )
    assert purge_assignment[purge_assignment.index("--scope") + 1] == (
        f"/subscriptions/{SUBSCRIPTION}"
    )

    before = len(calls)
    result = _run(environment, "--subscription-purge-role")
    assert result.returncode == 0, _output(result)
    later_calls = _calls(environment, "az")[before:]
    assert not any(call[:3] == ["role", "definition", "create"] for call in later_calls)
    assert not any(
        call[:3] == ["role", "assignment", "create"]
        and call[call.index("--role") + 1] == "Critical Path Soft-Deleted Resource Purger"
        for call in later_calls
    )
    before_check = len(_calls(environment, "az"))
    check = _run(environment, "--check", "--subscription-purge-role")
    assert check.returncode == 0, _output(check)
    assert "| Custom role Critical Path Soft-Deleted Resource Purger | OK |" in _output(check)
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


def _deployment_role_set(environment: dict[str, str]) -> list[dict[str, str]]:
    assert _run(environment).returncode == 0
    state = json.loads(Path(environment["FAKE_STATE"]).read_text(encoding="utf-8"))
    rbac = next(
        role
        for role in state["roles"]
        if role["roleDefinitionName"] == "Role Based Access Control Administrator"
    )
    _update_state(environment, identity=False)
    return [
        {
            "roleDefinitionName": "Contributor",
            "scope": f"/subscriptions/{SUBSCRIPTION}/resourceGroups/{RESOURCE_GROUP}",
            "condition": "",
        },
        {
            "roleDefinitionName": "Role Based Access Control Administrator",
            "scope": f"/subscriptions/{SUBSCRIPTION}/resourceGroups/{RESOURCE_GROUP}",
            "condition": rbac["condition"],
            "conditionVersion": "2.0",
        },
        {
            "roleDefinitionName": "Reader",
            "scope": f"/subscriptions/{SUBSCRIPTION}",
            "condition": "",
        },
    ]


def test_deployment_check_accepts_setup_role_set_and_reports_optional_purge_role(
    environment: dict[str, str],
) -> None:
    effective_roles = _deployment_role_set(environment)
    _update_state(environment, effective_roles=effective_roles)
    result = _run(environment, "--check", "--no-federation")
    assert result.returncode == 0, _output(result)
    assert "Deployment role Contributor at rg-test or inherited | OK" in result.stdout
    assert (
        "Role Based Access Control Administrator (unconditioned or with setup condition)"
        in result.stdout
    )
    assert (
        "Optional subscription purge role | not assigned (only required for purge)" in result.stdout
    )
    assert "Subscription read access (Reader or broader)" in result.stdout
    assignments = [
        call for call in _calls(environment, "az") if call[:3] == ["role", "assignment", "list"]
    ]
    assert any(
        "--scope" in call
        and call[call.index("--scope") + 1]
        == f"/subscriptions/{SUBSCRIPTION}/resourceGroups/{RESOURCE_GROUP}"
        and "--include-inherited" in call
        and "--assignee-object-id" in call
        and call[call.index("--assignee-object-id") + 1] == "dddddddd-dddd-4ddd-8ddd-dddddddddddd"
        and call[call.index("--fill-principal-name") + 1] == "false"
        and "--include-groups" in call
        for call in assignments
    )


def test_deployment_check_requires_exact_rbac_condition(environment: dict[str, str]) -> None:
    roles = _deployment_role_set(environment)
    next(
        role
        for role in roles
        if role["roleDefinitionName"] == "Role Based Access Control Administrator"
    )["condition"] = "different-condition"
    _update_state(environment, effective_roles=roles)
    result = _run(environment, "--check", "--no-federation")
    assert result.returncode == 1, _output(result)
    assert (
        "Role Based Access Control Administrator (unconditioned or with setup condition)"
        in result.stdout
    )
    assert "| missing |" in result.stdout
    assert "Subscription preflight could not complete" not in _output(result)


@pytest.mark.parametrize(
    "scope",
    [
        "/",
        "/providers/Microsoft.Management/managementGroups/root",
        f"/subscriptions/{SUBSCRIPTION}",
    ],
)
def test_deployment_check_accepts_inherited_owner(environment: dict[str, str], scope: str) -> None:
    _deployment_role_set(environment)
    _update_state(
        environment,
        effective_roles=[
            {"roleDefinitionName": "Owner", "scope": scope},
        ],
    )
    result = _run(environment, "--check", "--no-federation")
    assert result.returncode == 0, _output(result)
    assert "Deployment role Owner at rg-test or inherited | OK" in result.stdout
    assert "Subscription read access (Reader or broader)" in result.stdout


def test_deployment_check_reports_missing_admin_role_as_gap(environment: dict[str, str]) -> None:
    _deployment_role_set(environment)
    _update_state(
        environment,
        effective_roles=[
            {
                "roleDefinitionName": "Contributor",
                "scope": f"/subscriptions/{SUBSCRIPTION}/resourceGroups/{RESOURCE_GROUP}",
                "condition": "",
            },
            {
                "roleDefinitionName": "Reader",
                "scope": f"/subscriptions/{SUBSCRIPTION}",
                "condition": "",
            },
        ],
    )
    result = _run(environment, "--check", "--no-federation")
    assert result.returncode == 1, _output(result)
    assert "Contributor at rg-test or inherited | OK" in result.stdout
    assert "User Access Administrator or Role Based Access Control Administrator" in result.stdout
    assert " | missing" in result.stdout


def test_deployment_check_accepts_unconditioned_rbac_administrator(
    environment: dict[str, str],
) -> None:
    _deployment_role_set(environment)
    _update_state(
        environment,
        effective_roles=[
            {
                "roleDefinitionName": "Contributor",
                "scope": f"/subscriptions/{SUBSCRIPTION}/resourceGroups/{RESOURCE_GROUP}",
                "condition": "",
            },
            {
                "roleDefinitionName": "Role Based Access Control Administrator",
                "scope": f"/subscriptions/{SUBSCRIPTION}/resourceGroups/{RESOURCE_GROUP}",
                "condition": "",
            },
            {
                "roleDefinitionName": "Role Based Access Control Administrator",
                "scope": f"/subscriptions/{SUBSCRIPTION}",
                "condition": "",
            },
        ],
    )
    result = _run(environment, "--check", "--no-federation")
    assert result.returncode == 0, _output(result)
    assert (
        "Deployment role Role Based Access Control Administrator "
        "(unconditioned or with setup condition)"
    ) in result.stdout
    assert "Subscription read access (Reader or broader)" in result.stdout


def test_deployment_check_accepts_custom_unconditioned_subscription_read_role(
    environment: dict[str, str],
) -> None:
    _deployment_role_set(environment)
    _update_state(
        environment,
        effective_roles=[
            {
                "roleDefinitionName": "Contributor",
                "scope": f"/subscriptions/{SUBSCRIPTION}/resourceGroups/{RESOURCE_GROUP}",
                "condition": "",
            },
            {
                "roleDefinitionName": "User Access Administrator",
                "scope": f"/subscriptions/{SUBSCRIPTION}/resourceGroups/{RESOURCE_GROUP}",
                "condition": "",
            },
            {
                "roleDefinitionName": "Custom Read Role",
                "scope": f"/subscriptions/{SUBSCRIPTION}",
                "condition": "",
            },
        ],
        role_definitions=[
            {
                "roleName": "Custom Read Role",
                "isCustom": True,
                "permissions": [{"actions": ["*/read"], "notActions": []}],
            }
        ],
    )
    result = _run(environment, "--check", "--no-federation")
    assert result.returncode == 0, _output(result)
    assert "Subscription read access (Reader or broader)" in result.stdout
    assert any(
        call[:3] == ["role", "definition", "list"] and "Custom Read Role" in call
        for call in _calls(environment, "az")
    )


def test_deployment_check_fails_closed_on_malformed_role_assignment(
    environment: dict[str, str],
) -> None:
    _deployment_role_set(environment)
    _update_state(environment, malformed_effective_roles=True)
    result = _run(environment, "--check", "--no-federation")
    assert result.returncode == 2, _output(result)
    assert "Could not read role assignments for the signed-in deployment principal" in _output(
        result
    )


def test_deployment_check_reports_unreadable_roles_as_exit_two(environment: dict[str, str]) -> None:
    _update_state(environment, assignment_read_fails=True)
    result = _run(environment, "--check", "--no-federation")
    assert result.returncode == 2, _output(result)
    assert "Could not read role assignments for the signed-in deployment principal" in _output(
        result
    )


def test_setup_still_requires_preparation_roles(environment: dict[str, str]) -> None:
    effective_roles = _deployment_role_set(environment)
    _update_state(environment, effective_roles=effective_roles)
    before = len(_calls(environment, "az"))
    result = _run(environment)
    assert result.returncode != 0
    assert (
        "Subscription Owner, or Contributor and User Access Administrator or "
        "Role Based Access Control Administrator"
    ) in _output(result)
    assert not _mutations(_calls(environment, "az")[before:])


@pytest.mark.parametrize("role_gap", [False, True])
def test_up_runs_real_bootstrap_check_before_platform_step(
    environment: dict[str, str], tmp_path: Path, role_gap: bool
) -> None:
    effective_roles = _deployment_role_set(environment)
    if role_gap:
        effective_roles = [
            role
            for role in effective_roles
            if role["roleDefinitionName"] != "Role Based Access Control Administrator"
        ]
    _update_state(environment, effective_roles=effective_roles)
    step_calls = tmp_path / "steps.txt"
    bash = tmp_path / "bash"
    bash.write_text(
        "#!/bin/bash\n"
        'case "$1" in\n'
        '  */platform-up.sh) printf "platform-up\\n" >>"$CP_STEP_CALLS"; exit 73 ;;\n'
        '  *) exec /bin/bash "$@" ;;\n'
        "esac\n",
        encoding="utf-8",
    )
    bash.chmod(0o755)
    git = tmp_path / "git"
    real_git = shutil.which("git")
    assert real_git is not None
    git.write_text(
        "#!/usr/bin/env bash\n"
        'if [[ "$1" == "-C" && "$3" == "status" ]]; then exit 0; fi\n'
        'if [[ "$1" == "ls-remote" ]]; then '
        'printf "%s refs/heads/main\\n" "$CP_SOURCE_COMMIT"; exit 0; fi\n'
        f'exec "{real_git}" "$@"\n',
        encoding="utf-8",
    )
    git.chmod(0o755)
    environment.update(
        {
            "PATH": f"{tmp_path}:{environment['PATH']}",
            "CP_STEP_CALLS": str(step_calls),
            "CP_SOURCE_COMMIT": "a" * 40,
            "CP_SOURCE_REPOSITORY": "https://example.test/owner/repository",
            "CP_RELEASE_NUMBER": "2026.1",
            "CP_RUN_ID": "r123abc",
        }
    )
    result = subprocess.run(
        [
            "bash",
            str(ROOT / "deploy.sh"),
            "--subscription",
            SUBSCRIPTION,
            "--resource-group",
            RESOURCE_GROUP,
            "--location",
            "swedencentral",
            "--log-dir",
            str(tmp_path / "logs"),
            "up",
        ],
        capture_output=True,
        check=False,
        text=True,
        env=environment,
        cwd=ROOT,
        timeout=180,
    )
    if role_gap:
        assert result.returncode == 3, _output(result)
        assert "Step: check" in _output(result)
        assert "Subscription preflight could not complete" not in _output(result)
        assert "RESULT command=up status=preflight exit=3" in _output(result)
        assert not step_calls.exists()
    else:
        assert result.returncode != 0, _output(result)
        assert "Step: platform-up" in _output(result)
        assert step_calls.read_text(encoding="utf-8") == "platform-up\n"


def test_check_mode_detects_wrong_github_variable(prepared_environment: dict[str, str]) -> None:
    environment = prepared_environment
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


@pytest.mark.parametrize(
    ("tags", "expected_status", "expected_text"),
    [
        (
            {
                "cpAzureLocalProviderObjectId": "11111111-2222-4333-8444-555555555555",
                "cpKubernetesRuntimeObjectId": "66666666-7777-4888-9999-aaaaaaaaaaaa",
            },
            0,
            "present, not verified",
        ),
        (
            {
                "cpAzureLocalProviderObjectId": "malformed",
                "cpKubernetesRuntimeObjectId": "66666666-7777-4888-9999-aaaaaaaaaaaa",
            },
            1,
            "missing-or-incorrect",
        ),
        ({}, 0, "missing (Tier B unavailable)"),
    ],
)
def test_check_tags_when_directory_cannot_be_read(
    prepared_environment: dict[str, str],
    tags: dict[str, str],
    expected_status: int,
    expected_text: str,
) -> None:
    environment = prepared_environment
    _update_state(environment, service_principal_missing=True, tags=tags)
    before = len(_calls(environment, "az"))
    result = _run(environment, "--check", "--skip-github")
    assert result.returncode == expected_status, _output(result)
    row = next(line for line in result.stdout.splitlines() if "Tag cpAzureLocal" in line)
    assert expected_text in row
    assert not _mutations(_calls(environment, "az")[before:])


def test_check_after_tier_a_setup_without_directory_access(environment: dict[str, str]) -> None:
    _update_state(environment, service_principal_missing=True)
    setup = _run(environment, "--no-federation")
    assert setup.returncode == 0, _output(setup)
    before = len(_calls(environment, "az"))
    result = _run(environment, "--check", "--no-federation")
    assert result.returncode == 0, _output(result)
    assert "directory read access to the Azure Local service principal was denied" in result.stdout
    assert (
        "directory read access to the Kubernetes Runtime service principal was denied"
        in result.stdout
    )
    assert "./deploy.sh prepare again" in result.stdout
    lookups = [
        call for call in _calls(environment, "az")[before:] if call[:3] == ["ad", "sp", "list"]
    ]
    assert len(lookups) == 2
    assert not _mutations(_calls(environment, "az")[before:])


@pytest.mark.parametrize(
    ("error", "retries"),
    [
        ("ERROR: (Authorization_RequestDenied) request ID a503b", False),
        ("ERROR: (ResourceNotFound) HTTP 503", False),
        ("ERROR: request ID a503b", False),
        ("ERROR: HTTP 503", True),
        ("ERROR: status 503", True),
        ("ERROR: (503)", True),
    ],
)
def test_principal_error_classification(
    environment: dict[str, str], error: str, retries: bool
) -> None:
    _update_state(environment, service_principal_error=error)
    result = _run(environment, "--no-federation")
    assert result.returncode == 0, _output(result)
    lookups = [call for call in _calls(environment, "az") if call[:3] == ["ad", "sp", "list"]]
    assert len(lookups) == (6 if retries else 2)
    assert ("Retrying service principal lookup" in result.stderr) is retries
    if "Authorization_RequestDenied" in error:
        assert (
            "directory read access to the Azure Local service principal was denied" in result.stdout
        )


def test_setup_retries_transient_service_principal_reads(
    environment: dict[str, str],
) -> None:
    _update_state(environment, service_principal_transient_failures=1)
    result = _run(environment)
    assert result.returncode == 0, _output(result)
    assert "Retrying service principal lookup after transient Azure error" in result.stderr
    lookups = [call for call in _calls(environment, "az") if call[:3] == ["ad", "sp", "list"]]
    assert len(lookups) == 4
    assert "Tier B tag cpAzureLocalProviderObjectId | present" in result.stdout
    assert "Tier B tag cpKubernetesRuntimeObjectId | present" in result.stdout


def test_setup_reports_missing_service_principals_without_retrying(
    environment: dict[str, str],
) -> None:
    _update_state(environment, service_principal_not_found=True)
    result = _run(environment)
    assert result.returncode == 0, _output(result)
    assert "service principal was not found" in result.stdout
    assert "provider registration may still be in progress" in result.stdout
    assert "./deploy.sh prepare again" in result.stdout
    assert (
        len([call for call in _calls(environment, "az") if call[:3] == ["ad", "sp", "list"]]) == 2
    )


def test_check_rejects_an_incorrect_readable_tag(prepared_environment: dict[str, str]) -> None:
    environment = prepared_environment
    state = json.loads(Path(environment["FAKE_STATE"]).read_text(encoding="utf-8"))
    state["tags"]["cpAzureLocalProviderObjectId"] = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"
    _update_state(environment, tags=state["tags"])
    result = _run(environment, "--check", "--skip-github")
    assert result.returncode == 1
    assert "missing-or-incorrect" in next(
        line for line in result.stdout.splitlines() if "Tag cpAzureLocal" in line
    )


def test_check_startup_failure_is_not_a_gap(environment: dict[str, str]) -> None:
    _update_state(environment, account_read_fails=True)
    result = _run(environment, "--check", "--skip-github")
    assert result.returncode == 2, _output(result)
    assert not _mutations(_calls(environment, "az"))


def test_pipeline_setup_check_runs_real_inspection_without_github(
    environment: dict[str, str],
) -> None:
    env = environment | {
        "AZURE_SUBSCRIPTION_ID": SUBSCRIPTION,
        "AZURE_RESOURCE_GROUP": RESOURCE_GROUP,
        "AZURE_LOCATION": "swedencentral",
    }
    result = subprocess.run(
        ["bash", str(ROOT / "scripts/azure-ops.d/setup-check.sh")],
        capture_output=True,
        check=False,
        text=True,
        env=env,
        cwd=ROOT,
        timeout=30,
    )
    assert result.returncode == 0, _output(result)
    assert result.stdout.splitlines()[-1] == "Result: gaps"
    assert "| Provisioned item | Status |" in result.stdout
    assert "| Capability | Needed | Available | Result |" in result.stdout
    assert not _mutations(_calls(env, "az"))
    assert not _calls(env, "gh")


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
    assert _calls(environment, "curl")


@pytest.mark.parametrize("principal_type", ["user", "servicePrincipal"])
def test_preflight_resolves_principal_object_id(
    environment: dict[str, str], principal_type: str
) -> None:
    _update_state(environment, principal_type=principal_type, sign_in_name="external@example.test")
    result = _run(environment)
    assert result.returncode == 0, _output(result)
    calls = _calls(environment, "az")
    if principal_type == "user":
        assert any(call[:3] == ["ad", "signed-in-user", "show"] for call in calls)
    else:
        assert any(
            call[:3] == ["ad", "sp", "show"]
            and call[call.index("--id") + 1] == "external@example.test"
            for call in calls
        )
    assignment = next(call for call in calls if "--assignee" in call)
    assert assignment[assignment.index("--assignee") + 1] == "dddddddd-dddd-4ddd-8ddd-dddddddddddd"
    assert "--include-groups" in assignment


@pytest.mark.parametrize(
    ("failure", "message"),
    [
        ("principal_read_fails", "principal object ID"),
        ("assignment_read_fails", "role assignments"),
    ],
)
def test_preflight_read_failure_stops_before_changes(
    environment: dict[str, str], failure: str, message: str
) -> None:
    _update_state(environment, **{failure: True})
    result = _run(environment)
    assert result.returncode != 0
    assert message in _output(result)
    assert not _mutations(_calls(environment, "az"))
    assert not _calls(environment, "gh")


def test_repository_ids_use_authenticated_github(environment: dict[str, str]) -> None:
    result = _run(environment)
    assert result.returncode == 0, _output(result)
    assert ["api", f"repos/{REPO}"] in _calls(environment, "gh")
    assert not _calls(environment, "curl")


def test_repository_ids_use_curl_when_signed_out(environment: dict[str, str]) -> None:
    _update_state(environment, gh_signed_out=True)
    result = _run(environment, "--check")
    assert result.returncode == 1
    assert _calls(environment, "curl")
    assert not any(call[:1] == ["api"] for call in _calls(environment, "gh"))


@pytest.mark.parametrize("skip", [False, True])
def test_repository_read_failure_explains_how_to_retry(
    environment: dict[str, str], skip: bool
) -> None:
    _update_state(environment, repo_read_fails=True)
    result = _run(environment, *(["--skip-github"] if skip else []))
    assert result.returncode != 0
    assert REPO in _output(result)
    assert "Sign in to the GitHub CLI" in _output(result)
    assert not _mutations(_calls(environment, "az"))
    if skip:
        assert not _calls(environment, "gh")


def test_setup_succeeds_when_tier_b_service_principals_cannot_be_read(
    environment: dict[str, str],
) -> None:
    _update_state(environment, service_principal_missing=True)
    result = _run(environment)
    assert result.returncode == 0, _output(result)
    assert "Tier B tag cpAzureLocalProviderObjectId | missing" in result.stdout
    assert "Tier B tag cpKubernetesRuntimeObjectId | missing" in result.stdout
    assert "directory read access to the Azure Local service principal was denied" in result.stdout
    assert (
        "directory read access to the Kubernetes Runtime service principal was denied"
        in result.stdout
    )
    assert "./deploy.sh prepare again" in result.stdout
    lookups = [call for call in _calls(environment, "az") if call[:3] == ["ad", "sp", "list"]]
    assert len(lookups) == 2
    updates = [call for call in _calls(environment, "az") if call[:2] == ["group", "update"]]
    assert len(updates) == 1
    assert not any("cpAzureLocalProviderObjectId=" in arg for arg in updates[0])
    assert not any("cpKubernetesRuntimeObjectId=" in arg for arg in updates[0])


@pytest.mark.parametrize(
    ("restriction", "expected", "status"),
    [
        (
            {"type": "Location", "reasonCode": "NotAvailableForSubscription"},
            "NotAvailableForSubscription",
            1,
        ),
        ({"type": "Zone", "restrictionInfo": {"zones": ["1", "3"]}}, "excluded zones: 1, 3", 0),
    ],
)
def test_vm_restrictions(
    environment: dict[str, str], restriction: dict[str, object], expected: str, status: int
) -> None:
    result = _run(environment)
    assert result.returncode == 0, _output(result)
    _update_state(environment, restrictions=[restriction])
    result = _run(environment, "--check")
    assert result.returncode == status, _output(result)
    rows = [line for line in result.stdout.splitlines() if line.startswith("| VM ")]
    assert len(rows) == 3
    assert all(expected in row for row in rows)
    assert all(("| OK |" in row) == (status == 0) for row in rows)


def test_vm_family_quota_gap_reports_needed_and_available(environment: dict[str, str]) -> None:
    _update_state(environment, quota_gap=True)
    result = _run(environment, "--check")
    output = _output(result)
    assert result.returncode == 1
    row = next(line for line in output.splitlines() if "| quota standarddsv6family" in line.lower())
    assert "20" in row
    assert "12" in row


def test_decimal_model_usage_is_compared_as_whole_numbers(environment: dict[str, str]) -> None:
    _update_state(environment, ai_used=170, ai_limit=1000)
    result = _run(environment, "--check")
    row = next(
        line
        for line in result.stdout.splitlines()
        if "OpenAI.DataZoneStandard.gpt-5.4-mini quota" in line
    )
    assert row.replace(" ", "") == "|OpenAI.DataZoneStandard.gpt-5.4-miniquota|10|830|OK|", row
    _update_state(environment, ai_used=995.0, ai_limit=1000.0)
    result = _run(environment, "--check")
    output = _output(result)
    assert result.returncode == 1
    assert "Request at least 5 additional OpenAI.DataZoneStandard.gpt-5.4-mini quota" in output


@pytest.mark.parametrize("gap", ["model_missing", "ai_quota_missing"])
def test_missing_model_or_ai_quota_is_reported(environment: dict[str, str], gap: str) -> None:
    _update_state(environment, **{gap: True})
    result = _run(environment, "--check")
    output = _output(result).lower()
    assert result.returncode == 1
    rows = [line for line in output.splitlines() if "gpt-5.4-mini" in line]
    target = next(line for line in rows if ("quota" in line) == (gap == "ai_quota_missing"))
    assert "missing" in target or "unavailable" in target or "not available" in target


def test_remove_refuses_nonempty_group_without_calling_github(
    prepared_environment: dict[str, str],
) -> None:
    environment = prepared_environment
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
def test_remove_fails_closed_on_read_error(
    prepared_environment: dict[str, str], failure: str
) -> None:
    environment = prepared_environment
    _update_state(environment, **{failure: True})
    az_before = len(_calls(environment, "az"))
    gh_before = len(_calls(environment, "gh"))
    result = _run(environment, "--remove", "--yes")
    assert result.returncode != 0
    assert not _mutations(_calls(environment, "az")[az_before:])
    assert not _calls(environment, "gh")[gh_before:]


def test_remove_dry_run_changes_nothing_and_does_not_call_github(
    prepared_environment: dict[str, str],
) -> None:
    environment = prepared_environment
    az_before = len(_calls(environment, "az"))
    gh_before = len(_calls(environment, "gh"))
    _run(environment, "--remove")
    assert not _mutations(_calls(environment, "az")[az_before:])
    assert not _calls(environment, "gh")[gh_before:]


def test_remove_empty_group_deletes_assignments_and_group_without_github(
    prepared_environment: dict[str, str],
) -> None:
    environment = prepared_environment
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


def test_retire_previews_then_removes_identity_and_assignments(
    prepared_environment: dict[str, str], tmp_path: Path
) -> None:
    environment = prepared_environment
    env = environment | {
        "AZURE_SUBSCRIPTION_ID": SUBSCRIPTION,
        "AZURE_RESOURCE_GROUP": RESOURCE_GROUP,
        "AZURE_LOCATION": "swedencentral",
        "CP_LOG_DIR": str(tmp_path / "logs"),
    }

    def run(*options: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            ["bash", str(ROOT / "deploy.sh"), *options, "retire"],
            capture_output=True,
            check=False,
            text=True,
            env=env,
            cwd=ROOT,
        )

    before = len(_calls(environment, "az"))
    preview = run()
    assert preview.returncode == 0, _output(preview)
    assert not _mutations(_calls(environment, "az")[before:])
    before = len(_calls(environment, "az"))
    result = run("--yes")
    assert result.returncode == 0, _output(result)
    calls = _calls(environment, "az")[before:]
    assert any(call[:3] == ["role", "assignment", "delete"] for call in calls)
    assert any(call[:2] == ["group", "delete"] for call in calls)


def test_retire_refuses_existing_stacks(environment: dict[str, str]) -> None:
    _update_state(environment, group=True, stacks=[{"name": "cp-platform"}])
    env = environment | {
        "AZURE_SUBSCRIPTION_ID": SUBSCRIPTION,
        "AZURE_RESOURCE_GROUP": RESOURCE_GROUP,
        "AZURE_LOCATION": "swedencentral",
        "CP_ASSUME_YES": "true",
    }
    before = len(_calls(env, "az"))
    result = subprocess.run(
        ["bash", str(ROOT / "scripts/azure-ops.d/retire.sh")],
        capture_output=True,
        check=False,
        text=True,
        env=env,
        cwd=ROOT,
    )
    assert result.returncode == 1
    assert "cp-platform" in _output(result)
    assert not _mutations(_calls(env, "az")[before:])


def test_force_removes_nonempty_group_without_purging_or_calling_github(
    prepared_environment: dict[str, str],
) -> None:
    environment = prepared_environment
    _update_state(environment, extra_resources=True)
    az_before = len(_calls(environment, "az"))
    gh_before = len(_calls(environment, "gh"))
    result = _run(environment, "--remove", "--yes", "--force")
    assert result.returncode == 0, _output(result)
    calls = _calls(environment, "az")[az_before:]
    assert any(call[:2] == ["group", "delete"] for call in calls)
    assert not any("purge" in call for call in calls)
    assert not _calls(environment, "gh")[gh_before:]


def test_remove_with_force_refuses_deployment_stacks_before_any_delete(
    prepared_environment: dict[str, str],
) -> None:
    environment = prepared_environment
    _update_state(environment, stacks=[{"name": "cp-platform"}])
    az_before = len(_calls(environment, "az"))
    result = _run(environment, "--remove", "--yes", "--force")
    calls = _calls(environment, "az")[az_before:]
    assert result.returncode == 1
    assert "cp-platform" in _output(result)
    assert "./deploy.sh down --all" in _output(result)
    assert any(call[:3] == ["stack", "group", "list"] for call in calls)
    assert not _mutations(calls)


def test_remove_checks_each_recovery_backup_management_type(
    prepared_environment: dict[str, str],
) -> None:
    environment = prepared_environment
    _update_state(environment, recovery_vault="recovery-vault")
    az_before = len(_calls(environment, "az"))
    result = _run(environment, "--remove", "--yes", "--force")
    assert result.returncode == 0, _output(result)
    backup_calls = [
        call
        for call in _calls(environment, "az")[az_before:]
        if call[:3] == ["backup", "item", "list"]
    ]
    assert [call[call.index("--backup-management-type") + 1] for call in backup_calls] == [
        "AzureIaasVM",
        "MAB",
        "AzureStorage",
        "AzureWorkload",
    ]


def test_remove_refuses_recovery_vault_with_protected_backup_items(
    prepared_environment: dict[str, str],
) -> None:
    environment = prepared_environment
    _update_state(
        environment,
        recovery_vault="recovery-vault",
        backup_items=[
            {
                "name": "soft-deleted-item",
                "properties": {
                    "resourceState": "SoftDeleted",
                    "isScheduledForDeferredDelete": True,
                },
            }
        ],
    )
    az_before = len(_calls(environment, "az"))
    result = _run(environment, "--remove", "--yes", "--force")
    calls = _calls(environment, "az")[az_before:]
    assert result.returncode == 1
    assert "recovery-vault" in _output(result)
    assert "1 AzureIaasVM backup item(s), including soft-deleted items" in _output(result)
    assert "Stop protection with delete backup data" in _output(result)
    assert any(call[:3] == ["backup", "item", "list"] for call in calls)
    assert "--backup-management-type" in calls[-1]
    assert not _mutations(calls)


def test_remove_lists_soft_deleted_resources_without_purging(
    prepared_environment: dict[str, str],
) -> None:
    environment = prepared_environment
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
            "loganalytics": [
                {"name": "old-workspace", "location": "swedencentral"},
            ],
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
        "old-workspace",
        "Workspace recovery or purge is not available",
    ):
        assert expected in result.stdout
    assert "other-region-vault" not in result.stdout
    assert not any("purge" in call for call in _calls(environment, "az")[az_before:])
    assert not _calls(environment, "gh")[gh_before:]
