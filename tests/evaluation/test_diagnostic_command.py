"""Verify diagnostic command validation without starting inner-loop services."""

# ruff: noqa: S603

import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture
def fake_commands(tmp_path: Path) -> dict[str, str]:
    """Replace commands reached after validation with harmless PATH stubs."""
    for name in ("bash", "uv", "jq"):
        command = tmp_path / name
        command.write_text(
            '#!/bin/sh\nprintf \'%s\\n\' "$0 $*" >> "$COMMAND_LOG"\nexit 0\n',
            encoding="utf-8",
        )
        command.chmod(0o755)
    return os.environ | {
        "PATH": f"{tmp_path}:{os.environ['PATH']}",
        "COMMAND_LOG": str(tmp_path / "commands.log"),
    }


@pytest.mark.parametrize(
    "arguments",
    [
        ["--cases", "Bad"],
        ["--cases", "a,b,c,d,e,f,g,h,i"],
        ["--cases", "a,,b"],
        ["--cases", ""],
        ["--repeats", "0"],
        ["--repeats", "6"],
        ["--repeats", "1x"],
        ["--cases"],
        ["--unknown"],
    ],
)
def test_script_rejects_bad_options_before_inner_loop(
    fake_commands: dict[str, str], arguments: list[str]
) -> None:
    result = subprocess.run(
        ["/bin/bash", str(ROOT / "scripts/evaluate-agents.sh"), *arguments],
        capture_output=True,
        text=True,
        env=fake_commands,
        check=False,
    )
    assert result.returncode != 0
    assert not Path(fake_commands["COMMAND_LOG"]).exists()


@pytest.mark.parametrize(
    "arguments",
    [
        "--cases Bad",
        "--cases a,b,c,d,e,f,g,h,i",
        "--cases a,,b",
        "--repeats 0",
        "--repeats 6",
        "--repeats 1x",
        "--cases",
        "--unknown",
    ],
)
def test_models_command_rejects_bad_options_before_setup(
    fake_commands: dict[str, str], arguments: str
) -> None:
    result = subprocess.run(
        [
            "/bin/bash",
            str(ROOT / "scripts/models.sh"),
            "evaluate-agents",
            *arguments.split(),
        ],
        capture_output=True,
        text=True,
        env=fake_commands,
        check=False,
    )
    assert result.returncode != 0
    assert not Path(fake_commands["COMMAND_LOG"]).exists()


def test_diagnostic_command_prints_trace_and_ignores_gate(
    fake_commands: dict[str, str], tmp_path: Path
) -> None:
    (tmp_path / "bash").write_text(
        "#!/bin/sh\n"
        'printf \'%s\\n\' "bash $*" >> "$COMMAND_LOG"\n'
        'case "$1" in *inner-loop.sh) exit 0 ;; esac\n'
        'exec /bin/bash "$@"\n',
        encoding="utf-8",
    )
    (tmp_path / "uv").write_text(
        "#!/bin/sh\n"
        'printf \'%s\\n\' "uv $* OTEL_SDK_DISABLED=${OTEL_SDK_DISABLED:-}" >> "$COMMAND_LOG"\n'
        'if [ "$2" = pytest ]; then\n'
        '  cp "$BASELINE" "$EVALUATION_REPORT_DIRECTORY/hello-v1.hello-explorer.diagnostic.json"\n'
        '  printf \'%s\\n\' \'{"run":"base-supported#1","call":1,"model":"test-model",'
        '"tools":["search_guidance"],"response_format":null,"last_message":'
        '{"role":"user","content":"synthetic"},"status":200,'
        '"finish_reason":"tool_calls","content":null,"tool_calls":'
        '[{"name":"search_guidance","arguments":"{}"}],'
        '"usage":{"total_tokens":3}}\' > "$EVALUATION_TRACE_FILE"\n'
        "fi\n"
        'if [ "$2" = python ] && [ "$3" = -m ]; then exit 1; fi\n'
        'if [ "$2" = python ] && [ "$3" = - ]; then exec "$PYTHON" - "$4"; fi\n'
        "exit 0\n",
        encoding="utf-8",
    )
    fake_commands.update(
        {
            "EVALUATION_REPORT_DIRECTORY": str(tmp_path / "reports"),
            "BASELINE": str(
                ROOT / "samples/hello-world/evaluation/hello-v1.rules-only.report.json"
            ),
            "PYTHON": sys.executable,
        }
    )
    result = subprocess.run(
        [
            "/bin/bash",
            str(ROOT / "scripts/evaluate-agents.sh"),
            "--cases",
            "base-supported",
            "--repeats",
            "1",
            "--trace",
        ],
        capture_output=True,
        text=True,
        env=fake_commands,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "<details><summary>Model trace</summary>" in result.stdout
    assert "base-supported#1 call 1" in result.stdout
    assert "search_guidance" in result.stdout
    assert "0 calls left out." in result.stdout
    assert "OTEL_SDK_DISABLED=true" in Path(fake_commands["COMMAND_LOG"]).read_text(
        encoding="utf-8"
    )


def test_models_command_forwards_valid_diagnostic_options(
    fake_commands: dict[str, str],
) -> None:
    result = subprocess.run(
        [
            "/bin/bash",
            str(ROOT / "scripts/models.sh"),
            "evaluate-agents",
            "--cases",
            "base-supported,stop-missing-input",
            "--repeats",
            "1",
            "--trace",
        ],
        capture_output=True,
        text=True,
        env=fake_commands,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    log = Path(fake_commands["COMMAND_LOG"]).read_text(encoding="utf-8")
    assert "uv sync --python 3.12" in log
    assert (
        "bash scripts/evaluate-agents.sh --cases base-supported,stop-missing-input"
        " --repeats 1 --trace"
    ) in log


@pytest.mark.parametrize(
    "command,arguments",
    [
        ("model-profile-tests", ["extra"]),
        ("model-trial", ["bad tag", "model"]),
        ("model-trial", ["latest"]),
        ("model-trial", ["latest", "Bad"]),
        ("model-digests", ["latest", "model/invalid"]),
    ],
)
def test_model_command_rejects_bad_arguments_before_running(
    fake_commands: dict[str, str], command: str, arguments: list[str]
) -> None:
    result = subprocess.run(
        ["/bin/bash", str(ROOT / "scripts/models.sh"), command, *arguments],
        capture_output=True,
        text=True,
        env=fake_commands,
        check=False,
    )
    assert result.returncode != 0
    assert not Path(fake_commands["COMMAND_LOG"]).exists()
    if command == "model-profile-tests":
        assert "Usage: scripts/models.sh model-profile-tests" in result.stdout
    if command == "model-trial" and (len(arguments) == 1 or " " in arguments[0]):
        assert "Usage: scripts/models.sh model-trial" in result.stdout
