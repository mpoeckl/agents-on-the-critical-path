# ruff: noqa: S603, S607

import os
import subprocess
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "scripts/azure-ops.sh"
ORIGIN = "https://github.com/example/repo/issues/1#issuecomment-123"


@pytest.mark.parametrize(
    ("command", "continuation", "maximum", "origin"),
    [
        ("/azure whoami", "1", "4", ORIGIN),
        ("/azure tier-b-up r123456", "0", "4", ORIGIN),
        ("/azure tier-b-up r123456", "5", "4", ORIGIN),
        ("/azure tier-b-up r123456", "1", "invalid", ORIGIN),
        ("/azure tier-b-up r123456", "1", "4", "https://example.com/"),
        ("/azure tier-b-up r123456\n/azure whoami", "1", "4", ORIGIN),
    ],
)
def test_dispatch_refuses_invalid_input(
    command: str, continuation: str, maximum: str, origin: str
) -> None:
    env = os.environ | {
        "CP_DISPATCH": "1",
        "CP_CONTINUATION": continuation,
        "CP_MAX_CONTINUATIONS": maximum,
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
def test_dispatch_accepts_allowlisted_command(command: str) -> None:
    env = os.environ | {
        "CP_DISPATCH": "1",
        "CP_CONTINUATION": "1",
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
