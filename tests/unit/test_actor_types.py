"""Keep system actors limited to external systems under section 6.3."""

import ast
from collections import Counter
from pathlib import Path

_SYSTEM_ACTOR_COMMENTS = {
    Path("src/framework/critical_path/exchange/reports.py"): Counter(
        {"# Reported partner transitions retain their external-system actor.": 1}
    ),
    Path("src/services/partner-exchange/partner_exchange/routes.py"): Counter(
        {"# The authenticated partner partition identifies the external system.": 2}
    ),
}


def test_system_actor_literals_are_only_external_systems() -> None:
    root = Path(__file__).resolve().parents[2]
    actual: dict[Path, Counter[str]] = {}
    for source_root in (root / "src/framework", root / "src/services"):
        for path in source_root.rglob("*.py"):
            source = path.read_text(encoding="utf-8")
            lines = source.splitlines()
            tree = ast.parse(source, filename=str(path))
            for node in ast.walk(tree):
                if not isinstance(node, ast.Dict):
                    continue
                if not any(
                    isinstance(key, ast.Constant)
                    and key.value == "type"
                    and isinstance(value, ast.Constant)
                    and value.value == "system"
                    for key, value in zip(node.keys, node.values, strict=True)
                ):
                    continue
                comment = lines[node.lineno - 2].strip() if node.lineno > 1 else ""
                relative_path = path.relative_to(root)
                actual.setdefault(relative_path, Counter())[comment] += 1

    assert actual == _SYSTEM_ACTOR_COMMENTS
