# ruff: noqa: S603, S607

from __future__ import annotations

import contextlib
import os
import shutil
import signal
import subprocess
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
LIBRARY = ROOT / "scripts/azure-ops.d/lib.sh"
PROVIDERS = ROOT / "scripts/azure-ops.d/_providers.sh"


def _result_lines(output: str) -> list[str]:
    return [line for line in output.splitlines() if line.startswith("RESULT ")]


@pytest.mark.parametrize(
    ("command", "override", "expected"),
    [("tier-a-run", "", "150"), ("site-up", "", "2"), ("tier-a-run", "1", "1")],
)
def test_command_stop_grace(command: str, override: str, expected: str) -> None:
    result = subprocess.run(
        ["bash", "-c", 'source "$CP_LIBRARY"; cp_command_stop_grace "$1"', "test", command],
        env=os.environ | {"CP_LIBRARY": str(LIBRARY), "CP_STOP_GRACE_SECONDS": override},
        capture_output=True,
        text=True,
        check=True,
        timeout=5,
    )
    assert result.stdout.strip() == expected


def test_command_stop_grace_rejects_invalid_override(tmp_path: Path) -> None:
    az = tmp_path / "az"
    az.write_text(
        "#!/bin/sh\n"
        'if [ "$1" = account ] && [ "$2" = show ]; then\n'
        "  echo active-subscription\n"
        "else\n"
        '  touch "$AZ_CALLED"\n'
        "fi\n",
        encoding="utf-8",
    )
    az.chmod(0o755)
    called = tmp_path / "called"
    result = subprocess.run(
        [
            "bash",
            str(ROOT / "deploy.sh"),
            "--subscription",
            "active-subscription",
            "--location",
            "swedencentral",
            "--resource-group",
            "rg-test",
            "tier-a-run",
            "0123456-42",
        ],
        env=os.environ
        | {
            "PATH": f"{tmp_path}:{os.environ['PATH']}",
            "AZ_CALLED": str(called),
            "CP_STOP_GRACE_SECONDS": "1.5",
        },
        capture_output=True,
        text=True,
        check=False,
        timeout=5,
    )
    assert result.returncode == 2
    assert "Invalid CP_STOP_GRACE_SECONDS." in result.stderr
    assert _result_lines(result.stdout) == ["RESULT command=tier-a-run status=usage exit=2"]
    assert not called.exists()


def test_site_profile_validator_accepts_fixed_profiles() -> None:
    result = subprocess.run(
        [
            "bash",
            "-c",
            'source "$CP_SITE_LIBRARY"; '
            "site_profile_valid lean && site_profile_valid gpu && site_profile_valid fidelity",
        ],
        env=os.environ | {"CP_SITE_LIBRARY": str(ROOT / "scripts/azure-ops.d/_site.sh")},
        capture_output=True,
        text=True,
        check=False,
        timeout=5,
    )
    assert result.returncode == 0
    assert not result.stdout
    assert not result.stderr


def test_dispatcher_rejects_multiple_cloud_zone_arguments(tmp_path: Path) -> None:
    az = tmp_path / "az"
    az.write_text(
        "#!/bin/sh\n"
        'if [ "$1" = account ] && [ "$2" = show ]; then\n'
        "  echo active-subscription\n"
        "else\n"
        '  touch "$AZ_CALLED"\n'
        "fi\n",
        encoding="utf-8",
    )
    az.chmod(0o755)
    called = tmp_path / "called"
    result = subprocess.run(
        [
            "bash",
            str(ROOT / "deploy.sh"),
            "--subscription",
            "active-subscription",
            "--location",
            "swedencentral",
            "--resource-group",
            "rg-test",
            "cloud-zone-up",
            "release_candidate-1",
            "extra",
        ],
        env=os.environ
        | {
            "PATH": f"{tmp_path}:{os.environ['PATH']}",
            "AZ_CALLED": str(called),
        },
        capture_output=True,
        text=True,
        check=False,
        timeout=5,
    )
    assert result.returncode == 2
    assert "Usage: ./deploy.sh cloud-zone-up [<release version> | --remove-apps]" in result.stderr
    assert _result_lines(result.stdout) == ["RESULT command=cloud-zone-up status=usage exit=2"]
    assert not called.exists()


def test_dispatcher_rejects_invalid_tier_a_run_id(tmp_path: Path) -> None:
    az = tmp_path / "az"
    az.write_text(
        "#!/bin/sh\n"
        'if [ "$1" = account ] && [ "$2" = show ]; then\n'
        "  echo active-subscription\n"
        "else\n"
        '  touch "$AZ_CALLED"\n'
        "fi\n",
        encoding="utf-8",
    )
    az.chmod(0o755)
    called = tmp_path / "called"
    result = subprocess.run(
        [
            "bash",
            str(ROOT / "deploy.sh"),
            "--subscription",
            "active-subscription",
            "--location",
            "swedencentral",
            "--resource-group",
            "rg-test",
            "tier-a-run",
            "0123456-42",
        ],
        env=os.environ
        | {
            "PATH": f"{tmp_path}:{os.environ['PATH']}",
            "AZ_CALLED": str(called),
            "CP_RUN_ID": "bad",
            "CP_LOG_DIR": str(tmp_path / "logs"),
        },
        capture_output=True,
        text=True,
        check=False,
        timeout=5,
    )
    assert result.returncode == 3
    assert "Invalid run ID." in result.stdout
    assert _result_lines(result.stdout) == ["RESULT command=tier-a-run status=preflight exit=3"]
    assert not called.exists()


@pytest.mark.parametrize(
    ("command", "ignore_term", "override", "minimum"),
    [("tier-a-run", False, "1", 0), ("tier-a-run", True, "1", 0.8), ("other", True, "", 1.8)],
)
def test_dispatcher_honours_stop_grace(
    tmp_path: Path, command: str, ignore_term: bool, override: str, minimum: float
) -> None:
    repository = tmp_path / "repository"
    scripts = repository / "scripts"
    commands = scripts / "azure-ops.d"
    commands.mkdir(parents=True)
    shutil.copy(ROOT / "deploy.sh", repository)
    shutil.copy(LIBRARY, commands)
    shutil.copy(PROVIDERS, commands)
    handler = "''" if ignore_term else "'echo handled > \"$HANDLED\"; exit 0'"
    (commands / f"{command}.sh").write_text(
        f'trap {handler} TERM\necho $$ > "$READY_FILE"\nwhile :; do sleep 0.1; done\n',
        encoding="utf-8",
    )
    ready = tmp_path / "ready"
    handled = tmp_path / "handled"
    az = tmp_path / "az"
    az.write_text(
        "#!/bin/sh\n"
        'if [ "$1" = account ] && [ "$2" = show ]; then\n'
        "  echo active-subscription\n"
        "fi\n",
        encoding="utf-8",
    )
    az.chmod(0o755)
    process = subprocess.Popen(
        [
            "bash",
            str(repository / "deploy.sh"),
            command,
            "0123456-42",
        ],
        env=os.environ
        | {
            "READY_FILE": str(ready),
            "HANDLED": str(handled),
            "CP_STOP_GRACE_SECONDS": override,
            "PATH": f"{tmp_path}:{os.environ['PATH']}",
            "AZURE_SUBSCRIPTION_ID": "active-subscription",
            "AZURE_LOCATION": "swedencentral",
            "AZURE_RESOURCE_GROUP": "rg-test",
            "CP_LOG_DIR": str(tmp_path / "logs"),
            **({"CP_RUN_ID": "r123abc"} if command == "tier-a-run" else {}),
        },
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        start_new_session=True,
    )
    try:
        deadline = time.monotonic() + 10
        while not ready.exists() and time.monotonic() < deadline:
            time.sleep(0.01)
        assert ready.exists()
        child = int(ready.read_text(encoding="utf-8"))
        start = time.monotonic()
        os.kill(process.pid, signal.SIGTERM)
        stdout, stderr = process.communicate(timeout=6)
        assert process.returncode == 75, stderr
        resume = f"{command} 0123456-42"
        if command == "tier-a-run":
            resume = f"CP_RUN_ID=r123abc {resume}"
        assert _result_lines(stdout) == [
            f'RESULT command={command} status=incomplete exit=75 resume="{resume}"'
        ]
        assert handled.exists() is not ignore_term
        assert time.monotonic() - start >= minimum
        with pytest.raises(ProcessLookupError):
            os.kill(child, 0)
    finally:
        if process.poll() is None:
            process.kill()
            process.wait()


@pytest.mark.parametrize(
    ("mode", "expected", "maximum"),
    [
        ("az0", 0, None),
        ("az1", 1, None),
        ("az4", 4, None),
        ("deadline", 75, "0"),
    ],
)
def test_command_result_line_maps_exit_codes(mode: str, expected: int, maximum: str | None) -> None:
    command = r"""
source "$CP_LIBRARY"
cp_command_start providers "providers"
az() { return "${1#az}"; }
case "$1" in
  az0|az1|az4) az "$1"; exit $? ;;
  deadline)
    cp_deadline 1
    probe() { echo pending; CP_WAIT_ACTIVE=true; return 1; }
    cp_wait_progress "provider registration" 30 probe
    exit $?
    ;;
esac
"""
    env = os.environ | {"CP_LIBRARY": str(LIBRARY)}
    if maximum is not None:
        env["CP_MAX_MINUTES"] = maximum
    result = subprocess.run(
        ["bash", "-c", command, "bash", mode],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        check=False,
        timeout=10,
    )
    assert result.returncode == expected
    lines = _result_lines(result.stdout)
    assert len(lines) == 1
    status = {0: "ok", 1: "failed", 4: "stalled", 75: "incomplete"}[expected]
    expected_line = f"RESULT command=providers status={status} exit={expected}"
    if expected == 75:
        expected_line += ' resume="providers"'
    assert lines == [expected_line]


def test_sigterm_stops_command_with_resumable_result() -> None:
    command = 'source "$CP_LIBRARY"; cp_command_start providers "providers"; sleep 30'
    process = subprocess.Popen(
        ["bash", "-c", command],
        cwd=ROOT,
        env=os.environ | {"CP_LIBRARY": str(LIBRARY)},
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        start_new_session=True,
    )
    time.sleep(0.1)
    os.killpg(process.pid, signal.SIGTERM)
    stdout, stderr = process.communicate(timeout=10)
    assert process.returncode == 75, stderr
    assert _result_lines(stdout) == [
        'RESULT command=providers status=incomplete exit=75 resume="providers"'
    ]


def test_subshell_cannot_emit_dispatcher_result() -> None:
    command = (
        'source "$CP_LIBRARY"; cp_command_start providers providers; '
        "(cp_command_finish 0); cp_command_finish 0"
    )
    result = subprocess.run(
        ["bash", "-c", command],
        env=os.environ | {"CP_LIBRARY": str(LIBRARY)},
        capture_output=True,
        text=True,
        check=False,
        timeout=5,
    )
    assert result.returncode == 0
    assert _result_lines(result.stdout) == ["RESULT command=providers status=ok exit=0"]


def test_command_interrupt_directory_is_removed_by_owner(tmp_path: Path) -> None:
    marker = tmp_path / "path"
    result = subprocess.run(
        [
            "bash",
            "-c",
            'source "$CP_LIBRARY"; cp_command_start example example; '
            'printf "%s" "$CP_INTERRUPT_FILE" >"$MARKER"; '
            "(cp_interrupt_init; cp_interrupt_request)",
        ],
        env=os.environ | {"CP_LIBRARY": str(LIBRARY), "MARKER": str(marker)},
        capture_output=True,
        text=True,
        check=False,
        timeout=5,
    )
    assert result.returncode == 0
    assert not Path(marker.read_text(encoding="utf-8")).parent.exists()


def test_expired_maximum_survives_caller_error(tmp_path: Path) -> None:
    az = tmp_path / "az"
    az.write_text(
        "#!/bin/sh\n"
        'if [ "$1" = account ] && [ "$2" = show ]; then\n'
        "  echo active-subscription\n"
        "else\n"
        "  sleep 30\n"
        "fi\n",
        encoding="utf-8",
    )
    az.chmod(0o755)
    real_date = shutil.which("date")
    assert real_date is not None
    (tmp_path / "date").write_text(
        "#!/usr/bin/env python3\n"
        "import os, sys\n"
        "from pathlib import Path\n"
        "if sys.argv[1:] == ['+%s']:\n"
        "    counter = Path(os.environ['DATE_CALLS'])\n"
        "    calls = int(counter.read_text()) + 1 if counter.exists() else 1\n"
        "    counter.write_text(str(calls))\n"
        "    print(200 if calls >= 5 else 100)\n"
        "else:\n"
        f"    os.execv({real_date!r}, [{real_date!r}, *sys.argv[1:]])\n",
        encoding="utf-8",
    )
    (tmp_path / "date").chmod(0o755)
    env = os.environ | {
        "PATH": f"{tmp_path}:{os.environ['PATH']}",
        "CP_MAX_MINUTES": "1",
        "AZURE_SUBSCRIPTION_ID": "active-subscription",
        "AZURE_LOCATION": "swedencentral",
        "AZURE_RESOURCE_GROUP": "rg-test",
        "CP_LOG_DIR": str(tmp_path / "logs"),
        "DATE_CALLS": str(tmp_path / "date-calls"),
    }
    result = subprocess.run(
        [
            "bash",
            str(ROOT / "deploy.sh"),
            "info",
            "whoami",
        ],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        check=False,
        timeout=10,
    )
    assert result.returncode == 75
    assert _result_lines(result.stdout) == [
        'RESULT command=info status=incomplete exit=75 resume="info whoami"'
    ]
    assert "info: maximum run time reached" in result.stderr

    swallowed = subprocess.run(
        [
            "bash",
            "-c",
            f'source "{LIBRARY}"; cp_command_start example example; az account show || exit 1',
        ],
        env=env | {"CP_MAX_MINUTES": "0"},
        capture_output=True,
        text=True,
        check=False,
        timeout=10,
    )
    assert swallowed.returncode == 75
    assert _result_lines(swallowed.stdout) == [
        'RESULT command=example status=incomplete exit=75 resume="example"'
    ]


@pytest.mark.parametrize("signum", [signal.SIGTERM, signal.SIGINT])
@pytest.mark.parametrize("hide_setsid", [False, True])
def test_signal_to_dispatcher_stops_running_step(
    tmp_path: Path, signum: int, hide_setsid: bool
) -> None:
    repository = tmp_path / "repository"
    scripts = repository / "scripts"
    commands = scripts / "azure-ops.d"
    commands.mkdir(parents=True)
    shutil.copy(ROOT / "deploy.sh", repository)
    shutil.copy(LIBRARY, commands)
    shutil.copy(PROVIDERS, commands)
    (commands / "sleep-test.sh").write_text(
        'sleep 30 &\necho "$$ $!" > "$READY_FILE"\nwait\n', encoding="utf-8"
    )
    ready = tmp_path / "ready"
    az = tmp_path / "az"
    az.write_text(
        "#!/bin/sh\n"
        'if [ "$1" = account ] && [ "$2" = show ]; then\n'
        "  echo active-subscription\n"
        "fi\n",
        encoding="utf-8",
    )
    az.chmod(0o755)
    env = os.environ | {
        "READY_FILE": str(ready),
        "PATH": f"{tmp_path}:{os.environ['PATH']}",
        "AZURE_SUBSCRIPTION_ID": "active-subscription",
        "AZURE_LOCATION": "swedencentral",
        "AZURE_RESOURCE_GROUP": "rg-test",
        "CP_LOG_DIR": str(tmp_path / "logs"),
    }
    if hide_setsid:
        path = tmp_path / "path"
        path.mkdir()
        for name in (
            "bash",
            "basename",
            "cat",
            "date",
            "dirname",
            "flock",
            "mkdir",
            "mktemp",
            "pkill",
            "rm",
            "sed",
            "sleep",
            "tee",
        ):
            executable = shutil.which(name)
            if executable is not None:
                (path / name).symlink_to(executable)
        (path / "az").symlink_to(az)
        env["PATH"] = str(path)
    process = subprocess.Popen(
        [
            "bash",
            str(repository / "deploy.sh"),
            "sleep-test",
            "r123abc",
        ],
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        start_new_session=True,
    )
    child = sleeper = None
    try:
        deadline = time.monotonic() + 10
        while not ready.exists() and time.monotonic() < deadline:
            time.sleep(0.01)
        if not ready.exists():
            process.terminate()
            stdout, stderr = process.communicate(timeout=5)
            pytest.fail(f"command did not start: {stdout}{stderr}")
        child, sleeper = map(int, ready.read_text(encoding="utf-8").split())
        os.kill(process.pid, signum)
        stdout, stderr = process.communicate(timeout=5)
        assert process.returncode == 75, stderr
        assert _result_lines(stdout) == [
            'RESULT command=sleep-test status=incomplete exit=75 resume="sleep-test r123abc"'
        ]
        for pid in (child, sleeper):
            deadline = time.monotonic() + 2
            while time.monotonic() < deadline:
                with contextlib.suppress(ProcessLookupError):
                    os.kill(pid, 0)
                    time.sleep(0.01)
                    continue
                break
            else:
                pytest.fail(f"child process {pid} is still running")
    finally:
        if process.poll() is None:
            process.kill()
            process.wait()
        if child is not None:
            with contextlib.suppress(ProcessLookupError):
                os.killpg(child, signal.SIGKILL)
        for pid in (child, sleeper):
            if pid is not None:
                with contextlib.suppress(ProcessLookupError):
                    os.kill(pid, signal.SIGKILL)
