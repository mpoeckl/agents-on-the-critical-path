"""Check cursor ownership across the implementation under section 15.7."""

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
            owner = parents.get(parent)
            if isinstance(owner, ast.withitem) and owner.context_expr is parent:
                continue
            if (
                isinstance(owner, ast.Call)
                and isinstance(owner.func, ast.Attribute)
                and owner.func.attr == "enter_context"
                and owner.args == [parent]
            ):
                continue
        unmanaged.append(node.lineno)
    return unmanaged


def test_implementation_cursors_have_an_owner() -> None:
    """Keep connection-owned cursors under explicit cleanup, section 15.7."""
    unmanaged = [
        f"{path.relative_to(ROOT)}:{line}"
        for directory in ("src", "samples")
        for path in sorted((ROOT / directory).rglob("*.py"))
        for line in _unmanaged_cursors(path.read_text(encoding="utf-8"))
    ]
    assert not unmanaged, "Unmanaged cursors:\n" + "\n".join(unmanaged)


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        ("cursor = connection.cursor()", [1]),
        ("helper(connection.cursor())", [1]),
        ("connection.cursor().execute('SELECT 1').fetchall()", [1]),
        ("def rows():\n    return connection.cursor()", [2]),
        ("def rows():\n    yield from connection.cursor()", [2]),
        ("closing(connection.cursor())", [1]),
        ("cursor = closing(connection.cursor())", [1]),
        ("with connection.cursor() as cursor: pass", []),
        ("with closing(connection.cursor()) as cursor: pass", []),
        ("cursor = stack.enter_context(closing(connection.cursor()))", []),
        (
            "cursor = connection.cursor()\n"
            "with closing(connection.cursor()) as managed: pass\n"
            "helper(connection.cursor())",
            [1, 3],
        ),
    ],
)
def test_cursor_ownership_check_rejects_unmanaged_calls(source: str, expected: list[int]) -> None:
    """Catch direct cursor calls while permitting the documented forms, section 15.7."""
    assert _unmanaged_cursors(source) == expected
