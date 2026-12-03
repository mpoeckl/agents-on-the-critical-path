from __future__ import annotations

import http.server
import importlib
import inspect
import io
import socket
import ssl
import threading
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

import pytest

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


def test_service_token_checks_send_post_and_require_exact_statuses() -> None:
    class Response:
        def __init__(self, status: int) -> None:
            self.status = status

        def __enter__(self) -> Response:
            return self

        def __exit__(self, *_args: object) -> None:
            return None

    scenarios = (
        ("no-token", None, 401),
        ("wrong-audience", "other-audience-token", 401),
        ("outside-matrix", "decision-service-token", 403),
    )
    context = ssl.create_default_context()

    for scenario, token, status in scenarios:

        def open_request(
            request: Any,
            *,
            timeout: float,
            context: ssl.SSLContext,
            expected_token: str | None = token,
            expected_status: int = status,
        ) -> Response:
            assert request.full_url == (
                "https://decision-service.decision-service.svc:8443/internal/v1/runs"
            )
            assert request.method == "POST"
            assert request.data == b"{}"
            assert request.get_header("Content-type") == "application/json"
            authorization = request.get_header("Authorization")
            assert authorization == ("Bearer " + expected_token if expected_token else None)
            assert timeout == 10
            assert context is not None
            return Response(expected_status)

        assert checks.check_service_token(
            "decision-service",
            scenario,
            token,
            context,
            opener=open_request,
        ) == (True, None)


@pytest.mark.parametrize(
    ("scenario", "token", "status", "expected"),
    [
        ("outside-matrix", "service-token", 200, (False, "status-200")),
        ("outside-matrix", "service-token", 401, (False, "status-401")),
        ("wrong-audience", "other-token", 403, (False, "status-403")),
    ],
)
def test_service_token_checks_reject_unexpected_statuses(
    scenario: str,
    token: str,
    status: int,
    expected: tuple[bool, str],
) -> None:
    def open_request(*_args: object, **_kwargs: object) -> Any:
        raise urllib.error.HTTPError("url", status, "response body", {}, None)

    assert (
        checks.check_service_token(
            "decision-service",
            scenario,
            token,
            ssl.create_default_context(),
            opener=open_request,
        )
        == expected
    )


def test_service_token_checks_handle_connection_and_missing_token() -> None:
    def connection_error(*_args: object, **_kwargs: object) -> Any:
        raise urllib.error.URLError("response body")

    context = ssl.create_default_context()
    assert checks.check_service_token(
        "decision-service",
        "outside-matrix",
        "service-token",
        context,
        opener=connection_error,
    ) == (False, "no-response")
    assert checks.check_service_token(
        "decision-service",
        "outside-matrix",
        None,
        context,
        opener=connection_error,
    ) == (False, "token-unavailable")


def test_tier_a_output_does_not_include_tokens_or_response_bodies(
    capsys: pytest.CaptureFixture[str],
    monkeypatch: Any,
) -> None:
    token = "service-token-not-for-output"  # noqa: S105
    response_body = "response-body-not-for-output"

    def rejected(*_args: object, **_kwargs: object) -> None:
        raise urllib.error.HTTPError(
            "url",
            403,
            "rejected",
            {},
            io.BytesIO(response_body.encode()),
        )

    passed, code = checks.check_service_token(
        "decision-service",
        "wrong-audience",
        token,
        ssl.create_default_context(),
        opener=rejected,
    )
    monkeypatch.syspath_prepend(str(Path(__file__).parents[1]))
    tier_a_main = importlib.import_module("tier_a.__main__")
    monkeypatch.setattr(
        tier_a_main,
        "run_checks",
        lambda _environment: (
            [
                {
                    "check": "token-decision-service-wrong-audience",
                    "outcome": "passed" if passed else "failed",
                    "code": code,
                }
            ],
            int(not passed),
        ),
    )
    monkeypatch.setenv("SITE_TEST_RUN", "t123abc")

    assert tier_a_main.main() == 1
    output = capsys.readouterr().out
    assert token not in output
    assert response_body not in output
    assert '"code":"status-403"' in output


def test_checks_report_a_redirect_instead_of_following_it() -> None:
    class Redirect(http.server.BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802
            self.send_response(307)
            self.send_header("Location", "/elsewhere")
            self.end_headers()

        def log_message(self, *_args: object) -> None:
            return None

    server = http.server.HTTPServer(("127.0.0.1", 0), Redirect)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        url = f"http://127.0.0.1:{server.server_port}/readyz"
        with pytest.raises(urllib.error.HTTPError) as raised:
            checks._open_without_redirects(
                urllib.request.Request(url),  # noqa: S310
                timeout=5,
                context=ssl.create_default_context(),
            )
        assert raised.value.code == 307
        raised.value.close()
    finally:
        server.shutdown()
        server.server_close()
    defaults = inspect.signature(checks.run_checks).parameters
    assert defaults["opener"].default is checks._open_without_redirects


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
    service_token_dir = tmp_path / "service-tokens"
    for service in checks.SERVICE_TOKEN_ROUTES:
        token_file = service_token_dir / service / "token"
        token_file.parent.mkdir(parents=True, exist_ok=True)
        token_file.write_text(f"{service}-token", encoding="utf-8")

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
        service = next(
            (
                service
                for service, route in checks.SERVICE_TOKEN_ROUTES.items()
                if route in request.full_url
            ),
            None,
        )
        if service is not None:
            assert request.method == "POST"
            assert request.data == b"{}"
            assert request.get_header("Content-type") == "application/json"
            if not authorization or authorization.split()[-1] == "other-token":
                raise urllib.error.HTTPError("url", 401, "no", {}, None)
            assert authorization == "Bearer " + service + "-token"
            raise urllib.error.HTTPError("url", 403, "no", {}, None)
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
        "TIER_A_SERVICE_TOKEN_DIR": str(service_token_dir),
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
    assert [result["check"] for result in results[10:19]] == [
        f"token-{service}-{scenario}"
        for service in checks.SERVICE_TOKEN_ROUTES
        for scenario in ("no-token", "wrong-audience", "outside-matrix")
    ]
    assert results[-2]["check"] == "service-bus-private-tls"
    assert results[-1] == {"check": "model-roles", "outcome": "passed", "code": None}
    assert all(set(result) == {"check", "outcome", "code"} for result in results)
