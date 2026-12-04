import base64
import hashlib
import hmac
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import jwt
import pytest
from critical_path.core.errors import ContentFreeError
from critical_path.security.user_tokens import (
    FileJwksKeySource,
    TenantJwksKeySource,
    UserTokenClaims,
    UserTokenValidator,
)
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

ISSUER = "https://login.example.test/tenant/v2.0"
AUDIENCE = "api://critical-path"
KEY_ID = "test-key"


class StaticKeySource:
    def __init__(self, keys: dict[str, Any]) -> None:
        self.keys = keys

    def get_key(self, key_id: str) -> Any:
        return self.keys.get(key_id)


@pytest.fixture
def key_pair() -> tuple[Any, Any]:
    private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    return private_key, private_key.public_key()


def make_token(
    private_key: Any,
    *,
    audience: str = AUDIENCE,
    issuer: str = ISSUER,
    exp: datetime | None = None,
    nbf: datetime | None = None,
) -> str:
    now = datetime.now(UTC)
    return jwt.encode(
        {
            "iss": issuer,
            "aud": audience,
            "exp": int((exp or now + timedelta(minutes=5)).timestamp()),
            "nbf": int((nbf or now - timedelta(seconds=1)).timestamp()),
            "oid": "object-123",
            "roles": ["Approver", "Reader"],
            "department": ["unit-a", "unit-b"],
        },
        private_key,
        algorithm="RS256",
        headers={"kid": KEY_ID},
    )


def validator(public_key: Any) -> UserTokenValidator:
    return UserTokenValidator(
        issuer=ISSUER,
        audience=AUDIENCE,
        key_source=StaticKeySource({KEY_ID: public_key}),
        claims=UserTokenClaims(scope_attributes={"organisational_units": "department"}),
    )


def test_valid_token_returns_identity_roles_and_scope_attributes(key_pair: tuple[Any, Any]) -> None:
    private_key, public_key = key_pair

    identity = validator(public_key).validate(make_token(private_key))

    assert identity.object_id == "object-123"
    assert identity.app_roles == {"Approver", "Reader"}
    assert identity.scope_attributes == {"organisational_units": ("unit-a", "unit-b")}
    assert identity.expires_at is not None and identity.expires_at > datetime.now(UTC)


def test_tenant_keys_are_fetched_and_cached(key_pair: tuple[Any, Any]) -> None:
    private_key, public_key = key_pair
    jwk = json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(public_key))
    jwk.update({"kid": KEY_ID, "use": "sig", "alg": "RS256"})
    requests = 0

    def respond(request: httpx.Request) -> httpx.Response:
        nonlocal requests
        requests += 1
        return httpx.Response(200, json={"keys": [jwk]})

    key_source = TenantJwksKeySource(
        "tenant-id",
        client=httpx.Client(transport=httpx.MockTransport(respond)),
    )
    token_validator = UserTokenValidator(
        issuer=ISSUER,
        audience=AUDIENCE,
        key_source=key_source,
    )
    token = make_token(private_key)

    assert token_validator.validate(token).object_id == "object-123"
    assert token_validator.validate(token).object_id == "object-123"
    assert requests == 1


@pytest.mark.parametrize(
    "invalid_claim",
    [
        "expired",
        "not-yet-valid",
        "audience",
        "issuer",
    ],
)
def test_invalid_time_audience_and_issuer_are_refused(
    key_pair: tuple[Any, Any],
    invalid_claim: str,
) -> None:
    private_key, public_key = key_pair
    now = datetime.now(UTC)
    token_kwargs: dict[str, Any] = {
        "expired": {"exp": now - timedelta(minutes=1)},
        "not-yet-valid": {"nbf": now + timedelta(minutes=2)},
        "audience": {"audience": "api://another-api"},
        "issuer": {"issuer": "https://another-issuer.test"},
    }[invalid_claim]

    with pytest.raises(ContentFreeError) as error:
        token = make_token(private_key, **token_kwargs)
        validator(public_key).validate(token)

    assert error.value.code == "authentication-failed"
    assert token not in str(error.value)
    assert token not in repr(error.value)


def test_wrong_signature_and_unknown_key_are_refused(key_pair: tuple[Any, Any]) -> None:
    private_key, public_key = key_pair
    other_private = rsa.generate_private_key(public_exponent=65537, key_size=2048)

    with pytest.raises(ContentFreeError):
        validator(public_key).validate(make_token(other_private))
    with pytest.raises(ContentFreeError):
        UserTokenValidator(
            issuer=ISSUER,
            audience=AUDIENCE,
            key_source=StaticKeySource({}),
        ).validate(make_token(private_key))


def test_file_keys_refresh_and_fail_closed(tmp_path: Path, key_pair: tuple[Any, Any]) -> None:
    private_key, public_key = key_pair
    path = tmp_path / "jwks.json"
    source = FileJwksKeySource(path, refresh_seconds=0.01)
    token_validator = UserTokenValidator(issuer=ISSUER, audience=AUDIENCE, key_source=source)
    token = make_token(private_key)
    with pytest.raises(ContentFreeError, match="authentication-failed"):
        token_validator.validate(token)

    jwk = json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(public_key))
    jwk.update({"kid": KEY_ID, "use": "sig", "alg": "RS256"})
    path.write_text(json.dumps({"keys": [jwk]}))
    assert token_validator.validate(token).object_id == "object-123"
    assert source.get_key("unknown") is None

    for data in (
        "not json",
        "[" * 2000 + "]" * 2000,
        json.dumps({"keys": [{**jwk, "kty": "oct"}]}),
    ):
        path.write_text(data)
        with pytest.raises(ContentFreeError, match="authentication-failed"):
            token_validator.validate(token)

    path.write_text(json.dumps({"keys": [jwk]}))
    public_der = public_key.public_bytes(
        serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo
    )

    def encode_part(value: bytes) -> bytes:
        return base64.urlsafe_b64encode(value).rstrip(b"=")

    header = encode_part(json.dumps({"alg": "HS256", "kid": KEY_ID}).encode())
    payload = encode_part(
        json.dumps(
            {"iss": ISSUER, "aud": AUDIENCE, "oid": "object-123", "exp": 9999999999, "nbf": 0}
        ).encode()
    )
    message = header + b"." + payload
    forged = (
        message + b"." + encode_part(hmac.digest(public_der, message, hashlib.sha256))
    ).decode()
    with pytest.raises(ContentFreeError, match="authentication-failed"):
        token_validator.validate(forged)
    path.unlink()
    assert source.get_key(KEY_ID) is None


def test_file_unknown_key_refresh_interval(
    tmp_path: Path, key_pair: tuple[Any, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    _, public_key = key_pair
    path = tmp_path / "jwks.json"
    jwk = json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(public_key))
    jwk["kid"] = KEY_ID
    path.write_text(json.dumps({"keys": [jwk]}))
    clock = 100.0
    monkeypatch.setattr("critical_path.security.user_tokens.time.monotonic", lambda: clock)
    original = Path.read_text
    reads = 0

    def read_text(self: Path, *args: Any, **kwargs: Any) -> str:
        nonlocal reads
        reads += 1
        return original(self, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", read_text)
    source = FileJwksKeySource(path, refresh_seconds=10)
    assert source.get_key(KEY_ID) is not None
    assert source.get_key("unknown") is None
    assert reads == 1
    clock += 10
    assert source.get_key("unknown") is None
    assert reads == 2


@pytest.mark.parametrize("changes", [{"use": "enc"}, {"alg": "HS256"}, {"kid": ""}, {"n": None}])
def test_file_rejects_unsuitable_keys(
    tmp_path: Path, key_pair: tuple[Any, Any], changes: dict[str, Any]
) -> None:
    private_key, public_key = key_pair
    jwk = json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(public_key))
    jwk.update({"kid": KEY_ID, **changes})
    path = tmp_path / "jwks.json"
    path.write_text(json.dumps({"keys": [jwk]}))
    source = FileJwksKeySource(path)
    assert source.get_key(KEY_ID) is None
    with pytest.raises(ContentFreeError, match="authentication-failed"):
        UserTokenValidator(issuer=ISSUER, audience=AUDIENCE, key_source=source).validate(
            make_token(private_key)
        )
