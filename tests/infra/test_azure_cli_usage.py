from __future__ import annotations

import re
import uuid
from collections.abc import Iterator
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SHELL_ROOTS = (ROOT / "scripts", ROOT / "infra")
ROLE_ASSIGNMENT_LIST = re.compile(r"\baz\s+role\s+assignment\s+list\b")
BOUNDED_SLEEP = re.compile(
    r"\bbounded_call\s+(?P<limit>\"[^\"]+\"|'[^']+'|\$\(\(.*?\)\)|\S+)\s+sleep\s+"
    r"(?P<delay>\"[^\"]+\"|'[^']+'|\S+)"
)
ARITHMETIC = re.compile(r"\$\(\(\s*(?P<expression>.*?)\s*\)\)")
ADDITION = re.compile(r"(?P<base>.+?)\s*\+\s*(?P<margin>\d+)")
ASSIGNEE = re.compile(
    r"(?<![\w-])--assignee(?:=|\s+)(?:\"(?P<double>[^\"]*)\"|'(?P<single>[^']*)'|"
    r"(?P<plain>[^\s|;&)]+))"
)


def _logical_lines(path: Path) -> Iterator[tuple[int, str]]:
    lines = path.read_text(encoding="utf-8").splitlines()
    line_number = 1
    index = 0
    while index < len(lines):
        start = line_number
        line = lines[index]
        while line.endswith("\\") and index + 1 < len(lines):
            index += 1
            line = line[:-1] + " " + lines[index].strip()
            line_number += 1
        yield start, line
        index += 1
        line_number += 1


def _shell_files() -> Iterator[Path]:
    for root in SHELL_ROOTS:
        yield from sorted(root.rglob("*.sh"))


def _unquote(value: str) -> str:
    if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
        return value[1:-1]
    return value


def _sleep_margin(limit: str, delay: str) -> int | None:
    limit = _unquote(limit)
    delay = _unquote(delay)
    arithmetic = ARITHMETIC.fullmatch(limit)
    if arithmetic is not None:
        addition = ADDITION.fullmatch(arithmetic.group("expression"))
        if addition is None:
            return None
        base = _unquote(addition.group("base").strip())
        if base == delay:
            return int(addition.group("margin"))
        if base.isdecimal() and delay.isdecimal():
            return int(base) + int(addition.group("margin")) - int(delay)
        return None
    if limit.isdecimal() and delay.isdecimal():
        return int(limit) - int(delay)
    return None


def _assignee_value_is_an_object_id(value: str) -> bool:
    if _is_uuid(value):
        return True
    variable = re.fullmatch(r"\$\{?([A-Za-z_][A-Za-z0-9_]*)\}?", value)
    return variable is not None and variable.group(1).lower().endswith("id")


def _is_uuid(value: str) -> bool:
    try:
        uuid.UUID(value)
    except ValueError:
        return False
    return True


def test_role_assignment_reads_use_azure_cli_safe_options() -> None:
    violations: list[str] = []
    for path in _shell_files():
        for line_number, line in _logical_lines(path):
            if line.lstrip().startswith("#"):
                continue
            for match in ROLE_ASSIGNMENT_LIST.finditer(line):
                command = line[match.start() :]
                location = f"{path.relative_to(ROOT)}:{line_number}"
                if re.search(r"(?<![\w-])--scope(?:=|\s)", command) and re.search(
                    r"(?<![\w-])--all(?:[\s|&;)]|$)", command
                ):
                    violations.append(
                        f"{location}: role assignment list combines --scope and --all"
                    )

                if path.is_relative_to(ROOT / "scripts/azure-ops.d"):
                    has_object_id = re.search(r"(?<![\w-])--assignee-object-id(?:=|\s)", command)
                    fills_no_name = re.search(
                        r"(?<![\w-])--fill-principal-name(?:=|\s+)false\b", command
                    )
                    if not has_object_id and not fills_no_name:
                        violations.append(
                            f"{location}: pipeline role read must use --assignee-object-id "
                            "or --fill-principal-name false"
                        )

                    assignee = ASSIGNEE.search(command)
                    if assignee is not None:
                        value = next(
                            item
                            for item in assignee.group("double", "single", "plain")
                            if item is not None
                        )
                        if not _assignee_value_is_an_object_id(value):
                            violations.append(
                                f"{location}: --assignee must not use a name; use an object ID"
                            )

    assert not violations, "\n".join(violations)


def test_bounded_sleep_calls_leave_a_five_second_margin() -> None:
    violations: list[str] = []
    for path in sorted((ROOT / "scripts").rglob("*.sh")):
        for line_number, line in _logical_lines(path):
            if line.lstrip().startswith("#"):
                continue
            for match in BOUNDED_SLEEP.finditer(line):
                margin = _sleep_margin(match.group("limit"), match.group("delay"))
                if margin is None or margin < 5:
                    violations.append(
                        f"{path.relative_to(ROOT)}:{line_number}: "
                        "bounded_call sleep must have a verified margin of at least five seconds"
                    )

    assert not violations, "\n".join(violations)
