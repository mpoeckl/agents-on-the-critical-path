from __future__ import annotations

from pathlib import Path

import pytest


@pytest.fixture(autouse=True)
def isolate_deployment_logs(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CP_LOG_DIR", str(tmp_path / "deploy-logs"))
    monkeypatch.setenv("CP_BUILD_MACHINE_LEASE_DIR", str(tmp_path / "build-machine-leases"))
