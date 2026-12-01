"""Tests for projected in-cluster credentials and TokenReview."""

import ssl
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import jwt
import pytest
from critical_path.core.errors import ContentFreeError
from critical_path.security.in_cluster import (
    ProjectedTokenAuth,
    create_service_token_validator,
    projected_token,
)


def test_projected_token_is_read_for_each_request(tmp_path: Path) -> None:
    token = tmp_path / "token"
    token.write_text("first\n", encoding="utf-8")
    seen: list[str] = []

    def handle(request: httpx.Request) -> httpx.Response:
        seen.append(request.headers["authorization"])
        return httpx.Response(200)

    with httpx.Client(
        transport=httpx.MockTransport(handle), auth=ProjectedTokenAuth(token)
    ) as client:
        client.get("https://example.test")
        token.write_text("second", encoding="utf-8")
        client.get("https://example.test")
    assert seen == ["Bearer " + "first", "Bearer " + "second"]
    token.write_text("bad token", encoding="utf-8")
    with pytest.raises(ContentFreeError):
        projected_token(token)


def test_validator_uses_cluster_address_and_rotating_api_token(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    token = tmp_path / "token"
    token.write_text("first", encoding="utf-8")
    monkeypatch.setenv("KUBERNETES_SERVICE_HOST", "127.0.0.1")
    monkeypatch.setenv("KUBERNETES_SERVICE_PORT", "443")
    seen: list[tuple[str, str]] = []

    def review(request: httpx.Request) -> httpx.Response:
        seen.append((str(request.url), request.headers["authorization"]))
        return httpx.Response(
            200,
            json={
                "status": {
                    "authenticated": True,
                    "audiences": ["connector"],
                    "user": {"username": "system:serviceaccount:local:decision"},
                }
            },
        )

    ca_path = ssl.get_default_verify_paths().cafile
    assert ca_path is not None
    validator = create_service_token_validator(
        audience="connector",
        service_account_units={"system:serviceaccount:local:decision": "decision-service"},
        token_path=token,
        ca_path=ca_path,
        transport=httpx.MockTransport(review),
    )
    expiry = datetime.now(UTC) + timedelta(minutes=10)
    first = jwt.encode({"exp": expiry, "jti": "one"}, "", algorithm="none")
    second = jwt.encode({"exp": expiry, "jti": "two"}, "", algorithm="none")
    assert validator.validate(first).unit == "decision-service"
    token.write_text("second", encoding="utf-8")
    assert validator.validate(second).unit == "decision-service"
    assert seen == [
        ("https://127.0.0.1/apis/authentication.k8s.io/v1/tokenreviews", "Bearer " + "first"),
        ("https://127.0.0.1/apis/authentication.k8s.io/v1/tokenreviews", "Bearer " + "second"),
    ]
