"""Test Tier A test identity tokens under section 12.5."""

import json
from pathlib import Path
from uuid import UUID

import jwt
import pytest
from critical_path.security.user_tokens import (
    FileJwksKeySource,
    UserTokenClaims,
    UserTokenValidator,
)
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

from tests.tier_a.user_tokens import (
    AUDIENCE,
    ISSUER,
    main,
    mint_user_token,
    new_subject,
)


def test_minted_token_validates_with_scope(tmp_path: Path) -> None:
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    (tmp_path / "private.pem").write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    (tmp_path / "kid").write_text("site-key")
    jwk = json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(key.public_key()))
    jwk.update({"kid": "site-key", "use": "sig", "alg": "RS256"})
    (tmp_path / "jwks.json").write_text(json.dumps({"keys": [jwk]}))
    subject = new_subject()
    assert str(UUID(subject)) == subject
    assert subject != new_subject()
    token = mint_user_token(
        tmp_path,
        subject=subject,
        roles=["HelloApprover"],
        unit="unit-a",
        clearance="DC1",
        restrictions=["restricted"],
    )
    validator = UserTokenValidator(
        issuer=ISSUER,
        audience=AUDIENCE,
        key_source=FileJwksKeySource(tmp_path / "jwks.json"),
        claims=UserTokenClaims(
            scope_attributes={
                "unit": "unit",
                "clearance": "clearance",
                "restrictions": "restrictions",
            }
        ),
    )
    identity = validator.validate(token)
    assert identity.object_id == subject
    assert identity.app_roles == {"HelloApprover"}
    assert identity.scope_attributes == {
        "unit": "unit-a",
        "clearance": "DC1",
        "restrictions": ("restricted",),
    }


@pytest.mark.parametrize(
    "overrides",
    [{"lifetime_seconds": 301}, {"lifetime_seconds": 0}, {"roles": []}, {"clearance": "DC5"}],
)
def test_invalid_token_settings_are_refused(tmp_path: Path, overrides: dict[str, object]) -> None:
    options = {"subject": "person", "roles": ["HelloApprover"], "unit": "a", "clearance": "DC1"}
    options.update(overrides)
    with pytest.raises(ValueError):
        mint_user_token(tmp_path, **options)  # type: ignore[arg-type]


def test_missing_key_fails_without_output(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    with pytest.raises(OSError):
        mint_user_token(
            tmp_path, subject="person", roles=["HelloApprover"], unit="a", clearance="DC1"
        )
    assert capsys.readouterr() == ("", "")


def test_cli_writes_a_private_token_without_printing_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    (tmp_path / "private.pem").write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    (tmp_path / "kid").write_text("site-key")
    output = tmp_path / "token"
    monkeypatch.setenv("TIER_A_USER_TOKEN_KEY_DIR", str(tmp_path))

    assert (
        main(
            [
                "--role",
                "HelloCommitter",
                "--unit",
                "sample",
                "--clearance",
                "DC1",
                "--out",
                str(output),
            ]
        )
        == 0
    )
    assert output.stat().st_mode & 0o777 == 0o400
    assert output.read_text(encoding="ascii").count(".") == 2
    assert capsys.readouterr() == ("", "")


def test_cli_mints_security_operations_role(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    (tmp_path / "private.pem").write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    (tmp_path / "kid").write_text("site-key")
    output = tmp_path / "token"
    monkeypatch.setenv("TIER_A_USER_TOKEN_KEY_DIR", str(tmp_path))

    assert (
        main(
            [
                "--role",
                "SecurityOperations",
                "--unit",
                "sample",
                "--clearance",
                "DC2",
                "--out",
                str(output),
            ]
        )
        == 0
    )
    claims = jwt.decode(
        output.read_text(encoding="ascii").strip(),
        key.public_key(),
        algorithms=["RS256"],
        audience=AUDIENCE,
        issuer=ISSUER,
    )
    assert claims["roles"] == ["SecurityOperations"]
    assert capsys.readouterr() == ("", "")


@pytest.mark.parametrize("role", ["Reader", "Use-case owner", "Security operations", ""])
def test_cli_refuses_other_roles(
    role: str, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    output = tmp_path / "token"
    assert (
        main(
            [
                "--role",
                role,
                "--unit",
                "sample",
                "--clearance",
                "DC2",
                "--out",
                str(output),
            ]
        )
        == 1
    )
    assert not output.exists()
    assert capsys.readouterr().out == ""


@pytest.mark.parametrize("role", ["UseCaseOwner", "RecordsManager"])
def test_cli_mints_incident_drill_roles(
    role: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    (tmp_path / "private.pem").write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    (tmp_path / "kid").write_text("site-key")
    output = tmp_path / "token"
    monkeypatch.setenv("TIER_A_USER_TOKEN_KEY_DIR", str(tmp_path))

    assert (
        main(
            [
                "--role",
                role,
                "--unit",
                "sample",
                "--clearance",
                "DC2",
                "--out",
                str(output),
            ]
        )
        == 0
    )
    claims = jwt.decode(
        output.read_text(encoding="ascii").strip(),
        key.public_key(),
        algorithms=["RS256"],
        audience=AUDIENCE,
        issuer=ISSUER,
    )
    assert claims["roles"] == [role]


def test_cli_refuses_existing_token_path_without_overwriting(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    (tmp_path / "token").write_text("existing")
    monkeypatch.setenv("TIER_A_USER_TOKEN_KEY_DIR", str(tmp_path))

    assert (
        main(
            [
                "--role",
                "HelloCommitter",
                "--unit",
                "sample",
                "--clearance",
                "DC1",
                "--out",
                str(tmp_path / "token"),
            ]
        )
        == 1
    )
    assert (tmp_path / "token").read_text() == "existing"
    assert "existing" not in capsys.readouterr().out
