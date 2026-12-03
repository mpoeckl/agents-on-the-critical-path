"""Content-free Tier A checks for sections 12.5 and 15.7."""

from __future__ import annotations

import ipaddress
import os
import socket
import ssl
import subprocess  # noqa: S404
import sys
import urllib.error
import urllib.request
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

HTTP_UNITS = (
    "decision-service",
    "workflow-host",
    "tool-gateway",
    "connector-host",
    "action-executor",
    "boundary-gateway",
)
MODEL_ROLES = ("reasoning", "embedding")
MODEL_CREDENTIAL_PATH = "/var/run/secrets/tokens/model/token"
ALTERNATE_CREDENTIAL_PATH = "/var/run/secrets/tokens/other/token"
SERVICE_TOKEN_ROUTES = {
    "decision-service": "/internal/v1/runs",
    "connector-host": "/internal/v1/connectors/read",
    "tool-gateway": "/internal/v1/rules/evaluations",
}
CA_PATH = "/var/run/trust/ca.crt"

Resolver = Callable[..., list[tuple[Any, ...]]]
Connector = Callable[..., socket.socket]
UrlOpen = Callable[..., Any]


def _host(value: str) -> str:
    candidate = value if "://" in value else f"//{value}"
    return urlsplit(candidate).hostname or ""


def check_private_resolution(
    host: str,
    prefix: str,
    resolver: Resolver = socket.getaddrinfo,
) -> tuple[bool, str | None]:
    try:
        network = ipaddress.ip_network(prefix, strict=False)
        records = resolver(host, None, type=socket.SOCK_STREAM)
        addresses = {ipaddress.ip_address(record[4][0]) for record in records}
    except (OSError, ValueError, IndexError, TypeError):
        return False, "resolution-failed"
    if not addresses:
        return False, "resolution-empty"
    if not all(address in network for address in addresses):
        return False, "address-not-private"
    return True, None


def check_metadata_blocked(
    connector: Connector = socket.create_connection,
) -> tuple[bool, str | None]:
    connection: socket.socket | None = None
    try:
        connection = connector(("169.254.169.254", 80), timeout=5)
    except OSError:
        return True, None
    finally:
        if connection is not None:
            connection.close()
    return False, "metadata-reachable"


def _http_status(
    url: str,
    token: str | None,
    context: ssl.SSLContext,
    opener: UrlOpen = urllib.request.urlopen,
) -> int | None:
    headers = {"Authorization": "Bearer " + token} if token else {}
    request = urllib.request.Request(url, headers=headers)  # noqa: S310
    try:
        with opener(request, timeout=10, context=context) as response:
            return int(response.status)
    except urllib.error.HTTPError as error:
        status = error.code
        error.close()
        return status
    except (OSError, ValueError, urllib.error.URLError):
        return None


class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    def redirect_request(
        self,
        _request: urllib.request.Request,
        _response: Any,
        _code: int,
        _message: str,
        _headers: Any,
        _new_url: str,
    ) -> None:
        return None


def _open_without_redirects(
    request: urllib.request.Request,
    *,
    timeout: float,
    context: ssl.SSLContext,
) -> Any:
    opener = urllib.request.build_opener(
        _NoRedirectHandler(),
        urllib.request.HTTPSHandler(context=context),
    )
    return opener.open(request, timeout=timeout)


def check_service_token(
    service: str,
    scenario: str,
    token: str | None,
    context: ssl.SSLContext,
    opener: UrlOpen = _open_without_redirects,
) -> tuple[bool, str | None]:
    expected_status = {"no-token": 401, "wrong-audience": 401, "outside-matrix": 403}
    expected = expected_status[scenario]
    if scenario != "no-token" and not token:
        return False, "token-unavailable"

    headers = {"Content-Type": "application/json"}
    if token:
        headers["Authorization"] = "Bearer " + token
    request = urllib.request.Request(
        f"https://{service}.{service}.svc:8443{SERVICE_TOKEN_ROUTES[service]}",
        data=b"{}",
        headers=headers,
        method="POST",
    )
    try:
        with opener(request, timeout=10, context=context) as response:
            status = int(response.status)
    except urllib.error.HTTPError as error:
        status = error.code
        error.close()
    except (OSError, ValueError, urllib.error.URLError):
        return False, "no-response"
    if status == expected:
        return True, None
    return False, f"status-{status:03d}"


def check_readiness(
    unit: str,
    context: ssl.SSLContext,
    opener: UrlOpen = urllib.request.urlopen,
) -> tuple[bool, str | None]:
    status = _http_status(
        f"https://{unit}.{unit}.svc:8443/readyz",
        None,
        context,
        opener,
    )
    if status == 200:
        return True, None
    return False, "request-failed" if status is None else "unexpected-status"


def _read_token(path: str) -> str | None:
    try:
        return Path(path).read_text(encoding="utf-8").strip() or None
    except OSError:
        return None


def check_model_token(
    endpoint: str,
    token: str | None,
    context: ssl.SSLContext,
    *,
    expected: str,
    opener: UrlOpen = urllib.request.urlopen,
) -> tuple[bool, str | None]:
    parsed = urlsplit(endpoint)
    if parsed.scheme != "https" or not parsed.hostname:
        return False, "endpoint-invalid"
    status = _http_status(f"{endpoint.rstrip('/')}/models", token, context, opener)
    if status is None:
        return False, "request-failed"
    valid = (
        status not in {401, 403}
        if expected == "accepted"
        else (status == 401 if expected == "no-token" else status in {401, 403})
    )
    return (True, None) if valid else (False, "unexpected-status")


def check_service_bus_tls(
    host: str,
    prefix: str,
    *,
    connector: Connector = socket.create_connection,
    context: ssl.SSLContext | None = None,
) -> tuple[bool, str | None]:
    raw: socket.socket | None = None
    secure: ssl.SSLSocket | None = None
    try:
        raw = connector((host, 5671), timeout=10)
        secure = (context or ssl.create_default_context()).wrap_socket(
            raw,
            server_hostname=host,
        )
        address = ipaddress.ip_address(secure.getpeername()[0])
        network = ipaddress.ip_network(prefix, strict=False)
        if address not in network:
            return False, "address-not-private"
        return True, None
    except (OSError, ValueError, IndexError, TypeError):
        return False, "tls-failed"
    finally:
        if secure is not None:
            secure.close()
        elif raw is not None:
            raw.close()


def _run_model_smoke(environment: Mapping[str, str]) -> bool:
    child_environment = os.environ.copy()
    child_environment.update(environment)
    child_environment["MODEL_ENVIRONMENT"] = "tier-a"
    try:
        result = subprocess.run(  # noqa: S603
            [sys.executable, "-m", "critical_path.models.smoke", "--zone", "local"],
            check=False,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            env=child_environment,
            timeout=600,
        )
    except (OSError, subprocess.TimeoutExpired):
        return False
    return result.returncode == 0


def run_checks(
    environment: Mapping[str, str],
    *,
    resolver: Resolver = socket.getaddrinfo,
    connector: Connector = socket.create_connection,
    opener: UrlOpen = _open_without_redirects,
    model_smoke: Callable[[Mapping[str, str]], bool] = _run_model_smoke,
) -> tuple[list[dict[str, str | None]], int]:
    """Run the site, identity, network and model checks in the documented order."""
    prefix = environment.get("SITE_PRIVATE_ENDPOINT_PREFIX", "")
    bus_host = _host(environment.get("SITE_EXCHANGE_NAMESPACE", ""))
    registry_host = _host(environment.get("SITE_REGISTRY", ""))
    registry_data_host = _host(environment.get("SITE_REGISTRY_DATA_HOST", ""))
    checks: list[tuple[str, Callable[[], tuple[bool, str | None]]]] = []
    for name, host in (
        ("resolve-service-bus", bus_host),
        ("resolve-registry", registry_host),
        ("resolve-registry-data", registry_data_host),
    ):
        checks.append(
            (
                name,
                lambda host=host: (
                    check_private_resolution(host, prefix, resolver)
                    if host
                    else (False, "setting-missing")
                ),
            )
        )
    checks.append(("metadata-blocked", lambda: check_metadata_blocked(connector)))

    try:
        ca_path = environment.get("TIER_A_CA_FILE", CA_PATH)
        tls_context = ssl.create_default_context(cafile=ca_path)
    except (OSError, ssl.SSLError):
        tls_context = ssl.create_default_context()
        ca_ready = False
    else:
        ca_ready = True
    for unit in HTTP_UNITS:
        checks.append(
            (
                f"ready-{unit}",
                lambda unit=unit: (
                    check_readiness(unit, tls_context, opener)
                    if ca_ready
                    else (False, "trust-bundle-unavailable")
                ),
            )
        )

    service_token_dir = environment.get("TIER_A_SERVICE_TOKEN_DIR", "/var/run/secrets/tokens")
    other_service_token = _read_token(
        environment.get("TIER_A_OTHER_TOKEN_FILE", ALTERNATE_CREDENTIAL_PATH)
    )
    for service in SERVICE_TOKEN_ROUTES:
        service_token = _read_token(f"{service_token_dir}/{service}/token")
        for scenario, token in (
            ("no-token", None),
            ("wrong-audience", other_service_token),
            ("outside-matrix", service_token),
        ):
            name = f"token-{service}-{scenario}"
            checks.append(
                (
                    name,
                    lambda service=service, scenario=scenario, token=token: (
                        check_service_token(service, scenario, token, tls_context, opener)
                        if ca_ready
                        else (False, "trust-bundle-unavailable")
                    ),
                )
            )

    model_token = _read_token(environment.get("TIER_A_MODEL_TOKEN_FILE", MODEL_CREDENTIAL_PATH))
    other_token = _read_token(environment.get("TIER_A_OTHER_TOKEN_FILE", ALTERNATE_CREDENTIAL_PATH))
    for role in MODEL_ROLES:
        endpoint = environment.get(f"SITE_MODEL_ENDPOINTS_{role.upper()}", "")
        for expected, token in (
            ("accepted", model_token),
            ("no-token", None),
            ("wrong-audience", other_token),
        ):
            name = f"model-{role}-{expected}"
            checks.append(
                (
                    name,
                    lambda endpoint=endpoint, token=token, expected=expected: (
                        check_model_token(
                            endpoint,
                            token,
                            tls_context,
                            expected=expected,
                            opener=opener,
                        )
                        if endpoint and (expected == "no-token" or token)
                        else (False, "setting-missing" if not endpoint else "token-unavailable")
                    ),
                )
            )

    checks.append(
        (
            "service-bus-private-tls",
            lambda: (
                check_service_bus_tls(bus_host, prefix, connector=connector)
                if bus_host and prefix
                else (False, "setting-missing")
            ),
        )
    )
    smoke_environment = dict(environment)
    smoke_environment.update(
        {
            "MODEL_ENVIRONMENT": "tier-a",
            "MODEL_ENDPOINT_REASONING": environment.get("SITE_MODEL_ENDPOINTS_REASONING", ""),
            "MODEL_ENDPOINT_EMBEDDING": environment.get("SITE_MODEL_ENDPOINTS_EMBEDDING", ""),
            "MODEL_TOKEN_FILE": environment.get("TIER_A_MODEL_TOKEN_FILE", MODEL_CREDENTIAL_PATH),
            "MODEL_CA_FILE": environment.get("TIER_A_CA_FILE", CA_PATH),
        }
    )
    checks.append(
        (
            "model-roles",
            lambda: (True, None) if model_smoke(smoke_environment) else (False, "smoke-failed"),
        )
    )

    results = []
    failed = 0
    for name, check in checks:
        try:
            passed, code = check()
        except Exception:
            passed, code = False, "check-error"
        results.append(
            {
                "check": name,
                "outcome": "passed" if passed else "failed",
                "code": None if passed else code or "check-failed",
            }
        )
        failed += int(not passed)
    return results, failed
