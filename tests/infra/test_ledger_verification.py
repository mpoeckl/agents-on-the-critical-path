"""Offline tests for the on-demand ledger verification command."""

import json
import os
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "scripts/tier-a/ledger_verification.sh"


@pytest.mark.parametrize(
    ("condition", "expected", "exit_code"),
    [("Complete", "complete", 0), ("Failed", "failed", 1), ("", "timeout", 1)],
)
def test_job_result_and_cleanup(
    tmp_path: Path, condition: str, expected: str, exit_code: int
) -> None:
    fake = tmp_path / "k3s"
    fake.write_text(
        """#!/usr/bin/env bash
echo "$*" >>"$FAKE_CALLS"
case " $* " in
  *" create job "*) echo "created message" ;;
  *" get job "*) echo "$FAKE_CONDITION" ;;
  *" logs "*) printf '%s%s\\n' '{"verification":"ledger","passed":true,' \
    '"records":1,"chains":1,"digests":1,"failureCodes":[]}' ;;
  *" delete job "*) echo "deleted message" ;;
esac
""",
        encoding="utf-8",
    )
    fake.chmod(0o755)
    bash_env = tmp_path / "bash-env"
    bash_env.write_text("sleep() { :; }\n", encoding="utf-8")
    calls = tmp_path / "calls"
    result = subprocess.run(  # noqa: S603
        ["/bin/bash", str(SCRIPT), "test1"],
        env=os.environ
        | {
            "PATH": f"{tmp_path}:{os.environ['PATH']}",
            "BASH_ENV": str(bash_env),
            "FAKE_CALLS": str(calls),
            "FAKE_CONDITION": condition,
        },
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == exit_code
    assert result.stderr == ""
    assert len(result.stdout.splitlines()) == 1
    assert json.loads(result.stdout) == {
        "job": expected,
        "result": {
            "verification": "ledger",
            "passed": True,
            "records": 1,
            "chains": 1,
            "digests": 1,
            "failureCodes": [],
        },
    }
    assert "delete job ledger-verification-test1" in calls.read_text()


@pytest.mark.parametrize("name", ["UPPER", "bad-name", "", "a" * 21])
def test_invalid_name_makes_no_calls(tmp_path: Path, name: str) -> None:
    calls = tmp_path / "calls"
    result = subprocess.run(  # noqa: S603
        ["/bin/bash", str(SCRIPT), name],
        env=os.environ | {"FAKE_CALLS": str(calls)},
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 1
    assert result.stdout == '{"job":"failed","result":null}\n'
    assert result.stderr == ""
    assert not calls.exists()
