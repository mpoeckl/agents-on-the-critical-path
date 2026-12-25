# ruff: noqa: S603, S607

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from tests.infra.test_cloud_zone import ROOT

pytest_plugins = ("tests.infra.test_cloud_zone",)

COMMAND = ROOT / "scripts/azure-ops.d/exchange-public-check.sh"


def _run(command: Path, env: dict[str, str], *arguments: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["bash", str(command), *arguments],
        capture_output=True,
        check=False,
        text=True,
        env=env,
        cwd=ROOT,
    )


def _install_curl_double(env: dict[str, str]) -> Path:
    curl = Path(env["CURL_ARGUMENT_CAPTURE"]).parent / "curl"
    curl.write_text(
        """#!/usr/bin/env python3
import json
import os
import sys

args = sys.argv[1:]
header = next(
    (args[index + 1] for index, value in enumerate(args[:-1]) if value == "--header"), ""
)
has_token = False
header_mode = None
if header.startswith("@"):
    with open(header[1:], encoding="utf-8") as file:
        has_token = "Authorization: Bearer " in file.read()
    header_mode = os.stat(header[1:]).st_mode & 0o777
output = args[args.index("--output") + 1]
body = args[args.index("--data-binary") + 1]
record = {
    "args": [arg for arg in args if not arg.startswith("@")],
    "has_token": has_token,
    "header_mode": header_mode,
    "url": args[-1],
    "body": body,
}
with open(os.environ["CURL_PUBLIC_CAPTURE"], "a", encoding="utf-8") as capture:
    json.dump(record, capture)
    capture.write("\\n")
if os.environ.get("CURL_FAIL") == ("authenticated" if has_token else "unauthenticated"):
    raise SystemExit(7)
print(os.environ["CURL_AUTH_STATUS"] if has_token else os.environ["CURL_UNAUTH_STATUS"])
""",
        encoding="utf-8",
    )
    curl.chmod(0o755)
    env["CURL_PUBLIC_CAPTURE"] = str(curl.parent / "curl-public-calls")
    env["CURL_UNAUTH_STATUS"] = "401"
    env["CURL_AUTH_STATUS"] = "403"
    env["AZ_SERVICE_BUS_HOST"] = "sb-test.servicebus.windows.net"
    env["PATH"] = f"{curl.parent}:{env['PATH']}"
    return curl


def test_exchange_public_check_sends_both_empty_posts_without_exposing_credentials(
    fake_az: tuple[dict[str, str], Path],
) -> None:
    env, _ = fake_az
    _install_curl_double(env)
    result = _run(COMMAND, env)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "| Without token | 401 |" in result.stdout
    assert "| With token | 403 |" in result.stdout
    assert "test-token-canary" not in result.stdout
    assert "response body" not in result.stdout
    calls = [
        json.loads(line)
        for line in Path(env["CURL_PUBLIC_CAPTURE"]).read_text(encoding="utf-8").splitlines()
    ]
    assert len(calls) == 2
    assert [call["has_token"] for call in calls] == [False, True]
    assert all(
        call["url"] == "https://sb-test.servicebus.windows.net/l2c-example/messages"
        for call in calls
    )
    assert all(call["body"] == "" for call in calls)
    assert all("--max-time" in call["args"] and "10" in call["args"] for call in calls)
    assert all("--max-redirs" in call["args"] and "0" in call["args"] for call in calls)
    assert all("--location" not in call["args"] and "-k" not in call["args"] for call in calls)
    assert calls[1]["header_mode"] == 0o600


@pytest.mark.parametrize(("unauthenticated", "authenticated"), [("401", "401"), ("403", "403")])
def test_exchange_public_check_accepts_protocol_refusal_statuses(
    fake_az: tuple[dict[str, str], Path], unauthenticated: str, authenticated: str
) -> None:
    env, _ = fake_az
    _install_curl_double(env)
    env["CURL_UNAUTH_STATUS"] = unauthenticated
    env["CURL_AUTH_STATUS"] = authenticated
    result = _run(COMMAND, env)
    assert result.returncode == 0, result.stdout + result.stderr


@pytest.mark.parametrize(
    ("unauthenticated", "authenticated"),
    [("200", "401"), ("204", "403")],
)
def test_exchange_public_check_fails_for_non_refusal_statuses(
    fake_az: tuple[dict[str, str], Path], unauthenticated: str, authenticated: str
) -> None:
    env, _ = fake_az
    _install_curl_double(env)
    env["CURL_UNAUTH_STATUS"] = unauthenticated
    env["CURL_AUTH_STATUS"] = authenticated
    result = _run(COMMAND, env)
    assert result.returncode == 1
    assert unauthenticated in result.stdout
    assert "test-token-canary" not in result.stdout


@pytest.mark.parametrize("failed_request", ["unauthenticated", "authenticated"])
def test_exchange_public_check_fails_when_connection_does_not_return_an_http_status(
    fake_az: tuple[dict[str, str], Path], failed_request: str
) -> None:
    env, _ = fake_az
    _install_curl_double(env)
    env["CURL_FAIL"] = failed_request
    result = _run(COMMAND, env)
    assert result.returncode == 1
    assert "000" in result.stdout
    assert "test-token-canary" not in result.stdout


@pytest.mark.parametrize("arguments", [("extra",), ("one", "two")])
def test_exchange_public_check_refuses_wrong_arguments(
    fake_az: tuple[dict[str, str], Path], arguments: tuple[str, ...]
) -> None:
    env, log = fake_az
    _install_curl_double(env)
    result = _run(COMMAND, env, *arguments)
    assert result.returncode == 1
    assert "Usage: ./deploy.sh exchange-public-check" in result.stdout
    assert not log.exists() or "stack group show" not in log.read_text(encoding="utf-8")
