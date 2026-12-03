from __future__ import annotations

import base64
import hashlib
import json
import subprocess
import xml.etree.ElementTree as ET
from datetime import UTC, datetime
from pathlib import Path

import pytest

from tests.infra.test_cloud_apps import _release_stub, _run_up
from tests.infra.test_cloud_zone import ROOT, fake_az

PARTNER_PATH = ROOT / "infra/cloud-zone/modules/partner-path.bicep"
PARTNER_POLICY = ROOT / "infra/cloud-zone/policies/partner-api.xml"
TEST_ISSUER_POLICY = ROOT / "infra/cloud-zone/policies/test-issuer.xml"


def _run_without_release(env: dict[str, str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["bash", str(ROOT / "scripts/azure-ops.d/cloud-zone-up.sh")],
        capture_output=True,
        check=False,
        text=True,
        env=env,
        cwd=ROOT,
    )


def test_generated_test_credentials_are_private_and_public_settings_are_valid(
    fake_az: tuple[dict[str, str], Path],
    tmp_path: Path,
) -> None:
    env, log = fake_az
    result = _run_without_release(env)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "partner-gateway-tls\twritten (" in result.stdout
    assert "partner-test-client-partner-017\twritten (" in result.stdout
    assert "partner-test-issuer\twritten (" in result.stdout
    assert "PRIVATE KEY" not in result.stdout
    assert "eyJ" not in result.stdout

    mode_capture = Path(env["AZ_FILE_MODE_CAPTURE"]).read_text(encoding="utf-8").splitlines()
    assert mode_capture == ["600", "600", "600"]
    directory = Path(Path(env["AZ_TEMP_DIR_CAPTURE"]).read_text(encoding="utf-8").strip())
    assert not directory.exists()

    parameters = json.loads(Path(env["AZ_PARAMETER_CAPTURE"]).read_text(encoding="utf-8"))
    settings = parameters["parameters"]
    issuer = settings["partnerIssuerKey"]["value"]
    canonical = json.dumps(
        {"e": issuer["e"], "kty": "RSA", "n": issuer["n"]}, separators=(",", ":")
    ).encode()
    expected_kid = base64.urlsafe_b64encode(hashlib.sha256(canonical).digest()).decode().rstrip("=")
    assert issuer["kid"] == expected_kid
    thumbprints = settings["partnerClientThumbprints"]["value"]
    assert list(thumbprints) == ["00000000-0000-4000-8000-000000000017"]
    assert len(thumbprints["00000000-0000-4000-8000-000000000017"]) == 40
    assert thumbprints["00000000-0000-4000-8000-000000000017"].isupper()
    assert settings["partnerGatewayDnsLabel"]["value"] == (
        f"cp{settings['generation']['value']}partner"
    )
    assert settings["partnerClientCa"]["value"]
    assert settings["partnerGatewayCertificate"]["value"].endswith("/version-1")

    secret_bodies = sorted(Path(env["AZ_SECRET_CAPTURE_DIR"]).glob("secret-*.json"))
    assert len(secret_bodies) == 3
    for path in secret_bodies:
        body = json.loads(path.read_text(encoding="utf-8"))
        properties = body["properties"]
        assert properties["attributes"]["exp"] > datetime.now(UTC).timestamp()
        assert properties["attributes"]["exp"] < datetime.now(UTC).timestamp() + 31 * 86400
    content_types = {
        json.loads(path.read_text(encoding="utf-8"))["properties"]["contentType"]
        for path in secret_bodies
    }
    assert content_types == {"application/x-pkcs12", "application/x-pem-file"}
    p12_bodies = [
        json.loads(path.read_text(encoding="utf-8"))["properties"]["value"]
        for path in secret_bodies
        if json.loads(path.read_text(encoding="utf-8"))["properties"]["contentType"]
        == "application/x-pkcs12"
    ]
    for index, value in enumerate(p12_bodies):
        archive = tmp_path / f"secret-{index}.p12"
        archive.write_bytes(base64.b64decode(value))
        checked = subprocess.run(
            ["openssl", "pkcs12", "-in", str(archive), "-noout", "-passin", "pass:"],
            capture_output=True,
            check=False,
            text=True,
        )
        assert checked.returncode == 0, checked.stderr

    az_arguments = log.read_text(encoding="utf-8")
    assert "az rest" not in az_arguments
    assert "PRIVATE KEY" not in az_arguments
    assert "eyJ" not in az_arguments


def test_partner_path_policies_and_modules_follow_the_required_order() -> None:
    source = PARTNER_PATH.read_text(encoding="utf-8")
    assert "if (deployPartnerPath)" in source
    assert "avm/res/network/application-gateway:0.10.0" in source
    assert "avm/res/api-management/service:0.16.0" in source
    assert "virtualNetworkType: 'External'" in source
    assert "publicNetworkAccess: apiManagementPublicNetworkAccess" in source
    assert "privateDnsZoneIds['privatelink.azure-api.net']" in source
    assert "Microsoft_DefaultRuleSet" in source
    assert "AppGwSslPolicy20220101S" in source
    assert "parseCidr(containerAppsSubnetPrefix)" in source

    xml = ET.parse(PARTNER_POLICY).getroot()
    inbound = xml.find("inbound")
    assert inbound is not None
    elements = [child.tag for child in inbound]
    assert elements == [
        "base",
        "validate-jwt",
        "choose",
        "set-header",
        "rate-limit-by-key",
        "quota-by-key",
        "validate-content",
    ]
    assert "Partner.partner-017" in ET.tostring(xml, encoding="unicode")
    test_issuer = ET.parse(TEST_ISSUER_POLICY).getroot()
    ip_filter = test_issuer.find("./inbound/ip-filter")
    assert ip_filter is not None
    assert ip_filter.find("address-range") is not None
    assert "partner-issuer-jwks" in ET.tostring(test_issuer, encoding="unicode")


def test_partner_call_and_all_direct_access_checks_pass(
    tmp_path: Path, fake_az: tuple[dict[str, str], Path]
) -> None:
    env, _ = fake_az
    _release_stub(tmp_path, env)
    result = _run_up(env, "123abcd-1")
    assert result.returncode == 0, result.stdout + result.stderr
    rows = {
        line.split("\t", maxsplit=1)[0]: line.split("\t", maxsplit=1)[1]
        for line in result.stdout.splitlines()
        if "\t" in line and line.split("\t", maxsplit=1)[0] in {
            "partner call",
            "no client certificate",
            "wrong certificate",
            "token of another partner",
            "direct API Management",
            "direct partner-exchange",
        }
    }
    assert rows == {
        "partner call": "passed",
        "no client certificate": "passed",
        "wrong certificate": "passed",
        "token of another partner": "passed",
        "direct API Management": "passed",
        "direct partner-exchange": "passed",
    }
    assert "eyJ" not in result.stdout
    assert "PRIVATE KEY" not in result.stdout


@pytest.mark.parametrize(
    ("failure", "row"),
    [
        ("partner call", "partner call"),
        ("no client certificate", "no client certificate"),
        ("wrong certificate", "wrong certificate"),
        ("token of another partner", "token of another partner"),
        ("direct API Management", "direct API Management"),
        ("direct partner-exchange", "direct partner-exchange"),
    ],
)
def test_partner_path_checks_fail_closed(
    tmp_path: Path,
    fake_az: tuple[dict[str, str], Path],
    failure: str,
    row: str,
) -> None:
    env, _ = fake_az
    _release_stub(tmp_path, env)
    env["CURL_FAIL"] = failure
    result = _run_up(env, "123abcd-1")
    assert result.returncode == 1
    assert f"{row}\tfailed" in result.stdout
    assert "PRIVATE KEY" not in result.stdout
    assert "eyJ" not in result.stdout
