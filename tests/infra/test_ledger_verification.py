"""Offline tests for the on-demand ledger verification command."""

import json
import os
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "scripts/tier-a/ledger_verification.sh"


def _runner_settings(tmp_path: Path) -> dict[str, str]:
    kubectl = tmp_path / "kubectl"
    kubectl.write_text('#!/usr/bin/env bash\nexec k3s kubectl "$@"\n', encoding="utf-8")
    kubectl.chmod(0o755)
    kubeconfig = tmp_path / "runner.kubeconfig"
    kubeconfig.write_text("test\n", encoding="utf-8")
    return {
        "CP_KUBECONFIG": str(kubeconfig),
        "CP_WORK_DIR": str(tmp_path / "work"),
        "HOME": str(tmp_path / "runner-home"),
        "HOME_LOG": str(tmp_path / "home-used"),
    }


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
printf '%s\\n' "$HOME" >>"$HOME_LOG"
case " $* " in
  *" get jobs "*) echo '{"items":[]}' ;;
  *" create job "*) echo '{"metadata":{"name":"ledger-verification-test1"}}' ;;
  *" create -f "*) cat >"$FAKE_JOB"; echo "created message" ;;
  *"verification-owner"*) python3 -c \\
    'import json,sys; print(json.load(sys.stdin)["metadata"]["labels"][sys.argv[1]])' \\
    critical-path/verification-owner <"$FAKE_JOB" ;;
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
        | _runner_settings(tmp_path)
        | {
            "PATH": f"{tmp_path}:{os.environ['PATH']}",
            "BASH_ENV": str(bash_env),
            "FAKE_CALLS": str(calls),
            "FAKE_CONDITION": condition,
            "FAKE_JOB": str(tmp_path / "job"),
        },
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == exit_code
    assert result.stderr == ""
    assert (tmp_path / "home-used").read_text().splitlines()[-1] == str(tmp_path / "runner-home")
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


@pytest.mark.parametrize("owned", [True, False])
def test_create_failure_cleans_up_only_owned_job(tmp_path: Path, owned: bool) -> None:
    fake = tmp_path / "k3s"
    fake.write_text(
        """#!/usr/bin/env bash
echo "$*" >>"$FAKE_CALLS"
case " $* " in
  *" get jobs "*) echo '{"items":[]}' ;;
  *" create job "*) echo '{"metadata":{"name":"ledger-verification-test1"}}' ;;
  *" create -f "*) cat >"$FAKE_JOB"; exit 1 ;;
  *"verification-owner"*)
    if [[ "$FAKE_OWNED" == 1 ]]; then
      python3 -c \\
        'import json,sys; print(json.load(sys.stdin)["metadata"]["labels"][sys.argv[1]])' \\
        critical-path/verification-owner <"$FAKE_JOB"
    else
      echo other
    fi ;;
esac
""",
        encoding="utf-8",
    )
    fake.chmod(0o755)
    calls = tmp_path / "calls"
    result = subprocess.run(  # noqa: S603
        ["/bin/bash", str(SCRIPT), "test1"],
        env=os.environ
        | _runner_settings(tmp_path)
        | {
            "PATH": f"{tmp_path}:{os.environ['PATH']}",
            "FAKE_CALLS": str(calls),
            "FAKE_JOB": str(tmp_path / "job"),
            "FAKE_OWNED": "1" if owned else "0",
        },
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 1
    assert result.stdout == '{"job":"failed","result":null}\n'
    assert result.stderr == ""
    assert ("delete job ledger-verification-test1" in calls.read_text()) is owned


@pytest.mark.parametrize("stays_active", [True, False])
def test_waits_for_scheduled_job(tmp_path: Path, stays_active: bool) -> None:
    fake = tmp_path / "k3s"
    fake.write_text(
        """#!/usr/bin/env bash
echo "$*" >>"$FAKE_CALLS"
case " $* " in
  *" get jobs "*)
    if [[ "$FAKE_ACTIVE" == 1 || ! -f "$FAKE_SEEN" ]]; then
      touch "$FAKE_SEEN"
      echo '{"items":[{"metadata":{"ownerReferences":[{"kind":"CronJob",
        "name":"ledger-verification"}]},"status":{"active":1}}]}'
    else
      echo '{"items":[{"metadata":{"ownerReferences":[{"kind":"CronJob",
        "name":"ledger-verification"}]},"status":{"conditions":[
        {"type":"Complete","status":"True"}]}}]}'
    fi ;;
  *" create job "*) exit 1 ;;
esac
""",
        encoding="utf-8",
    )
    fake.chmod(0o755)
    bash_env = tmp_path / "bash-env"
    bash_env.write_text(
        "sleep() { SECONDS=300; }\n" if stays_active else "sleep() { :; }\n",
        encoding="utf-8",
    )
    calls = tmp_path / "calls"
    result = subprocess.run(  # noqa: S603
        ["/bin/bash", str(SCRIPT), "test1"],
        env=os.environ
        | _runner_settings(tmp_path)
        | {
            "PATH": f"{tmp_path}:{os.environ['PATH']}",
            "BASH_ENV": str(bash_env),
            "FAKE_CALLS": str(calls),
            "FAKE_SEEN": str(tmp_path / "seen"),
            "FAKE_ACTIVE": "1" if stays_active else "0",
        },
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 1
    expected = "busy" if stays_active else "failed"
    assert result.stdout == f'{{"job":"{expected}","result":null}}\n'
    assert result.stderr == ""
    recorded = calls.read_text()
    assert ("create job " in recorded) is not stays_active
    assert recorded.count("get jobs ") == (1 if stays_active else 2)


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
