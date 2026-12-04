"""Test user key selection under sections 9.2 and 12.5."""

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import Mock

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from decision_service import app
from fastapi.testclient import TestClient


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
    assert caplog.messages == ["Invalid USER_TOKEN_JWKS_FILE configuration"]


def test_file_keys_refused_with_tenant(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setenv("DEPLOYMENT_ENVIRONMENT", "tier-a")
    monkeypatch.setenv("USER_TOKEN_JWKS_FILE", "sensitive-path")
    monkeypatch.setenv("ENTRA_TENANT_ID", "tenant")
    with pytest.raises(ValueError, match="USER_TOKEN_JWKS_FILE"):
        app.create()
    assert caplog.messages == ["Invalid USER_TOKEN_JWKS_FILE configuration"]


def test_file_key_authentication(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    path = tmp_path / "jwks.json"
    monkeypatch.setenv("DEPLOYMENT_ENVIRONMENT", "tier-a")
    monkeypatch.setenv("USER_TOKEN_JWKS_FILE", str(path))
    monkeypatch.setenv("USER_TOKEN_ISSUER", "issuer")
    monkeypatch.setenv("USER_TOKEN_AUDIENCE", "audience")
    monkeypatch.delenv("ENTRA_TENANT_ID", raising=False)
    monkeypatch.delenv("DATABASE_CONNECTION_STRING", raising=False)
    monkeypatch.setattr(app.mssql_python, "connect", Mock())
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    claims = {
        "iss": "issuer",
        "aud": "audience",
        "oid": "person",
        "roles": ["HelloApprover"],
        "unit": "unit",
        "clearance": "DC1",
        "restrictions": [],
        "exp": datetime.now(UTC) + timedelta(minutes=5),
        "nbf": datetime.now(UTC),
    }

    def request(signing_key: rsa.RSAPrivateKey) -> str:
        token = jwt.encode(claims, signing_key, algorithm="RS256", headers={"kid": "test"})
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
