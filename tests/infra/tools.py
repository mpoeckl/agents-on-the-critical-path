"""Helpers for infrastructure tests."""

import os
import shutil

import pytest


def require_tool(name: str) -> str:
    """Return a required executable path, skipping unless infrastructure tools are mandatory."""
    path = shutil.which(name)
    if path:
        return path
    if os.environ.get("INFRA_TOOLS_REQUIRED") == "1":
        pytest.fail(f"Required infrastructure tool is unavailable: {name}")
    pytest.skip(f"Infrastructure tool is unavailable: {name}")
