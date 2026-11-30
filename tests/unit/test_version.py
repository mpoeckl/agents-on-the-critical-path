"""Check the framework package version from implementation plan section 15.4."""

import critical_path


def test_version() -> None:
    assert critical_path.__version__ == "0.1.0"
