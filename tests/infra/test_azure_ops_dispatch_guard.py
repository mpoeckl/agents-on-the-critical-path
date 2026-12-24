# ruff: noqa: S603, S607

import os
import subprocess
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "scripts/azure-ops.sh"
ORIGIN = "https://github.com/example/repo/issues/1#issuecomment-123"


@pytest.mark.parametrize(
    ("command", "continuation", "origin"),
    [
        ("/azure whoami", "1", ORIGIN),
        ("/azure tier-b-up r123456", "0", ORIGIN),
        ("/azure tier-b-up r123456", "invalid", ORIGIN),
        ("/azure tier-b-up r123456", "1", "https://example.com/"),
        ("/azure tier-b-up r123456\n/azure whoami", "1", ORIGIN),
    ],
)
def test_dispatch_refuses_invalid_input(command: str, continuation: str, origin: str) -> None:
    env = os.environ | {
        "CP_DISPATCH": "1",
        "CP_CONTINUATION": continuation,
        "CP_ORIGIN": origin,
    }
    result = subprocess.run(
        ["bash", str(SCRIPT), command], env=env, text=True, capture_output=True, check=False
    )
    assert result.returncode != 0
    assert result.stdout.splitlines()[0] == "InvalidDispatch"
    assert (
        result.stdout.splitlines()[-1]
        == f"RESULT command={command.split()[1]} status=failed exit=1"
    )


@pytest.mark.parametrize("command", ["tier-b-up", "tier-b-site-up", "tier-b-down"])
@pytest.mark.parametrize("continuation", ["1", "5", "1000000"])
def test_dispatch_accepts_allowlisted_command(command: str, continuation: str) -> None:
    env = os.environ | {
        "CP_DISPATCH": "1",
        "CP_CONTINUATION": continuation,
        "CP_MAX_CONTINUATIONS": "4",
        "CP_ORIGIN": ORIGIN,
    }
    result = subprocess.run(
        ["bash", str(SCRIPT), f"/azure {command}"],
        env=env,
        text=True,
        capture_output=True,
        check=False,
    )
    assert result.returncode != 0
    assert "InvalidDispatch" not in result.stdout
