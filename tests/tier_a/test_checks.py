from __future__ import annotations

import socket
import ssl
import urllib.error
from pathlib import Path
from typing import Any

from tests.tier_a import checks

PRIVATE_PREFIX = "10.40.2.0/24"


def test_private_resolution_requires_all_results_inside_prefix() -> None:
    private = (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("10.40.2.15", 0))
    public = (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("10.40.3.15", 0))

    assert checks.check_private_resolution(
        "registry.test", PRIVATE_PREFIX, lambda *_a, **_k: [private]
    ) == (
        True,
        None,
    )
    assert checks.check_private_resolution(
        "registry.test", PRIVATE_PREFIX, lambda *_a, **_k: [private, public]
    ) == (False, "address-not-private")


def test_metadata_check_fails_if_connection_succeeds() -> None:
    class Connection:
        closed = False

        def close(self) -> None:
            self.closed = True

    connection = Connection()
    assert checks.check_metadata_blocked(lambda *_a, **_k: connection) == (
        False,
        "metadata-reachable",
    )
    assert connection.closed


def test_model_status_contract_handles_http_errors_without_exposing_content() -> None:
    class Response:
        status = 200

        def __enter__(self) -> Response:
            return self

        def __exit__(self, *_args: object) -> None:
            return None

    def open_request(request: Any, **_kwargs: object) -> Response:
        assert request.get_header("Authorization").startswith("Bearer ")
        return Response()

    context = ssl.create_default_context()
    assert checks.check_model_token(
        "https://model.test/v1",
        "model-token",
        context,
        expected="accepted",
        opener=open_request,
    ) == (True, None)

    def unauthorised(*_args: object, **_kwargs: object) -> None:
        raise urllib.error.HTTPError("url", 401, "no", {}, None)

    assert checks.check_model_token(
        "https://model.test/v1",
        None,
        context,
        expected="no-token",
        opener=unauthorised,
    ) == (True, None)
    assert checks.check_model_token(
        "https://model.test/v1",
        "other-token",
        context,
        expected="wrong-audience",
        opener=unauthorised,
    ) == (True, None)


def test_run_checks_print_shape_and_order_with_fakes(
    tmp_path: Path,
    monkeypatch: Any,
) -> None:
    ca_file = tmp_path / "ca.pem"
    ca_file.write_text("test", encoding="utf-8")
    token = tmp_path / "model-token"
    token.write_text("model-token", encoding="utf-8")
    other = tmp_path / "other-token"
    other.write_text("other-token", encoding="utf-8")

    class Response:
        status = 200

        def __enter__(self) -> Response:
            return self

        def __exit__(self, *_args: object) -> None:
            return None

    def opener(request: Any, **_kwargs: object) -> Response:
        if request.full_url.endswith("/readyz"):
            return Response()
        authorization = request.get_header("Authorization")
        if authorization is None:
            raise urllib.error.HTTPError("url", 401, "no", {}, None)
        if authorization.endswith("other-token"):
            raise urllib.error.HTTPError("url", 403, "no", {}, None)
        return Response()

    def resolver(*_args: object, **_kwargs: object) -> list[tuple[Any, ...]]:
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("10.40.2.15", 0))]

    class SecureSocket:
        def getpeername(self) -> tuple[str, int]:
            return ("10.40.2.15", 5671)

        def close(self) -> None:
            return None

    class Context:
        def wrap_socket(self, *_args: object, **_kwargs: object) -> SecureSocket:
            return SecureSocket()

    monkeypatch.setattr(checks.ssl, "create_default_context", lambda **_kwargs: Context())

    def connector(address: tuple[str, int], **_kwargs: object) -> SecureSocket:
        if address[0] == "169.254.169.254":
            raise OSError("blocked")
        return SecureSocket()

    environment = {
        "SITE_TEST_RUN": "t123abc",
        "SITE_PRIVATE_ENDPOINT_PREFIX": PRIVATE_PREFIX,
        "SITE_EXCHANGE_NAMESPACE": "bus.test",
        "SITE_REGISTRY": "registry.test",
        "SITE_REGISTRY_DATA_HOST": "registry-data.test",
        "SITE_MODEL_ENDPOINTS_REASONING": "https://reasoning.test/v1",
        "SITE_MODEL_ENDPOINTS_EMBEDDING": "https://embedding.test/v1",
        "TIER_A_CA_FILE": str(ca_file),
        "TIER_A_MODEL_TOKEN_FILE": str(token),
        "TIER_A_OTHER_TOKEN_FILE": str(other),
    }

    results, failed = checks.run_checks(
        environment,
        resolver=resolver,
        connector=connector,
        opener=opener,
        model_smoke=lambda child: child["MODEL_ENVIRONMENT"] == "tier-a",
    )
    assert failed == 0, results
    assert results[0]["check"] == "resolve-service-bus"
    assert results[3]["check"] == "metadata-blocked"
    assert results[4]["check"] == "ready-decision-service"
    assert results[-2]["check"] == "service-bus-private-tls"
    assert results[-1] == {"check": "model-roles", "outcome": "passed", "code": None}
    assert all(set(result) == {"check", "outcome", "code"} for result in results)
