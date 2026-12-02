"""Tests for local service TLS under sections 9.2 and 13.2."""

import datetime
import socket
import ssl
import threading
from pathlib import Path

import pytest
import uvicorn
from critical_path.service import serve
from critical_path.service.serving import _CertificateReloader
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID


def _write_certificate(certificate: Path, key_file: Path, name: str) -> None:
    key = ec.generate_private_key(ec.SECP256R1())
    subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, name)])
    now = datetime.datetime.now(datetime.UTC)
    cert = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(subject)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(minutes=1))
        .not_valid_after(now + datetime.timedelta(days=1))
        .sign(key, hashes.SHA256())
    )
    certificate.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    key_file.write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )


def _peer_certificate(context: ssl.SSLContext) -> bytes:
    client, server = socket.socketpair()
    errors: list[Exception] = []

    def accept() -> None:
        try:
            with context.wrap_socket(server, server_side=True):
                pass
        except Exception as exc:
            errors.append(exc)

    thread = threading.Thread(target=accept)
    thread.start()
    client_context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    client_context.minimum_version = ssl.TLSVersion.TLSv1_2
    client_context.check_hostname = False
    client_context.verify_mode = ssl.CERT_NONE
    with client_context.wrap_socket(client, server_hostname="localhost") as connection:
        result = connection.getpeercert(binary_form=True)
    thread.join()
    assert not errors
    assert result is not None
    return result


def test_plain_http(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("TLS_CERTIFICATE_FILE", raising=False)
    monkeypatch.delenv("TLS_KEY_FILE", raising=False)
    monkeypatch.setenv("PORT", "8080")
    calls: list[dict[str, object]] = []
    monkeypatch.setattr(uvicorn, "run", lambda app, **kwargs: calls.append(kwargs))
    serve("module:app", factory=True)
    assert calls == [
        {"factory": True, "host": "0.0.0.0", "port": 8080, "access_log": False}  # noqa: S104
    ]


@pytest.mark.parametrize("setting", ["TLS_CERTIFICATE_FILE", "TLS_KEY_FILE"])
def test_incomplete_pair_refused(monkeypatch: pytest.MonkeyPatch, setting: str) -> None:
    monkeypatch.delenv("TLS_CERTIFICATE_FILE", raising=False)
    monkeypatch.delenv("TLS_KEY_FILE", raising=False)
    monkeypatch.setenv(setting, "private-canary")
    with pytest.raises(ValueError, match="^tls-configuration-invalid$"):
        serve("module:app")


def test_application_error_is_not_a_tls_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cert, key = tmp_path / "tls.crt", tmp_path / "tls.key"
    _write_certificate(cert, key, "test")
    monkeypatch.setenv("TLS_CERTIFICATE_FILE", str(cert))
    monkeypatch.setenv("TLS_KEY_FILE", str(key))

    def factory() -> None:
        raise OSError("application-error")

    with pytest.raises(OSError, match="^application-error$"):
        serve(factory, factory=True)


def test_tls_context_and_reload(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cert, key = tmp_path / "tls.crt", tmp_path / "tls.key"
    _write_certificate(cert, key, "first")
    monkeypatch.setenv("TLS_CERTIFICATE_FILE", str(cert))
    monkeypatch.setenv("TLS_KEY_FILE", str(key))
    monkeypatch.setenv("PORT", "8443")
    observed: list[uvicorn.Config] = []

    def run(server: uvicorn.Server) -> None:
        observed.append(server.config)
        assert server.config.ssl is not None
        assert server.config.ssl.minimum_version == ssl.TLSVersion.TLSv1_2
        before = _peer_certificate(server.config.ssl)
        reloader = _CertificateReloader(server.config.ssl, str(cert), str(key))
        _write_certificate(cert, key, "second")
        reloader.reload_if_changed()
        after = _peer_certificate(server.config.ssl)
        assert before != after
        assert (
            x509.load_der_x509_certificate(after)
            .subject.get_attributes_for_oid(NameOID.COMMON_NAME)[0]
            .value
            == "second"
        )
        key.write_text("invalid", encoding="utf-8")
        reloader.reload_if_changed()
        assert _peer_certificate(server.config.ssl) == after

    monkeypatch.setattr(uvicorn.Server, "run", run)
    serve("fastapi:FastAPI", factory=True)
    assert observed[0].host == "0.0.0.0"  # noqa: S104
    assert observed[0].port == 8443
    assert not observed[0].access_log
