"""Nested deployment names of the Bicep templates under infra/."""

from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
INFRA = ROOT / "infra"
MODULE = re.compile(r"^module\s+\w+\s+'(?P<path>[^']+)'\s*=\s*[\[{]")
NAME = re.compile(r"^(?P<indent>\s+)name:\s*(?P<name>.+?)\s*$")
PARAMS = re.compile(r"^\s+params:\s*\{")


def module_names(path: Path) -> list[tuple[str, str]]:
    """Return the deployment name expression and the reference of each module of a file."""
    lines = path.read_text(encoding="utf-8").splitlines()
    modules: list[tuple[str, str]] = []
    for index, line in enumerate(lines):
        match = MODULE.match(line)
        if match is None:
            continue
        for body in lines[index + 1 :]:
            if body.startswith(("}", "]")) or PARAMS.match(body):
                break
            name = NAME.match(body)
            if name is not None and len(name.group("indent")) <= 4:
                modules.append((name.group("name"), match.group("path")))
                break
    return modules


def local_modules(path: Path) -> list[tuple[str, Path]]:
    """Return the modules of a file that reference another Bicep file of the repository."""
    return [
        (name, (path.parent / reference).resolve())
        for name, reference in module_names(path)
        if not reference.startswith(("br:", "br/", "ts:", "ts/"))
    ]


def test_module_names_are_found() -> None:
    names = module_names(INFRA / "platform" / "main.bicep")
    assert ("'platform-network-${suffix}'", "modules/network.bicep") in names


def test_nested_deployment_names_differ_from_their_parents() -> None:
    # Azure refuses a deployment whose nested deployment has the same name as its parent.
    repeated = []
    for path in sorted(INFRA.rglob("*.bicep")):
        for name, child in local_modules(path):
            if child.is_file() and name in {child_name for child_name, _ in module_names(child)}:
                repeated.append(f"{path.relative_to(ROOT)}: {name}")
    assert not repeated


def test_module_names_are_unique_within_each_file() -> None:
    for path in sorted(INFRA.rglob("*.bicep")):
        names = [name for name, _ in module_names(path)]
        assert len(names) == len(set(names)), path
