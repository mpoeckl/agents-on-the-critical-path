"""Tests for the Azure Local site lifecycle commands."""

# ruff: noqa: S603, S607

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
RUN = "r1a2b3c"


def _environment(tmp_path: Path, az_script: str) -> dict[str, str]:
    fakebin = tmp_path / "bin"
    fakebin.mkdir()
    az = fakebin / "az"
    az.write_text(az_script, encoding="utf-8")
    az.chmod(0o755)
    return os.environ | {
        "PATH": f"{fakebin}:{os.environ['PATH']}",
        "AZ_LOG": str(tmp_path / "az.jsonl"),
        "AZURE_RESOURCE_GROUP": "rg-test",
        "AZURE_LOCATION": "westeurope",
    }


def _site_down_environment(tmp_path: Path, resources: list[dict[str, object]]) -> dict[str, str]:
    fakebin = tmp_path / "bin"
    fakebin.mkdir()
    az = fakebin / "az"
    az.write_text(
        """#!/usr/bin/env python3
import json, sys
args = sys.argv[1:]
if args[:3] == ["stack", "group", "show"]:
    name = args[args.index("--name") + 1]
    query = args[args.index("--query") + 1]
    if name == "cp-platform":
        if query == "provisioningState":
            print("Succeeded")
        else:
            output = query.removeprefix("outputs.").removesuffix(".value")
            values = {
                "platformVnetId": "/subscriptions/sub/virtualNetworks/platform",
                "resolverInboundIp": "10.40.0.4",
                "keyVaultId": "/subscriptions/sub/vaults/platform",
                "logAnalyticsWorkspaceId": "/subscriptions/sub/workspaces/logs",
                "registryLoginServer": "registry.azurecr.io",
            }
            print(json.dumps(values[output]))
    else:
        print("ERROR: (DeploymentStackNotFound) not found", file=sys.stderr)
        raise SystemExit(3)
elif args[:2] == ["resource", "list"]:
    print(json.dumps(json.loads(__import__("os").environ["SITE_RESOURCES"])))
elif args[:2] == ["disk", "show"]:
    raise SystemExit(3)
elif args[:2] == ["aksarc", "show"] or args[:2] == ["acr", "token"]:
    raise SystemExit(3)
elif args[0] == "rest":
    print("ERROR: (ResourceNotFound) 404", file=sys.stderr)
    raise SystemExit(1)
else:
    raise SystemExit(90)
""",
        encoding="utf-8",
    )
    az.chmod(0o755)
    return os.environ | {
        "PATH": f"{fakebin}:{os.environ['PATH']}",
        "AZURE_RESOURCE_GROUP": "rg-test",
        "AZURE_LOCATION": "westeurope",
        "SITE_RESOURCES": json.dumps(resources),
    }


def test_tier_b_site_up_requires_a_succeeded_host_stack(tmp_path: Path) -> None:
    temp = tmp_path / "temp"
    temp.mkdir()
    env = _environment(
        tmp_path,
        """#!/usr/bin/env python3
import sys
args = sys.argv[1:]
if args[:3] == ["stack", "group", "show"]:
    print("ERROR: (DeploymentStackNotFound) not found", file=sys.stderr)
    raise SystemExit(3)
raise SystemExit(90)
""",
    ) | {"TMPDIR": str(temp)}
    result = subprocess.run(
        ["bash", str(ROOT / "scripts/azure-ops.d/tier-b-site-up.sh"), RUN, "abcdef0-1"],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode != 0
    assert "The Tier B run must report deployed" in result.stdout
    assert not Path(env["AZ_LOG"]).exists()
    assert not list(temp.iterdir())


def test_tier_b_site_stack_name_gets_the_site_layer_tag(tmp_path: Path) -> None:
    env = _environment(
        tmp_path,
        """#!/usr/bin/env python3
import json, os, sys
args = sys.argv[1:]
with open(os.environ["AZ_LOG"], "a") as log:
    log.write(json.dumps(args) + "\\n")
if args[:3] == ["stack", "group", "show"]:
    print("None")
""",
    )
    parameters = tmp_path / "parameters.json"
    parameters.write_text("{}", encoding="utf-8")
    command = (
        "source scripts/azure-ops.d/lib.sh; "
        f"CP_RUN_ID={RUN}; export CP_RUN_ID; "
        "CP_NEW_GENERATION=abcdef; export CP_NEW_GENERATION; "
        "cp_stack_up cp-tierb-site-r1a2b3c rg-test template.bicep "
        f"{parameters} none"
    )
    result = subprocess.run(
        ["bash", "-c", command],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    calls = [json.loads(line) for line in Path(env["AZ_LOG"]).read_text().splitlines()]
    create = next(call for call in calls if call[:3] == ["stack", "group", "create"])
    assert create[create.index("--name") + 1] == "cp-tierb-site-r1a2b3c"
    tags = create[create.index("--tags") + 1 : create.index("--yes")]
    assert "layer=tier-b-site" in tags
    assert f"run={RUN}" in tags


def test_tier_b_site_versions_are_read_from_the_bom(tmp_path: Path) -> None:
    command = (
        "source scripts/azure-ops.d/_tier_b_site.sh; "
        "tier_b_site_bom_version 'AKS on Azure Local Kubernetes'; "
        "tier_b_site_bom_version 'Azure Arc networking extension'; "
        "tier_b_site_bom_version 'WindowsAgent.SqlServer extension'"
    )
    result = subprocess.run(
        ["bash", "-c", command],
        cwd=ROOT,
        env=os.environ,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines() == ["1.33.5", "1.0.0", "1.1.3518.465"]


def test_pinned_extension_versions_use_documented_cli_commands(tmp_path: Path) -> None:
    env = _environment(
        tmp_path,
        """#!/usr/bin/env python3
import json, os, sys
args = sys.argv[1:]
with open(os.environ["AZ_LOG"], "a") as log:
    log.write(json.dumps(args) + "\\n")
if args[:2] == ["aksarc", "get-versions"]:
    print('[{"kubernetesVersion":"1.33.5"}]')
elif args[:4] == ["k8s-extension", "extension-types", "list-versions-by-location", "--location"]:
    print('[{"version":"1.0.0"}]')
elif args[:4] == ["connectedmachine", "extension", "image", "list"]:
    print('[{"version":"1.1.3518.465"}]')
else:
    raise SystemExit(90)
""",
    )
    command = (
        "source scripts/azure-ops.d/_tier_b_site.sh; "
        "RG_SITE=rg-test; "
        "tier_b_site_check_versions westeurope "
        "/subscriptions/sub/customLocations/jumpstart"
    )
    result = subprocess.run(
        ["bash", "-c", command],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr + result.stdout
    calls = [json.loads(line) for line in Path(env["AZ_LOG"]).read_text().splitlines()]
    assert [call[:2] for call in calls] == [
        ["aksarc", "get-versions"],
        ["k8s-extension", "extension-types"],
        ["connectedmachine", "extension"],
    ]
    assert all(call[0] != "rest" for call in calls)
    assert calls[1][calls[1].index("--extension-type") + 1] == "microsoft.arcnetworking"
    assert calls[2][calls[2].index("--publisher") + 1] == "Microsoft.AzureData"


def test_missing_pinned_version_reports_available_values_without_writes(tmp_path: Path) -> None:
    env = _environment(
        tmp_path,
        """#!/usr/bin/env python3
import json, os, sys
args = sys.argv[1:]
with open(os.environ["AZ_LOG"], "a") as log:
    log.write(json.dumps(args) + "\\n")
if args[:2] == ["aksarc", "get-versions"]:
    print('[{"kubernetesVersion":"1.33.4"},{"kubernetesVersion":"1.33.3"}]')
else:
    raise SystemExit(90)
""",
    )
    command = (
        "source scripts/azure-ops.d/_tier_b_site.sh; "
        "RG_SITE=rg-test; "
        "tier_b_site_check_versions westeurope "
        "/subscriptions/sub/customLocations/jumpstart"
    )
    result = subprocess.run(
        ["bash", "-c", command],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode != 0
    assert "1.33.4" in result.stdout
    assert "1.33.3" in result.stdout
    calls = [json.loads(line) for line in Path(env["AZ_LOG"]).read_text().splitlines()]
    assert len(calls) == 1
    assert all(call[0] not in {"rest", "stack", "disk"} for call in calls)


def test_site_installs_versioned_and_auto_installed_cli_extensions(tmp_path: Path) -> None:
    env = _environment(
        tmp_path,
        """#!/usr/bin/env python3
import json, os, sys
args = sys.argv[1:]
with open(os.environ["AZ_LOG"], "a") as log:
    log.write(json.dumps(args) + "\\n")
if args[:2] == ["extension", "show"]:
    name = args[args.index("--name") + 1]
    if name == "connectedk8s":
        print("1.11.6")
    elif name == "k8s-configuration":
        print("2.3.0")
    else:
        raise SystemExit(1)
elif args[:2] == ["extension", "add"]:
    pass
else:
    raise SystemExit(90)
""",
    )
    result = subprocess.run(
        [
            "bash",
            "-c",
            "source scripts/azure-ops.d/_tier_b_site.sh; tier_b_site_install_extensions",
        ],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    calls = [json.loads(line) for line in Path(env["AZ_LOG"]).read_text().splitlines()]
    additions = [
        call[call.index("--name") + 1] for call in calls if call[:2] == ["extension", "add"]
    ]
    assert additions == ["k8s-extension", "connectedmachine"]


def test_failed_site_stack_replays_the_configured_stage(tmp_path: Path) -> None:
    env = _environment(
        tmp_path,
        """#!/usr/bin/env python3
import sys
args = sys.argv[1:]
if args[:3] == ["stack", "group", "show"]:
    print("true")
else:
    raise SystemExit(90)
""",
    )
    command = (
        "source scripts/azure-ops.d/_tier_b_site.sh; "
        f"TIER_B_SITE_STACK=cp-tierb-site-{RUN}; RG_SITE=rg-test; "
        "tier_b_site_stack_configure_cluster"
    )
    result = subprocess.run(
        ["bash", "-c", command],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr


def test_running_stack_wait_near_deadline_prints_continuation(tmp_path: Path) -> None:
    env = _environment(
        tmp_path,
        """#!/usr/bin/env python3
import sys
args = sys.argv[1:]
if args[:3] == ["stack", "group", "show"]:
    print("Deploying")
else:
    raise SystemExit(90)
""",
    )
    command = (
        "source scripts/azure-ops.d/_tier_b_site.sh; "
        f"CP_RUN_ID={RUN}; TIER_B_SITE_STACK=cp-tierb-site-{RUN}; RG_SITE=rg-test; "
        "TIER_B_SITE_ROWS=''; TIER_B_SITE_CONTINUATION=false; CP_WAIT_INTERVAL=1; "
        "CP_DEADLINE=$((SECONDS + 2)); "
        "tier_b_site_wait_stack abcdef0-1; "
        'test "$TIER_B_SITE_CONTINUATION" = true'
    )
    result = subprocess.run(
        ["bash", "-c", command],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr + result.stdout
    assert f"Continue with /azure tier-b-site-up {RUN} abcdef0-1" in result.stdout


def test_release_check_has_no_running_build_machine_precondition() -> None:
    source = (ROOT / "scripts/azure-ops.d/tier-b-site-up.sh").read_text(encoding="utf-8")
    assert "tier_b_site_require_running_build_machine" not in source


def test_tier_b_site_down_is_idempotent_and_retains_gallery_image(tmp_path: Path) -> None:
    image = {
        "type": "Microsoft.AzureStackHCI/galleryImages",
        "name": f"sql-{RUN[1:]}",
        "id": (
            "/subscriptions/sub/resourceGroups/rg-test/providers/Microsoft.AzureStackHCI/"
            f"galleryImages/sql-{RUN[1:]}"
        ),
        "tags": {"layer": "tier-b-site", "run": RUN},
    }
    env = _site_down_environment(tmp_path, [image])
    result = subprocess.run(
        ["bash", str(ROOT / "scripts/azure-ops.d/tier-b-site-down.sh"), RUN],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "already removed" in result.stdout
    assert image["name"] not in result.stdout


def test_tier_b_site_down_fails_when_a_tagged_site_resource_remains(tmp_path: Path) -> None:
    resource = {
        "type": "Microsoft.AzureStackHCI/virtualMachines",
        "name": "sql-tb1a2b3c",
        "id": (
            "/subscriptions/sub/resourceGroups/rg-test/providers/Microsoft.AzureStackHCI/"
            "virtualMachines/sql-tb1a2b3c"
        ),
        "tags": {"layer": "tier-b-site", "run": RUN},
    }
    env = _site_down_environment(tmp_path, [resource])
    result = subprocess.run(
        ["bash", str(ROOT / "scripts/azure-ops.d/tier-b-site-down.sh"), RUN],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode != 0
    assert "Tier B site cleanup is incomplete" in result.stdout
    assert f"Remaining Tier B site resource: {resource['type']} {resource['name']}" in result.stdout


def test_sql_image_import_keeps_sas_in_private_body_file(tmp_path: Path) -> None:
    fakebin = tmp_path / "bin"
    fakebin.mkdir()
    az = fakebin / "az"
    az.write_text(
        """#!/usr/bin/env python3
import json
import os
import sys
from pathlib import Path

args = sys.argv[1:]
with Path(os.environ["AZ_LOG"]).open("a") as log:
    log.write(json.dumps(args) + "\\n")
if args[:2] == ["account", "show"]:
    print("00000000-1111-2222-3333-444444444444")
elif args[:2] == ["resource", "show"]:
    if not Path(os.environ["IMAGE_CREATED"]).exists():
        raise SystemExit(3)
    if "--query" in args:
        print("Succeeded")
    else:
        print("{}")
elif args[:2] == ["disk", "show"]:
    print("{}")
elif args[:2] == ["disk", "grant-access"]:
    print("https://storage.invalid/disk.vhdx?sig=private-test-sas")
elif args[0] == "rest" and "--method" in args and args[args.index("--method") + 1] == "put":
    body = args[args.index("--body") + 1][1:]
    Path(os.environ["IMAGE_BODY"]).write_text(Path(body).read_text())
    Path(os.environ["IMAGE_CREATED"]).touch()
elif args[:2] in (["disk", "revoke-access"], ["disk", "delete"]):
    pass
else:
    raise SystemExit(90)
""",
        encoding="utf-8",
    )
    az.chmod(0o755)
    image_body = tmp_path / "image-request.json"
    created = tmp_path / "image-created"
    env = os.environ | {
        "PATH": f"{fakebin}:{os.environ['PATH']}",
        "AZ_LOG": str(tmp_path / "az.jsonl"),
        "IMAGE_BODY": str(image_body),
        "IMAGE_CREATED": str(created),
    }
    work = tmp_path / "secure-work"
    work.mkdir(mode=0o700)
    command = (
        "source scripts/azure-ops.d/_tier_b_site.sh; "
        f"CP_RUN_ID={RUN}; RG_SITE=rg-test; CP_LOCATION=westeurope; "
        f"TIER_B_SITE_TEMP_DIR={work}; CP_DEADLINE=$((SECONDS + 30)); "
        "tier_b_site_create_sql_image westeurope /subscriptions/sub/customLocations/jumpstart"
    )
    result = subprocess.run(
        ["bash", "-c", command],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    request = json.loads(image_body.read_text(encoding="utf-8"))
    assert request["properties"]["osType"] == "Windows"
    assert request["properties"]["hyperVGeneration"] == "V2"
    assert "private-test-sas" in request["properties"]["imagePath"]
    assert request["tags"] == {
        "project": "agents-on-the-critical-path",
        "layer": "tier-b-site",
        "run": RUN,
    }
    assert (work / "sql-image-sas").stat().st_mode & 0o777 == 0o600
    assert (work / "sql-image-request.json").stat().st_mode & 0o777 == 0o600
    assert "private-test-sas" not in result.stdout + result.stderr
    calls = [json.loads(line) for line in Path(env["AZ_LOG"]).read_text().splitlines()]
    assert all("private-test-sas" not in argument for call in calls for argument in call)
    assert any(call[:2] == ["disk", "revoke-access"] for call in calls)
    assert any(call[:2] == ["disk", "delete"] for call in calls)
    assert not any(call[:3] == ["stack-hci-vm", "image", "create"] for call in calls)


def test_sql_image_import_resumes_an_in_progress_image(tmp_path: Path) -> None:
    fakebin = tmp_path / "bin"
    fakebin.mkdir()
    az = fakebin / "az"
    az.write_text(
        """#!/usr/bin/env python3
import json
import os
import sys
from pathlib import Path

args = sys.argv[1:]
with Path(os.environ["AZ_LOG"]).open("a") as log:
    log.write(json.dumps(args) + "\\n")
if args[:2] == ["account", "show"]:
    print("00000000-1111-2222-3333-444444444444")
elif args[:2] == ["resource", "show"]:
    if "--query" not in args:
        print('{"properties":{"provisioningState":"Creating"}}')
    else:
        state_file = Path(os.environ["IMAGE_STATE"])
        count = int(state_file.read_text()) + 1 if state_file.exists() else 1
        state_file.write_text(str(count))
        print("Succeeded" if count >= 2 else "Creating")
elif args[:2] == ["disk", "show"]:
    print("{}")
elif args[:2] in (["disk", "revoke-access"], ["disk", "delete"]):
    pass
else:
    raise SystemExit(90)
""",
        encoding="utf-8",
    )
    az.chmod(0o755)
    env = os.environ | {
        "PATH": f"{fakebin}:{os.environ['PATH']}",
        "AZ_LOG": str(tmp_path / "az.jsonl"),
        "IMAGE_STATE": str(tmp_path / "image-state"),
    }
    work = tmp_path / "secure-work"
    work.mkdir(mode=0o700)
    command = (
        "source scripts/azure-ops.d/_tier_b_site.sh; "
        f"CP_RUN_ID={RUN}; RG_SITE=rg-test; CP_LOCATION=westeurope; "
        f"CP_WAIT_INTERVAL=1; TIER_B_SITE_TEMP_DIR={work}; "
        "CP_DEADLINE=$((SECONDS + 30)); "
        "tier_b_site_create_sql_image westeurope /subscriptions/sub/customLocations/jumpstart"
    )
    result = subprocess.run(
        ["bash", "-c", command],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    calls = [json.loads(line) for line in Path(env["AZ_LOG"]).read_text().splitlines()]
    assert sum(call[:2] == ["resource", "show"] for call in calls) >= 3
    assert not any(call[:2] == ["disk", "grant-access"] for call in calls)
    assert not any(call[:2] == ["rest", "--method"] for call in calls)
    assert any(call[:2] == ["disk", "delete"] for call in calls)
