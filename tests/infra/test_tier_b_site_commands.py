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


def test_tier_b_site_up_requires_a_succeeded_host_stack(tmp_path: Path) -> None:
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
    )
    result = subprocess.run(
        ["bash", str(ROOT / "scripts/azure-ops.d/tier-b-site-up.sh"), RUN, "abcdef0-1"],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode != 0
    assert "The Tier B host stack must have succeeded" in result.stdout
    assert not Path(env["AZ_LOG"]).exists()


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
