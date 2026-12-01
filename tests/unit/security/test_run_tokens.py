from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path

import jwt
import pytest
from critical_path.core.errors import ContentFreeError
from critical_path.core.ids import IdPrefix, new_id
from critical_path.security.labels import DC2
from critical_path.security.run_tokens import (
    LocalRunTokenKeys,
    PublicRunTokenKeys,
    RunTokenClaims,
    issue,
    verify,
)
from critical_path.security.scope import AccessScope
from cryptography.hazmat.primitives import serialization

NOW = datetime(2026, 1, 1, tzinfo=UTC)


@pytest.fixture
def keys() -> LocalRunTokenKeys:
    return LocalRunTokenKeys.generate("test-environment", "key-1")


@pytest.fixture
def claims() -> RunTokenClaims:
    return RunTokenClaims(
        new_id(IdPrefix.RUN),
        new_id(IdPrefix.CASE),
        "hello-decision@1",
        "workflow@1",
        "agent@1",
        AccessScope(frozenset({"unit-a"}), DC2, frozenset({"restricted"})),
    )


def test_round_trip_and_renewal(keys: LocalRunTokenKeys, claims: RunTokenClaims) -> None:
    first = issue(claims, keys, now=NOW)
    renewed = issue(claims, keys, now=NOW + timedelta(minutes=11))
    assert first != renewed
    assert verify(first, keys, now=NOW) == claims
    assert verify(renewed, keys, now=NOW + timedelta(minutes=11)) == claims
    rules_only = replace(claims, agent=None)
    assert verify(issue(rules_only, keys, now=NOW), keys, now=NOW) == rules_only
    with pytest.raises(ContentFreeError):
        verify(first, keys, now=NOW + timedelta(minutes=10))


def test_environment_and_keys_are_bound(keys: LocalRunTokenKeys, claims: RunTokenClaims) -> None:
    token = issue(claims, keys, now=NOW)
    _, private = keys.signing_key()
    foreign_env = LocalRunTokenKeys("other-environment", "key-1", private)
    foreign_key = LocalRunTokenKeys.generate("test-environment", "key-1")
    for other in (foreign_env, foreign_key):
        with pytest.raises(ContentFreeError):
            verify(token, other, now=NOW)


def test_changed_unsigned_and_hs256_tokens_refused(
    keys: LocalRunTokenKeys, claims: RunTokenClaims
) -> None:
    token = issue(claims, keys, now=NOW)
    header, payload, signature = token.split(".")
    altered = ".".join((header, payload[:-1] + ("A" if payload[-1] != "A" else "B"), signature))
    untrusted = jwt.decode(token, options={"verify_signature": False})
    for candidate in (
        altered,
        jwt.encode(untrusted, "x" * 32, algorithm="HS256", headers={"kid": "key-1"}),
        jwt.encode(untrusted, "", algorithm="none", headers={"kid": "key-1"}),
    ):
        with pytest.raises(ContentFreeError) as error:
            verify(candidate, keys, now=NOW)
        assert error.value.code == "authentication-failed"
        assert candidate not in str(error.value)


def test_malformed_claims_and_lifetimes_refused(
    keys: LocalRunTokenKeys, claims: RunTokenClaims
) -> None:
    with pytest.raises(ContentFreeError):
        issue(replace(claims, run_id="invalid"), keys, now=NOW)
    with pytest.raises(ContentFreeError):
        issue(claims, keys, lifetime=timedelta(minutes=11), now=NOW)
    token = issue(claims, keys, now=NOW + timedelta(seconds=31))
    with pytest.raises(ContentFreeError):
        verify(token, keys, now=NOW)


@pytest.mark.parametrize("field", ["iat", "nbf"])
@pytest.mark.parametrize(
    ("leeway", "offset", "accepted"),
    [(0, 0, True), (0, 1, False), (30, 30, True), (30, 31, False), (60, 60, True), (60, 61, False)],
)
def test_leeway_boundaries(
    keys: LocalRunTokenKeys,
    claims: RunTokenClaims,
    field: str,
    leeway: int,
    offset: int,
    accepted: bool,
) -> None:
    payload = jwt.decode(issue(claims, keys, now=NOW), options={"verify_signature": False})
    payload[field] = int(NOW.timestamp()) + offset
    if field == "iat":
        payload["nbf"] = payload["iat"]
    _, private = keys.signing_key()
    token = jwt.encode(payload, private, algorithm="EdDSA", headers={"kid": "key-1"})
    if accepted:
        assert verify(token, keys, now=NOW, leeway=leeway) == claims
    else:
        with pytest.raises(ContentFreeError, match="authentication-failed"):
            verify(token, keys, now=NOW, leeway=leeway)


def test_default_leeway_and_strict_expiry(keys: LocalRunTokenKeys, claims: RunTokenClaims) -> None:
    token = issue(claims, keys, now=NOW + timedelta(seconds=30))
    assert verify(token, keys, now=NOW) == claims
    with pytest.raises(ContentFreeError):
        verify(token, keys, now=NOW - timedelta(seconds=1))
    with pytest.raises(ContentFreeError):
        verify(token, keys, now=NOW + timedelta(seconds=630), leeway=60)


@pytest.mark.parametrize("leeway", [-1, 61, True, 1.5, "30", None])
def test_invalid_leeway_refused(
    keys: LocalRunTokenKeys, claims: RunTokenClaims, leeway: object
) -> None:
    token = issue(claims, keys, now=NOW)
    with pytest.raises(ContentFreeError, match="authentication-failed"):
        verify(token, keys, now=NOW, leeway=leeway)  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("scope", {"unit": ["unit-a"], "clearance": "DC5", "restrictions": []}),
        ("runId", "not-a-run-id"),
        ("exp", True),
        ("jti", "not-a-uuid"),
    ],
)
def test_signed_malformed_payload_is_refused(
    keys: LocalRunTokenKeys, claims: RunTokenClaims, field: str, value: object
) -> None:
    payload = jwt.decode(issue(claims, keys, now=NOW), options={"verify_signature": False})
    payload[field] = value
    _, private = keys.signing_key()
    token = jwt.encode(payload, private, algorithm="EdDSA", headers={"kid": "key-1"})
    with pytest.raises(ContentFreeError):
        verify(token, keys, now=NOW)


def test_load_pem(
    keys: LocalRunTokenKeys, claims: RunTokenClaims, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, private = keys.signing_key()
    encoded = private.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    )
    monkeypatch.setattr(Path, "read_bytes", lambda self: encoded)
    loaded = LocalRunTokenKeys.from_pem("test-environment", "key-1", "caller.pem")
    assert verify(issue(claims, loaded, now=NOW), keys, now=NOW) == claims


def test_public_key_verifies_but_cannot_sign(
    keys: LocalRunTokenKeys, claims: RunTokenClaims, tmp_path: Path
) -> None:
    _, private = keys.signing_key()
    path = tmp_path / "public.pem"
    path.write_bytes(
        private.public_key().public_bytes(
            serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo
        )
    )
    public = PublicRunTokenKeys.from_pem("test-environment", "key-1", path)
    assert verify(issue(claims, keys, now=NOW), public, now=NOW) == claims
    with pytest.raises(ValueError):
        public.signing_key()
