"""Check cursor ownership for decision commands under section 15.7."""

import ast
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]


def _unmanaged_cursors(source: str) -> list[int]:
    tree = ast.parse(source)
    parents = {child: parent for parent in ast.walk(tree) for child in ast.iter_child_nodes(parent)}
    unmanaged = []
    for node in ast.walk(tree):
        if not (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr == "cursor"
        ):
            continue
        parent = parents.get(node)
        if isinstance(parent, ast.withitem) and parent.context_expr is node:
            continue
        if (
            isinstance(parent, ast.Call)
            and isinstance(parent.func, ast.Name)
            and parent.func.id == "closing"
            and parent.args == [node]
        ):
            continue
        unmanaged.append(node.lineno)
    return unmanaged


@pytest.mark.parametrize("module", ["approvals", "recheck", "readback"])
def test_decision_cursors_have_an_owner(module: str) -> None:
    """Keep connection-owned cursors under explicit cleanup, section 15.7."""
    path = ROOT / "src" / "framework" / "critical_path" / "decisions" / f"{module}.py"
    assert _unmanaged_cursors(path.read_text(encoding="utf-8")) == []


def test_cursor_ownership_check_rejects_unmanaged_calls() -> None:
    """Catch direct cursor calls while permitting the documented forms, section 15.7."""
    source = (
        "cursor = connection.cursor()\n"
        "with connection.cursor() as cursor: pass\n"
        "with closing(connection.cursor()) as cursor: pass\n"
    )
    assert _unmanaged_cursors(source) == [1]
