# ruff: noqa: S603

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
WRAPPER = ROOT / "scripts/azure-ops.sh"


def test_wrapper_forwards_arguments(tmp_path: Path) -> None:
    result = subprocess.run(
        [str(WRAPPER), "--log-dir", str(tmp_path), "help", "up"],
        cwd=tmp_path,
        env=os.environ,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0
    assert "./deploy.sh up [--tier-b]" in result.stdout
    assert result.stdout.splitlines()[-1] == "RESULT command=help status=ok exit=0"


@pytest.mark.parametrize("old_command", ["/azure", "/azure status"])
def test_wrapper_rejects_old_prefix_once(old_command: str) -> None:
    result = subprocess.run(
        [str(WRAPPER), old_command],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 2
    assert "The /azure prefix is no longer used; run ./deploy.sh <command>." in result.stderr
    assert result.stdout.splitlines() == ["RESULT command=azure-ops status=usage exit=2"]
