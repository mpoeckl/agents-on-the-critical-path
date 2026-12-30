# ruff: noqa: S603, S607

from __future__ import annotations

import os
import re
import shlex
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
README = ROOT / "scripts/README.md"
DISPATCHER = ROOT / "deploy.sh"
COMMAND_DIRECTORY = ROOT / "scripts/azure-ops.d"
GLOBAL_OPTIONS_WITH_VALUES = {
    "--subscription",
    "--location",
    "--resource-group",
    "--config",
    "--output",
    "--log-dir",
    "--max-minutes",
}
GLOBAL_FLAG_OPTIONS = {"--yes", "--no-mask"}


def public_markdown() -> list[Path]:
    return [
        path
        for path in ROOT.rglob("*.md")
        if not any(part.startswith(".") for part in path.relative_to(ROOT).parts)
    ]


def command_rows() -> list[tuple[str, str]]:
    lines = README.read_text(encoding="utf-8").splitlines()
    start = lines.index("## Azure operations command table")
    table = lines[start:]
    header = table.index("| Command | Purpose | Changes Azure | Deadline (minutes) |")
    rows: list[tuple[str, str]] = []
    for line in table[header + 2 :]:
        if not line.startswith("| `./deploy.sh "):
            break
        columns = [column.strip() for column in re.split(r"(?<!\\)\|", line.strip("|"))]
        assert len(columns) == 4
        usage = columns[0].strip("`").replace(r"\|", "|")
        command = re.match(r"\./deploy\.sh ([a-z0-9-]+)", usage)
        assert command is not None, usage
        rows.append((usage, command.group(1)))
    return rows


def command_after_global_options(invocation: str) -> str | None:
    """Extract the dispatched command after deploy.sh global options."""
    tokens = shlex.split(invocation)
    try:
        index = tokens.index("./deploy.sh") + 1
    except ValueError:
        return None

    while index < len(tokens):
        token = tokens[index]
        if token in GLOBAL_FLAG_OPTIONS:
            index += 1
        elif token in GLOBAL_OPTIONS_WITH_VALUES:
            if index + 1 >= len(tokens):
                return None
            index += 2
        else:
            if re.fullmatch(r"[a-z][a-z0-9-]*", token) or token.startswith("--"):
                return token
            return None
    return None


def documented_commands(text: str) -> set[str]:
    names: set[str] = set()
    for match in re.finditer(r"\./deploy\.sh\b", text):
        invocation = text[match.start() :].splitlines()[0]
        closing_backtick = invocation.find("`")
        if closing_backtick >= 0:
            invocation = invocation[:closing_backtick]
        command = command_after_global_options(invocation)
        if command is not None:
            names.add(command)
    return names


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
    command_files = {
        path.stem
        for path in COMMAND_DIRECTORY.glob("*.sh")
        if not path.name.startswith("_") and path.name != "lib.sh"
    }
    assert {command for _, command in command_rows()} <= {"help"} | command_files


def test_command_table_lists_builtin_help_commands() -> None:
    result = subprocess.run(
        ["bash", str(DISPATCHER), "help"],
        capture_output=True,
        check=True,
        text=True,
    )
    documented = {usage for usage, _ in command_rows()}
    for name in re.findall(r"info <([^>]+)>", result.stdout)[-1].split("|"):
        assert any(usage.startswith(f"./deploy.sh info {name}") for usage in documented)


def test_documentation_names_only_documented_operations() -> None:
    documented = {command for _, command in command_rows()}
    for path in public_markdown():
        names = documented_commands(path.read_text(encoding="utf-8"))
        assert names <= documented, f"{path}: {sorted(names - documented)}"


@pytest.mark.parametrize(
    ("invocation", "expected"),
    [
        ("./deploy.sh retire", "retire"),
        ("./deploy.sh --yes retire", "retire"),
        ("./deploy.sh --max-minutes 15 --resource-group test-group retire", "retire"),
        ("./deploy.sh --output markdown --no-mask retire", "retire"),
    ],
)
def test_command_extraction_skips_global_options(invocation: str, expected: str) -> None:
    assert command_after_global_options(invocation) == expected


def test_public_markdown_has_closing_line() -> None:
    for path in public_markdown():
        assert (
            path.read_text(encoding="utf-8")
            .rstrip()
            .endswith("\n---\n\nReviewed and curated with the help of AI.")
        ), str(path)


def test_link_loss_command_table_records_azure_changes_and_deadline() -> None:
    lines = README.read_text(encoding="utf-8").splitlines()
    rows = [line for line in lines if line.startswith("| `./deploy.sh link-loss-check <run>` |")]
    assert len(rows) == 1
    columns = [column.strip() for column in rows[0].strip("|").split("|")]
    assert columns[2:] == ["Yes", "110"]


def test_incident_drill_command_table_records_azure_changes_and_deadline() -> None:
    lines = README.read_text(encoding="utf-8").splitlines()
    rows = [line for line in lines if line.startswith("| `./deploy.sh incident-drill <run>` |")]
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
        usage = f"| `./deploy.sh tier-b-{action} <run>` |"
        rows = [line for line in lines if line.startswith(usage)]
        if action == "up":
            rows = [
                line
                for line in lines
                if line.startswith(
                    "| `./deploy.sh tier-b-up <run> [<instance region>] [--force]` |"
                )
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
        usage = f"./deploy.sh tier-b-site-{action} <run>"
        rows = [line for line in lines if usage in line]
        if action == "up":
            usage = "./deploy.sh tier-b-site-up <run> <release version>"
            rows = [line for line in lines if usage in line]
        assert len(rows) == 1
        columns = [column.strip() for column in rows[0].strip("|").split("|")]
        assert columns[2:] == list(values)


def test_command_deadlines_have_no_effect_without_a_maximum() -> None:
    env = os.environ.copy()
    env.pop("CP_MAX_MINUTES", None)
    env.pop("CP_MAX_END_EPOCH", None)
    for path in sorted(COMMAND_DIRECTORY.glob("*.sh")):
        if path.name.startswith("_") or path.name == "lib.sh":
            continue
        deadlines = re.findall(
            r"^  cp_deadline (\d+)", path.read_text(encoding="utf-8"), re.MULTILINE
        )
        for minutes in deadlines:
            result = subprocess.run(
                [
                    "bash",
                    "-c",
                    'source "$1"; cp_deadline "$2"; cp_remaining',
                    "bash",
                    str(COMMAND_DIRECTORY / "lib.sh"),
                    minutes,
                ],
                env=env,
                capture_output=True,
                text=True,
                check=True,
            )
            assert int(result.stdout) >= 999999990, path.name
