"""Virtual machines of the templates delete the disks that they create."""

from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def _block(source: str, start: int) -> str:
    opening = source[start]
    closing = {"{": "}", "[": "]"}[opening]
    depth = 0
    for index in range(start, len(source)):
        if source[index] == opening:
            depth += 1
        elif source[index] == closing:
            depth -= 1
            if depth == 0:
                return source[start : index + 1]
    raise AssertionError(f"Unbalanced block at {start}")


def test_virtual_machines_delete_their_disks_with_the_vm() -> None:
    # A deployment stack removes only the resources of its template. The disks that a VM
    # creates are not among them and stay behind unless the VM deletes them.
    checked = 0
    for path in sorted((ROOT / "infra").rglob("*.bicep")):
        source = path.read_text(encoding="utf-8")
        if not re.search(
            r"^resource \w+ 'Microsoft\.Compute/virtualMachines@", source, re.MULTILINE
        ):
            continue
        for match in re.finditer(r"\bosDisk: \{", source):
            block = _block(source, match.end() - 1)
            assert "deleteOption: 'Delete'" in block, f"{path.name}: osDisk"
            checked += 1
        for match in re.finditer(r"\bdataDisks: \[", source):
            block = _block(source, match.end() - 1)
            disks = block.count("createOption:")
            assert block.count("deleteOption: 'Delete'") == disks, f"{path.name}: dataDisks"
    assert checked
