"""Test user key selection under sections 9.2 and 12.5."""

import json
from pathlib import Path
from unittest.mock import Mock

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.hazmat.primitives.serialization import (
    Encoding,
    NoEncryption,
    PrivateFormat,
)
from decision_service import app
from fastapi.testclient import TestClient

from tests.tier_a.user_tokens import AUDIENCE, ISSUER, mint_user_token


@pytest.mark.parametrize("environment", [None, "development", "production", "pre-production"])
def test_file_keys_refused_outside_tier_a(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, environment: str | None
) -> None:
    monkeypatch.setenv("USER_TOKEN_JWKS_FILE", "sensitive-path")
    monkeypatch.delenv("ENTRA_TENANT_ID", raising=False)
    if environment is None:
        monkeypatch.delenv("DEPLOYMENT_ENVIRONMENT", raising=False)
    else:
        monkeypatch.setenv("DEPLOYMENT_ENVIRONMENT", environment)
    with pytest.raises(ValueError, match="USER_TOKEN_JWKS_FILE"):
        app.create()
    assert caplog.messages == [
        "Configuration load failed: step=run-keys error=ValueError",
        "Invalid USER_TOKEN_JWKS_FILE configuration",
    ]


def test_file_keys_refused_with_tenant(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setenv("DEPLOYMENT_ENVIRONMENT", "tier-a")
    monkeypatch.setenv("USER_TOKEN_JWKS_FILE", "sensitive-path")
    monkeypatch.setenv("ENTRA_TENANT_ID", "tenant")
    with pytest.raises(ValueError, match="USER_TOKEN_JWKS_FILE"):
        app.create()
    assert caplog.messages == [
        "Configuration load failed: step=run-keys error=ValueError",
        "Invalid USER_TOKEN_JWKS_FILE configuration",
    ]


def test_file_key_authentication(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    path = tmp_path / "jwks.json"
    monkeypatch.setenv("DEPLOYMENT_ENVIRONMENT", "tier-a")
    monkeypatch.setenv("USER_TOKEN_JWKS_FILE", str(path))
    monkeypatch.setenv("USER_TOKEN_ISSUER", ISSUER)
    monkeypatch.setenv("USER_TOKEN_AUDIENCE", AUDIENCE)
    monkeypatch.delenv("ENTRA_TENANT_ID", raising=False)
    monkeypatch.delenv("DATABASE_CONNECTION_STRING", raising=False)
    monkeypatch.setattr(app.mssql_python, "connect", Mock())
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)

    def request(signing_key: rsa.RSAPrivateKey) -> str:
        (tmp_path / "private.pem").write_bytes(
            signing_key.private_bytes(Encoding.PEM, PrivateFormat.PKCS8, NoEncryption())
        )
        (tmp_path / "kid").write_text("test")
        token = mint_user_token(
            tmp_path, subject="person", roles=["HelloApprover"], unit="unit", clearance="DC1"
        )
        return (
            TestClient(application)
            .get("/api/v1/decision-types", headers={"Authorization": "Bearer " + token})
            .text
        )

    application = app.create()
    assert "authentication-failed" in request(key)
    jwk = json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(key.public_key()))
    jwk["kid"] = "test"
    path.write_text(json.dumps({"keys": [jwk]}))
    assert "authentication-failed" not in request(key)
    assert "authentication-failed" in request(
        rsa.generate_private_key(public_exponent=65537, key_size=2048)
    )
