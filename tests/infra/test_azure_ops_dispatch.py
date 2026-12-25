# ruff: noqa: S603, S607

from __future__ import annotations

import os
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "scripts/azure-ops-dispatch.sh"


def test_continuation_dispatch_is_disabled() -> None:
    result = subprocess.run(
        ["bash", str(SCRIPT)],
        env=os.environ,
        capture_output=True,
        text=True,
        check=False,
        timeout=10,
    )
    assert result.returncode == 0
    assert result.stdout == ""
    assert result.stderr == ""
