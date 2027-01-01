"""Helpers for infrastructure tests."""

# ruff: noqa: S603, S607

import fcntl
import hashlib
import json
import os
import shutil
import subprocess
import tempfile
from functools import cache
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]


@cache
def provider_names(classification: str = "required", layer: str = "all") -> tuple[str, ...]:
    """Return one cached provider classification for infrastructure test fakes."""
    output = subprocess.check_output(
        [
            "bash",
            "-c",
            'source "$1"; cp_provider_names "$2" "$3"',
            "bash",
            str(ROOT / "scripts/azure-ops.d/_providers.sh"),
            classification,
            layer,
        ],
        text=True,
    )
    return tuple(output.splitlines())


@cache
def compiled_template(path: str, bicep: str) -> str:
    """Compile a Bicep template once per test session and return its JSON."""
    return _cached_bicep((bicep, "build", "--stdout", path))


def compiled_parameter_file(path: str, bicep: str) -> str:
    """Compile bootstrap parameters once per test session and environment."""
    environment = tuple(
        sorted(
            (k, v) for k, v in os.environ.items() if k.startswith("CP_") or k == "AZURE_LOCATION"
        )
    )
    return _cached_bicep((bicep, "build-params", path, "--stdout"), environment)


@cache
def _cached_bicep(command: tuple[str, ...], environment: tuple[tuple[str, str], ...] = ()) -> str:
    run_id = os.environ.get("PYTEST_XDIST_TESTRUNUID")
    cache_dir = Path(tempfile.gettempdir()) / f"critical-path-bicep-{run_id}" if run_id else None
    if cache_dir is None or environment:
        return _run_bicep(list(command))
    cache_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    key = hashlib.sha256(repr((command, environment)).encode()).hexdigest()
    cached = cache_dir / f"{key}.json"
    with (cache_dir / f"{key}.lock").open("w", encoding="utf-8") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if cached.exists():
            return cached.read_text(encoding="utf-8")
        output = _run_bicep(list(command))
        temporary = cache_dir / f"{key}.{os.getpid()}.tmp"
        temporary.write_text(output, encoding="utf-8")
        os.chmod(temporary, 0o600)
        temporary.replace(cached)
        return output


def _run_bicep(command: list[str]) -> str:
    result = subprocess.run(command, capture_output=True, check=False, text=True)
    if result.returncode:
        raise subprocess.CalledProcessError(
            result.returncode, command, output=result.stdout, stderr=result.stderr
        )
    return result.stdout


def provider_inventory_json(layer: str = "all", unregistered: str | None = None) -> str:
    """Return the fake Azure provider inventory for one test environment."""
    return json.dumps(
        [
            {
                "namespace": name,
                "registrationState": "NotRegistered" if name == unregistered else "Registered",
            }
            for name in provider_names("required", layer)
        ]
    )


def require_tool(name: str) -> str:
    """Return a required executable path, skipping unless infrastructure tools are mandatory."""
    path = shutil.which(name)
    if path:
        return path
    if os.environ.get("INFRA_TOOLS_REQUIRED") == "1":
        pytest.fail(f"Required infrastructure tool is unavailable: {name}")
    pytest.skip(f"Infrastructure tool is unavailable: {name}")
