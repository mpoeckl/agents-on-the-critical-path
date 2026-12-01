"""Safe YAML configuration loading under sections 5.8 and 13.4."""

from pathlib import Path

import pytest
from critical_path.core.configuration import load_yaml


def test_load_yaml_reads_utf8(tmp_path: Path) -> None:
    path = tmp_path / "configuration.yaml"
    path.write_text("owner: organisation\nname: café\n", encoding="utf-8")
    assert load_yaml(path) == {"owner": "organisation", "name": "café"}


@pytest.mark.parametrize(
    "content",
    [
        "outer:\n  version: 1\n  version: 2\n",
        "value: !!python/object/apply:builtins.str [unsafe]\n",
        "outer: [unclosed\n",
    ],
)
def test_load_yaml_refuses_duplicate_keys_and_unsafe_types(tmp_path: Path, content: str) -> None:
    path = tmp_path / "configuration.yaml"
    path.write_text(content, encoding="utf-8")
    with pytest.raises(ValueError):
        load_yaml(path)
