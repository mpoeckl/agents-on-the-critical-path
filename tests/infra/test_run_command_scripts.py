# ruff: noqa: S603, S607

from __future__ import annotations

import os
import re
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
COMMANDS = ROOT / "scripts/azure-ops.d"
SHEBANG = "#!/usr/bin/env bash"
RESPONSE = (
    '{"value":[{"code":"ProvisioningState/succeeded","message":"[stdout]\\nok\\n[stderr]\\n"}]}'
)


def _function(path: Path, name: str) -> str:
    source = path.read_text(encoding="utf-8")
    return source.split(f"{name}() {{", 1)[1].split("\n}\n", 1)[0]


@pytest.mark.parametrize("command", ["tier-a-e2e.sh", "incident-drill.sh"])
def test_node_scripts_start_with_the_bash_interpreter_line(tmp_path: Path, command: str) -> None:
    function = _function(COMMANDS / command, "run_node_script")
    captured = tmp_path / "captured.sh"
    binary = tmp_path / "bin"
    binary.mkdir()
    fake_az = binary / "az"
    fake_az.write_text(
        """#!/usr/bin/env bash
for argument in "$@"; do
  case "$argument" in @*) cp "${argument#@}" "$CAPTURED" ;; esac
done
printf '%s\\n' "$RESPONSE"
""",
        encoding="utf-8",
    )
    fake_az.chmod(0o755)
    script = f"""
set -euo pipefail
TEMP_DIR="$WORK"
CLEANUP_MODE=false
FLOW_DEADLINE=0
RG_SITE=rg-test
site_node_name() {{ printf 'vm-test\\n'; }}
run_node_script() {{
{function}
}}
run_node_script "set -euo pipefail; printf 'ok\\n'"
"""
    result = subprocess.run(
        ["bash", "-c", script],
        capture_output=True,
        check=False,
        text=True,
        env=os.environ
        | {
            "WORK": str(tmp_path),
            "CAPTURED": str(captured),
            "RESPONSE": RESPONSE,
            "PATH": f"{binary}:{os.environ['PATH']}",
        },
        timeout=30,
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout == "ok\n"
    lines = captured.read_text(encoding="utf-8").splitlines()
    assert lines[0] == SHEBANG
    assert lines[1] == "set -euo pipefail; printf 'ok\\n'"


@pytest.mark.parametrize(
    ("command", "fragment"),
    [
        ("link-loss-check.sh", '--scripts "$(printf \'#!/usr/bin/env bash\\n%s\' "$1")"'),
        ("tier-b-e2e.sh", "printf '#!/usr/bin/env bash\\nset -euo pipefail\\n"),
        ("telemetry-canary-check.sh", "printf '#!/usr/bin/env bash\\nset -- %q %q %q\\n'"),
    ],
)
def test_inline_run_command_scripts_start_with_the_bash_interpreter_line(
    command: str, fragment: str
) -> None:
    assert fragment in (COMMANDS / command).read_text(encoding="utf-8")


def test_node_tools_do_not_need_jq() -> None:
    # The site node has no jq; the node tools read and write JSON with Python.
    tools = sorted((ROOT / "scripts/tier-a").glob("*.sh"))
    assert tools
    for path in tools:
        text = path.read_text(encoding="utf-8")
        assert re.search(r"(^|[\s|;&(])jq(\s|$)", text, re.MULTILINE) is None, path.name
