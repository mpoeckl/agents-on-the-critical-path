from datetime import UTC, datetime, timedelta
from typing import Any

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa

from critical_path.core.errors import ContentFreeError
from critical_path.security.user_tokens import (
    UserTokenClaims,
    UserTokenValidator,
)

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


@pytest.mark.parametrize(
    "token_kwargs",
    [
        {"exp": datetime.now(UTC) - timedelta(minutes=1)},
        {"nbf": datetime.now(UTC) + timedelta(minutes=1)},
        {"audience": "api://another-api"},
        {"issuer": "https://another-issuer.test"},
    ],
)
def test_invalid_time_audience_and_issuer_are_refused(
    key_pair: tuple[Any, Any],
    token_kwargs: dict[str, Any],
) -> None:
    private_key, public_key = key_pair

    with pytest.raises(ContentFreeError) as error:
        validator(public_key).validate(make_token(private_key, **token_kwargs))

    assert error.value.code == "authentication-failed"


def test_wrong_signature_and_unknown_key_are_refused(key_pair: tuple[Any, Any]) -> None:
    private_key, public_key = key_pair
    other_private, other_public = rsa.generate_private_key(
        public_exponent=65537,
        key_size=2048,
    ), None
    other_public = other_private.public_key()

    with pytest.raises(ContentFreeError):
        validator(public_key).validate(make_token(other_private))
    with pytest.raises(ContentFreeError):
        UserTokenValidator(
            issuer=ISSUER,
            audience=AUDIENCE,
            key_source=StaticKeySource({}),
        ).validate(make_token(private_key))
    assert other_public is not None
