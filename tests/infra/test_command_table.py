# ruff: noqa: S603, S607

from __future__ import annotations

import re
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
README = ROOT / "scripts/README.md"
DISPATCHER = ROOT / "scripts/azure-ops.sh"
COMMAND_DIRECTORY = ROOT / "scripts/azure-ops.d"
WORKFLOW = ROOT / ".github/workflows/azure-ops.yml"
GETTING_STARTED = ROOT / "docs/16-getting-started.md"
# Time the job needs besides the command: checkout, sign-in and posting the result.
JOB_MARGIN_MINUTES = 10


def command_rows() -> list[tuple[str, str]]:
    lines = README.read_text(encoding="utf-8").splitlines()
    start = lines.index("## Azure operations command table")
    table = lines[start:]
    header = table.index("| Command | Purpose | Changes Azure | Deadline (minutes) |")
    rows: list[tuple[str, str]] = []
    for line in table[header + 2 :]:
        if not line.startswith("| `/azure "):
            break
        columns = [column.strip() for column in re.split(r"(?<!\\)\|", line.strip("|"))]
        assert len(columns) == 4
        usage = columns[0].strip("`").replace(r"\|", "|")
        command = re.match(r"/azure ([a-z0-9-]+)", usage)
        assert command is not None, usage
        rows.append((usage, command.group(1)))
    return rows


def test_command_table_lists_every_command_file_usage() -> None:
    readme = README.read_text(encoding="utf-8")
    command_files = sorted(COMMAND_DIRECTORY.glob("*.sh"))
    for path in command_files:
        if path.name.startswith("_") or path.name == "lib.sh":
            continue
        usage = next(
            line.removeprefix("# Usage: ")
            for line in path.read_text(encoding="utf-8").splitlines()
            if line.startswith("# Usage: ")
        )
        escaped_usage = usage.replace("|", r"\|")
        assert f"`{escaped_usage}`" in readme


def test_command_table_rows_name_existing_commands() -> None:
    dispatcher = DISPATCHER.read_text(encoding="utf-8")
    case_body = dispatcher.split('case "$op" in', 1)[1].split("\nesac", 1)[0]
    builtins = set(re.findall(r"^  ([a-z][a-z-]*)\)", case_body, re.MULTILINE))
    command_files = {
        path.stem
        for path in COMMAND_DIRECTORY.glob("*.sh")
        if not path.name.startswith("_") and path.name != "lib.sh"
    }
    assert {command for _, command in command_rows()} <= builtins | command_files


def test_command_table_lists_builtin_help_commands() -> None:
    result = subprocess.run(
        ["bash", str(DISPATCHER), "/azure help"],
        capture_output=True,
        check=True,
        text=True,
    )
    builtin_help = result.stdout.split("Deployment, test and removal", 1)[0]
    documented = {usage for usage, _ in command_rows()}
    for usage in re.findall(r"`(/azure [^`]+)`", builtin_help):
        assert usage in documented


def test_getting_started_names_only_documented_operations() -> None:
    documented = {command for _, command in command_rows()}
    getting_started = GETTING_STARTED.read_text(encoding="utf-8")
    names = set(re.findall(r"/azure ([a-z][a-z0-9-]*)", getting_started))
    assert names <= documented


def test_link_loss_command_table_records_azure_changes_and_deadline() -> None:
    lines = README.read_text(encoding="utf-8").splitlines()
    rows = [line for line in lines if line.startswith("| `/azure link-loss-check <run>` |")]
    assert len(rows) == 1
    columns = [column.strip() for column in rows[0].strip("|").split("|")]
    assert columns[2:] == ["Yes", "110"]


def test_incident_drill_command_table_records_azure_changes_and_deadline() -> None:
    lines = README.read_text(encoding="utf-8").splitlines()
    rows = [line for line in lines if line.startswith("| `/azure incident-drill <run>` |")]
    assert len(rows) == 1
    columns = [column.strip() for column in rows[0].strip("|").split("|")]
    assert columns[2:] == ["Yes", "100"]


def test_tier_b_command_table_records_azure_changes_and_deadlines() -> None:
    expected = {
        "down": ("Yes", "60"),
        "status": ("No", "15"),
        "up": ("Yes", "110"),
    }
    lines = README.read_text(encoding="utf-8").splitlines()
    for action, values in expected.items():
        usage = f"| `/azure tier-b-{action} <run>` |"
        rows = [line for line in lines if line.startswith(usage)]
        if action == "up":
            rows = [
                line
                for line in lines
                if line.startswith("| `/azure tier-b-up <run> [<instance region>] [--force]` |")
            ]
        assert len(rows) == 1
        columns = [column.strip() for column in rows[0].strip("|").split("|")]
        assert columns[2:] == list(values)


def test_tier_b_site_commands_are_documented() -> None:
    expected = {
        "down": ("Yes", "60"),
        "diagnostics": ("No", "20"),
        "up": ("Yes", "110"),
    }
    lines = README.read_text(encoding="utf-8").splitlines()
    for action, values in expected.items():
        usage = f"/azure tier-b-site-{action} <run>"
        rows = [line for line in lines if usage in line]
        if action == "up":
            usage = "/azure tier-b-site-up <run> <release version>"
            rows = [line for line in lines if usage in line]
        assert len(rows) == 1
        columns = [column.strip() for column in rows[0].strip("|").split("|")]
        assert columns[2:] == list(values)


def documented_deadlines() -> dict[str, set[str]]:
    lines = README.read_text(encoding="utf-8").splitlines()
    start = lines.index("## Azure operations command table")
    table = lines[start:]
    header = table.index("| Command | Purpose | Changes Azure | Deadline (minutes) |")
    deadlines: dict[str, set[str]] = {}
    for line in table[header + 2 :]:
        if not line.startswith("| `/azure "):
            break
        columns = [column.strip() for column in re.split(r"(?<!\\)\|", line.strip("|"))]
        command = re.match(r"`/azure ([a-z0-9-]+)", columns[0])
        assert command is not None, columns[0]
        deadlines.setdefault(command.group(1), set()).add(columns[3])
    return deadlines


def test_command_deadlines_match_the_table_and_end_before_the_job_limit() -> None:
    limit = re.findall(r"^\s+timeout-minutes: (\d+)$", WORKFLOW.read_text(encoding="utf-8"), re.M)
    assert len(limit) == 1
    latest = int(limit[0]) - JOB_MARGIN_MINUTES
    documented = documented_deadlines()
    for path in sorted(COMMAND_DIRECTORY.glob("*.sh")):
        if path.name.startswith("_") or path.name == "lib.sh":
            continue
        deadlines = re.findall(
            r"^  cp_deadline (\d+)", path.read_text(encoding="utf-8"), re.MULTILINE
        )
        expected = {deadlines[0]} if deadlines else {""}
        assert len(set(deadlines)) <= 1, path.name
        assert documented.get(path.stem) == expected, path.name
        for minutes in deadlines:
            assert int(minutes) <= latest, path.name
