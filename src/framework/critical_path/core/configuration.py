"""Safe configuration loading under sections 5.8 and 13.4."""

from pathlib import Path
from typing import Any

import yaml  # type: ignore[import-untyped]


class _UniqueKeyLoader(yaml.SafeLoader):  # type: ignore[misc]
    def construct_mapping(self, node: Any, deep: bool = False) -> dict[Any, Any]:
        """Reject ambiguous YAML mappings under section 13.4."""
        self.flatten_mapping(node)
        mapping: dict[Any, Any] = {}
        for key_node, value_node in node.value:
            key = self.construct_object(key_node, deep=deep)
            if key in mapping:
                raise ValueError
            mapping[key] = self.construct_object(value_node, deep=deep)
        return mapping


def load_yaml(path: str | Path) -> Any:
    """Read UTF-8 YAML with safe types and unique keys under section 13.4."""
    try:
        return yaml.load(Path(path).read_text(encoding="utf-8"), Loader=_UniqueKeyLoader)  # noqa: S506
    except yaml.YAMLError:
        raise ValueError("Invalid YAML configuration") from None
