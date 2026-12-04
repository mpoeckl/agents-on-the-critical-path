# ruff: noqa: S603, S607

from __future__ import annotations

import base64
import json
import os
import subprocess
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.hazmat.primitives.serialization import pkcs12
from cryptography.x509.oid import NameOID

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "scripts/tier-a/partner_message.sh"
PARTNER_TOOLS = ROOT / "scripts/azure-ops.d/_partner.sh"
APPLICATION = "00000000-0000-0000-0000-000000000001"


def _certificate(key: Any, name: str) -> bytes:
    subject = issuer = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, name)])
    return (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(issuer)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(datetime.now(UTC))
        .not_valid_after(datetime.now(UTC) + timedelta(days=2))
        .add_extension(
            x509.SubjectAlternativeName([x509.DNSName("gateway.test.example")]),
            critical=False,
        )
        .sign(key, hashes.SHA256())
        .public_bytes(serialization.Encoding.PEM)
    )


def _secret_material() -> dict[str, str]:
    issuer = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    client_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    gateway_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    client_cert = x509.load_pem_x509_certificate(_certificate(client_key, "partner-client"))
    gateway_cert = x509.load_pem_x509_certificate(_certificate(gateway_key, "gateway.test.example"))
    issuer_pem = issuer.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    ).decode()
    client_p12 = pkcs12.serialize_key_and_certificates(
        b"client",
        client_key,
        client_cert,
        None,
        serialization.NoEncryption(),
    )
    gateway_p12 = pkcs12.serialize_key_and_certificates(
        b"gateway",
        gateway_key,
        gateway_cert,
        None,
        serialization.NoEncryption(),
    )
    return {
        "partner-test-issuer": issuer_pem,
        "partner-test-client-partner-a": base64.b64encode(client_p12).decode(),
        "partner-gateway-tls": base64.b64encode(gateway_p12).decode(),
    }


def _fake_curl(directory: Path) -> Path:
    script = directory / "curl"
    script.write_text(
        """#!/usr/bin/env python3
import json
import os
import sys
from pathlib import Path

args = sys.argv[1:]
url = next(value for value in args if value.startswith(("http://", "https://")))
Path(os.environ["CURL_LOG"]).open("a").write(url + "\\n")
option = "-o" if "-o" in args else "--output"
output = Path(args[args.index(option) + 1])
if "169.254.169.254" in url:
    payload = {"access_token": "private-vault-token"}
    status = ""
elif ".vault.azure.net/" in url:
    name = url.split("/secrets/", 1)[1].split("?", 1)[0]
    payload = {"value": json.loads(os.environ["PARTNER_SECRETS"])[name]}
    status = ""
elif url.endswith("/partner/v1/messages"):
    payload = {"messageId": "msg-test-123"}
    status = "202"
else:
    payload = {"messageId": "msg-test-123", "status": "received"}
    status = os.environ.get("PARTNER_STATUS_CODE", "200")
output.write_text(json.dumps(payload), encoding="utf-8")
if status:
    print(status, end="")
""",
        encoding="utf-8",
    )
    script.chmod(0o755)
    return script


def _run(
    tmp_path: Path,
    secrets: dict[str, str],
    body: str,
    *,
    status_code: str = "200",
) -> subprocess.CompletedProcess[str]:
    binary = tmp_path / "bin"
    binary.mkdir()
    _fake_curl(binary)
    encoded = base64.b64encode(body.encode()).decode()
    environment = os.environ | {
        "PATH": f"{binary}:{os.environ['PATH']}",
        "PARTNER_SECRETS": json.dumps(secrets),
        "PARTNER_STATUS_CODE": status_code,
        "CURL_LOG": str(tmp_path / "curl.log"),
        "TMPDIR": str(tmp_path),
    }
    return subprocess.run(
        [
            "bash",
            str(SCRIPT),
            "kv-test",
            "gateway.test.example",
            "partner-a",
            APPLICATION,
            "https://issuer.example/partners",
            "api://critical-path/partner",
            encoded,
        ],
        capture_output=True,
        check=False,
        text=True,
        env=environment,
        cwd=ROOT,
        timeout=30,
    )


def test_partner_message_reads_secrets_and_submits_only_safe_result(
    tmp_path: Path,
) -> None:
    body = json.dumps(
        {
            "type": "sample-report",
            "references": ["sample-record:R-17"],
            "text": "Please update the sample record.",
        }
    )
    secrets = _secret_material()

    result = _run(tmp_path, secrets, body)

    assert result.returncode == 0, result.stderr
    response = json.loads(result.stdout)
    assert response == {
        "httpStatus": 202,
        "messageId": "msg-test-123",
        "status": "received",
    }
    assert all(value not in result.stdout for value in secrets.values())
    assert "sample-record:R-17" not in result.stdout
    assert not list(tmp_path.glob("tmp*"))


def test_partner_message_refuses_bad_arguments_before_network_access(
    tmp_path: Path,
) -> None:
    binary = tmp_path / "bin"
    binary.mkdir()
    curl = binary / "curl"
    curl.write_text("#!/bin/sh\nexit 99\n", encoding="utf-8")
    curl.chmod(0o755)

    result = subprocess.run(
        ["bash", str(SCRIPT), "not-a-vault", "gateway.test.example"],
        capture_output=True,
        check=False,
        text=True,
        env=os.environ | {"PATH": f"{binary}:{os.environ['PATH']}"},
        cwd=ROOT,
    )
    assert result.returncode == 2
    assert json.loads(result.stdout)["status"] == "arguments"


def test_partner_message_does_not_resubmit_when_status_readback_is_unavailable(
    tmp_path: Path,
) -> None:
    result = _run(
        tmp_path,
        _secret_material(),
        json.dumps({"type": "sample-report", "references": ["sample-record:R-17"]}),
        status_code="503",
    )

    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout) == {
        "httpStatus": 202,
        "messageId": "msg-test-123",
        "status": "unavailable",
    }
    urls = Path(tmp_path / "curl.log").read_text(encoding="utf-8").splitlines()
    assert sum(url.endswith("/partner/v1/messages") for url in urls) == 1
    assert sum("/partner/v1/messages/msg-test-123" in url for url in urls) == 1


def test_partner_sample_can_replace_reference_without_changing_default(
    tmp_path: Path,
) -> None:
    body = tmp_path / "sample.json"
    replacement = "sample-record:R-17"
    script = f"source {str(PARTNER_TOOLS)!r}; cp_partner_sample {str(body)!r} {replacement!r}"
    subprocess.run(["bash", "-c", script], check=True, cwd=ROOT)
    assert json.loads(body.read_text())["references"] == [replacement]

    subprocess.run(
        ["bash", "-c", f"source {str(PARTNER_TOOLS)!r}; cp_partner_sample {str(body)!r}"],
        check=True,
        cwd=ROOT,
    )
    assert json.loads(body.read_text())["references"] == ["test-reference"]
