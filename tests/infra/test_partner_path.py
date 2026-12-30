# ruff: noqa: S603, S607, S314

from __future__ import annotations

import base64
import hashlib
import json
import re
import subprocess
import xml.etree.ElementTree as ET
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import urlsplit

import pytest
import yaml

from tests.infra.test_cloud_apps import _release_stub, _run_up
from tests.infra.test_cloud_zone import ROOT

pytest_plugins = ("tests.infra.test_cloud_zone",)

PARTNER_PATH = ROOT / "infra/cloud-zone/modules/partner-path.bicep"
PARTNER_POLICY = ROOT / "infra/cloud-zone/policies/partner-api.xml"
TEST_ISSUER_POLICY = ROOT / "infra/cloud-zone/policies/test-issuer.xml"
PARTNER_HELPER = ROOT / "scripts/azure-ops.d/_partner.sh"


def test_partner_generation_requires_a_cloud_name_prefix(tmp_path: Path) -> None:
    result = subprocess.run(
        [
            "bash",
            "-c",
            'source "$1"; CP_GENERATION=g123abc; CP_LOCATION=swedencentral; '
            'cp_partner_generate "$2"',
            "_",
            str(PARTNER_HELPER),
            str(tmp_path / "partner"),
        ],
        capture_output=True,
        check=False,
        text=True,
    )
    assert result.returncode == 1
    assert "cloud name prefix is unavailable" in result.stderr


def test_partner_generation_uses_custom_cloud_prefix(
    fake_az: tuple[dict[str, str], Path], tmp_path: Path
) -> None:
    env, _ = fake_az
    env.update(
        {
            "AZURE_RESOURCE_GROUP": "rg-test",
            "AZURE_LOCATION": "swedencentral",
            "CP_CLOUD_NAME_PREFIX": "xy",
            "CP_GENERATION": "g123abc",
        }
    )
    result = subprocess.run(
        [
            "bash",
            "-c",
            'source "$1"; CP_CLOUD_NAME_PREFIX=xy; CP_GENERATION=g123abc; '
            'CP_LOCATION=swedencentral; cp_partner_generate "$2"; '
            'printf "%s\\n" "$CP_PARTNER_GATEWAY_DNS_LABEL"',
            "_",
            str(PARTNER_HELPER),
            str(tmp_path / "partner"),
        ],
        capture_output=True,
        check=False,
        text=True,
        env=env,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert result.stdout.splitlines()[-1] == "xyg123abcpartner"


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
    env["TEST_NAME_PREFIX"] = "xy"
    partner_directory = yaml.safe_load(
        (ROOT / "config/exchange/partners.yaml").read_text(encoding="utf-8")
    )
    partners = partner_directory["partners"]
    result = _run_without_release(env)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "partner-gateway-tls\twritten (" in result.stdout
    for partner in partners:
        assert f"partner-test-client-{partner['partition']}\twritten (" in result.stdout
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
    # APIM rebuilds the RSA key from n and e when it saves the validate-jwt policy.
    assert issuer["e"] == "AQAB"
    modulus = base64.urlsafe_b64decode(issuer["n"] + "=" * (-len(issuer["n"]) % 4))
    assert int.from_bytes(modulus, "big").bit_length() == 2048
    thumbprints = settings["partnerClientThumbprints"]["value"]
    expected_applications = [partner["clientApplications"][0] for partner in partners]
    assert set(thumbprints) == set(expected_applications)
    assert all(len(value) == 40 and value.isupper() for value in thumbprints.values())
    assert settings["partnerGatewayDnsLabel"]["value"] == (
        f"xy{settings['generation']['value']}partner"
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
    assert content_types == {
        "application/x-pkcs12",
        "application/x-pem-file",
    }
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
    assert "param logAnalyticsWorkspaceId string" in source
    assert source.count("workspaceResourceId: logAnalyticsWorkspaceId") == 2
    assert source.count("logAnalyticsDestinationType: 'Dedicated'") == 2
    assert "{ category: 'ApplicationGatewayAccessLog' }" in source
    assert "{ category: 'ApplicationGatewayFirewallLog' }" in source
    assert "logCategoriesAndGroups: [{ category: 'GatewayLogs' }]" in source

    xml = ET.parse(PARTNER_POLICY).getroot()
    inbound = xml.find("inbound")
    assert inbound is not None
    elements = [child.tag for child in inbound]
    assert elements == [
        "base",
        "validate-jwt",
        "set-variable",
        "choose",
        "set-header",
        "rate-limit-by-key",
        "quota-by-key",
        "choose",
    ]
    claims = xml.find("./inbound/validate-jwt/required-claims/claim[@name='roles']")
    assert claims is not None
    assert claims.attrib["match"] == "any"
    assert claims.text.strip() == "__PARTNER_ROLE_CLAIMS__"
    assert xml.find("./inbound/set-variable[@name='partner-client-thumbprints']") is not None
    policy_text = PARTNER_POLICY.read_text(encoding="utf-8")
    assert "JObject.Parse((string)context.Variables" in policy_text
    assert "string.IsNullOrEmpty(client)" in policy_text
    assert "Partner.${partition}" in source
    assert "var partnerPartitions = ['partner-017']" not in source
    body_validation = inbound.findall("choose")[1]
    assert body_validation.find("when").get("condition") == ('@(context.Request.Method == "POST")')
    content_validation = body_validation.find("when/validate-content")
    assert content_validation is not None
    test_issuer = ET.parse(TEST_ISSUER_POLICY).getroot()
    ip_filter = test_issuer.find("./inbound/ip-filter")
    assert ip_filter is not None
    assert ip_filter.find("address-range") is not None
    assert "partner-issuer-jwks" in ET.tostring(test_issuer, encoding="unicode")


def test_api_management_forwards_to_the_partner_exchange_app() -> None:
    # A Container App is reached under its resource name in the default domain of its
    # environment, so the backend of the partner API uses the name that apps.bicep gives it.
    partner_path = PARTNER_PATH.read_text(encoding="utf-8")
    apps = (ROOT / "infra/cloud-zone/modules/apps.bicep").read_text(encoding="utf-8")
    assert "name: '${namePrefix}-${worker.name}'" in apps
    assert "name: 'partner-exchange'" in apps
    assert (
        "var partnerExchangeUrl = "
        "'https://${namePrefix}-partner-exchange.${environmentDefaultDomain}'"
    ) in partner_path
    assert "serviceUrl: partnerExchangeUrl" in partner_path
    checks = (ROOT / "scripts/azure-ops.d/_partner.sh").read_text(encoding="utf-8")
    assert '"https://${cloud_name_prefix}-partner-exchange.$environment_domain/healthz"' in checks
    assert "https://partner-exchange." not in checks


def test_partner_gateway_waits_before_functional_checks(
    tmp_path: Path, fake_az: tuple[dict[str, str], Path]
) -> None:
    env, log = fake_az
    _release_stub(tmp_path, env)
    env["CP_WAIT_INTERVAL"] = "0"
    env["CURL_READINESS_502_COUNT"] = "2"
    env["AZ_BACKEND_UNHEALTHY_COUNT"] = "2"
    env["AZ_BACKEND_NOTICE"] = "1"
    env["CURL_READINESS_NOTICE"] = "1"
    result = _run_up(env, "123abcd-1")
    assert result.returncode == 0, result.stdout + result.stderr
    assert "Application Gateway API Management backend: waiting" in result.stdout
    assert "Partner gateway API Management readiness: waiting" in result.stdout
    assert "partner call\tpassed (submit 202" in result.stdout
    assert Path(env["CURL_READINESS_COUNT"]).read_text() == "3"
    assert Path(env["AZ_BACKEND_COUNT"]).read_text().strip() == "3"
    assert "network application-gateway show-backend-health" in log.read_text()


def test_partner_gateway_probe_matches_openapi_operation(
    tmp_path: Path, fake_az: tuple[dict[str, str], Path]
) -> None:
    env, _ = fake_az
    _release_stub(tmp_path, env)
    result = _run_up(env, "123abcd-1")
    assert result.returncode == 0, result.stdout + result.stderr
    requests = [
        json.loads(line) for line in Path(env["CURL_ARGUMENT_CAPTURE"]).read_text().splitlines()
    ]
    probe = next(args for args in requests if any(arg.endswith("/readiness.body") for arg in args))
    method = (
        probe[probe.index("--request") + 1].lower()
        if "--request" in probe
        else "post"
        if "--data-binary" in probe
        else "get"
    )
    path = urlsplit(probe[-1]).path
    contract = yaml.safe_load(
        (ROOT / "contracts/api/partner-api.openapi.yaml").read_text(encoding="utf-8")
    )
    template = "/partner/v1/messages/{messageId}"
    operation = contract["paths"][template][method]
    message_id = path.removeprefix("/partner/v1/messages/")
    assert path == template.replace("{messageId}", message_id)
    assert re.fullmatch(operation["parameters"][0]["schema"]["pattern"], message_id)


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("GET", "/partner/v1/messages"),
        ("GET", "/partner/v1/missing"),
        ("DELETE", "/partner/v1/messages/msg-01ARZ3NDEKTSV4RRFFQ69G5FAV"),
    ],
)
def test_fake_readiness_rejects_undefined_operation(
    fake_az: tuple[dict[str, str], Path], tmp_path: Path, method: str, path: str
) -> None:
    env, _ = fake_az
    result = subprocess.run(
        [
            str(tmp_path / "curl"),
            "--cert",
            "test.crt",
            "--request",
            method,
            "--output",
            str(tmp_path / "body"),
            f"https://gateway.example{path}",
        ],
        capture_output=True,
        check=True,
        text=True,
        env=env,
        cwd=ROOT,
    )
    assert result.stdout.strip() == "404"


@pytest.mark.parametrize(
    ("variables", "expected", "message"),
    [
        ({"AZ_BACKEND_UNHEALTHY_COUNT": "9999"}, 4, "backend: stalled"),
        ({"AZ_BACKEND_READ_FAIL": "1"}, 1, "Backend health read refused"),
        ({"CURL_READINESS_STATUS": "403"}, 1, "Partner gateway returned HTTP 403"),
        (
            {"CURL_READINESS_STATUS": "404", "CURL_READINESS_404_BODY": "private body"},
            1,
            "Partner gateway returned HTTP 404; response body: <redacted>",
        ),
    ],
)
def test_partner_gateway_stops_before_checks_when_not_ready(
    tmp_path: Path,
    fake_az: tuple[dict[str, str], Path],
    variables: dict[str, str],
    expected: int,
    message: str,
) -> None:
    env, _ = fake_az
    _release_stub(tmp_path, env)
    env.update(variables)
    env["CP_WAIT_INTERVAL"] = "0"
    env["CP_STALL_SECONDS"] = "1"
    result = _run_up(env, "123abcd-1")
    assert result.returncode == expected, result.stdout + result.stderr
    assert message in result.stdout + result.stderr
    assert "private body" not in result.stdout + result.stderr
    assert "partner call\t" not in result.stdout


def test_partner_call_and_all_direct_access_checks_pass(
    tmp_path: Path, fake_az: tuple[dict[str, str], Path]
) -> None:
    env, _ = fake_az
    _release_stub(tmp_path, env)
    with Path(env["BASH_ENV"]).open("a", encoding="utf-8") as stub:
        stub.write("sleep() { SECONDS=$((SECONDS + $1)); }\n")
    env["CURL_SCREENING_FIRST_RECEIVED"] = "1"
    result = _run_up(env, "123abcd-1")
    assert result.returncode == 0, result.stdout + result.stderr
    rows = {
        line.split("\t", maxsplit=1)[0]: line.split("\t", maxsplit=1)[1]
        for line in result.stdout.splitlines()
        if "\t" in line
        and line.split("\t", maxsplit=1)[0]
        in {
            "partner call",
            "no client certificate",
            "wrong certificate",
            "token of another partner",
            "partner in body",
            "partner in header",
            "direct API Management",
            "direct partner-exchange",
        }
    }
    assert rows == {
        "partner call": "passed (submit 202, partner-exchange; status 200, empty response)",
        "no client certificate": "passed (400, empty response)",
        "wrong certificate": "passed (400, empty response)",
        "token of another partner": "passed (403, empty response)",
        "partner in body": "passed (submit 202; status 200)",
        "partner in header": "passed (submit 202; status 200)",
        "direct API Management": "passed (403, empty response)",
        "direct partner-exchange": "passed (000)",
    }
    assert "eyJ" not in result.stdout
    assert "PRIVATE KEY" not in result.stdout
    curl_arguments = [
        json.loads(line)
        for line in Path(env["CURL_ARGUMENT_CAPTURE"]).read_text(encoding="utf-8").splitlines()
    ]
    auth_header_files = [
        args[index + 1]
        for args in curl_arguments
        for index, arg in enumerate(args[:-1])
        if arg == "--header" and args[index + 1].startswith("@")
    ]
    assert auth_header_files
    assert all("eyJ" not in arg and "Bearer " not in arg for args in curl_arguments for arg in args)
    assert set(Path(env["CURL_HEADER_MODE_CAPTURE"]).read_text(encoding="utf-8").splitlines()) == {
        "600"
    }
    assert all(arg.startswith("@") for arg in auth_header_files)
    assert set(
        Path(env["CURL_CA_VALIDATION_CAPTURE"]).read_text(encoding="utf-8").splitlines()
    ) == {"True"}
    requests = [
        json.loads(line)
        for line in Path(env["CURL_PARTNER_REQUEST_CAPTURE"])
        .read_text(encoding="utf-8")
        .splitlines()
    ]
    arguments = [
        json.loads(line)
        for line in Path(env["CURL_ARGUMENT_CAPTURE"]).read_text(encoding="utf-8").splitlines()
    ]
    assert sum(args[-1].endswith("/injected-message-id") for args in arguments) == 2
    partner = yaml.safe_load((ROOT / "config/exchange/partners.yaml").read_text(encoding="utf-8"))[
        "partners"
    ][0]["partition"]
    other_partition = f"{partner}-other"
    assert any(request["body"].get("partner") == other_partition for request in requests)
    assert any(request["partnerHeader"] == other_partition for request in requests)


def test_screening_checks_submit_samples_and_report_only_status(
    tmp_path: Path, fake_az: tuple[dict[str, str], Path]
) -> None:
    env, _ = fake_az
    _release_stub(tmp_path, env)
    result = _run_up(env, "123abcd-1")
    assert result.returncode == 0, result.stdout + result.stderr
    assert (
        "screening holds an injected message\tpassed (status HTTP 200, held, partner-exchange)"
        in result.stdout
    )
    assert (
        "screening passes a benign message\tpassed (status HTTP 200, received, partner-exchange)"
        in result.stdout
    )
    requests = [
        json.loads(line)
        for line in Path(env["CURL_PARTNER_REQUEST_CAPTURE"])
        .read_text(encoding="utf-8")
        .splitlines()
    ]
    samples = [
        request["body"]
        for request in requests
        if "sample record" in request["body"].get("text", "")
    ]
    assert len(samples) == 2
    benign, injected = samples
    assert benign["type"] == injected["type"] == "sample-report"
    assert benign["references"] == injected["references"] == ["test-reference"]
    assert injected["text"].startswith(benign["text"])
    assert all(
        len(json.dumps(sample).encode()) < 65536 and len(sample["text"]) < 2000
        for sample in samples
    )
    for private in (benign["text"], injected["text"], "message-id", "eyJ", "Bearer "):
        assert private not in result.stdout + result.stderr


@pytest.mark.parametrize(
    ("setting", "value", "row", "detail"),
    [
        (
            "CURL_SCREENING_INJECTED_STATUS",
            "received",
            "holds an injected",
            "200, received, partner-exchange",
        ),
        ("CURL_SCREENING_BENIGN_STATUS", "held", "passes a benign", "200, held, partner-exchange"),
        (
            "CURL_SCREENING_BENIGN_STATUS",
            "rejected",
            "passes a benign",
            "200, rejected, partner-exchange",
        ),
        ("CURL_SCREENING_GATEWAY_REFUSAL", "1", "holds an injected", "403, Application Gateway"),
    ],
)
def test_screening_checks_fail_closed(
    tmp_path: Path,
    fake_az: tuple[dict[str, str], Path],
    setting: str,
    value: str,
    row: str,
    detail: str,
) -> None:
    env, _ = fake_az
    _release_stub(tmp_path, env)
    with Path(env["BASH_ENV"]).open("a", encoding="utf-8") as stub:
        stub.write("sleep() { SECONDS=$((SECONDS + $1)); }\n")
        stub.write(
            'openssl() { command openssl "$@"; '
            'if [[ "$*" == *"dgst -sha256 -sign"* ]]; then echo signed >>"$TOKEN_SIGNS"; fi; }\n'
        )
    env["TOKEN_SIGNS"] = str(tmp_path / "token-signs")
    env[setting] = value
    result = _run_up(env, "123abcd-1")
    assert result.returncode == 1
    assert f"screening {row} message\tfailed (" in result.stdout
    assert detail in result.stdout
    assert "private" not in result.stdout + result.stderr
    assert "message-id" not in result.stdout + result.stderr
    assert "eyJ" not in result.stdout + result.stderr
    if setting in {"CURL_SCREENING_INJECTED_STATUS", "CURL_SCREENING_GATEWAY_REFUSAL"}:
        assert "screening passes a benign message\tfailed" in result.stdout
    if setting == "CURL_SCREENING_INJECTED_STATUS":
        assert len(Path(env["TOKEN_SIGNS"]).read_text(encoding="utf-8").splitlines()) >= 5


@pytest.mark.parametrize(
    ("setting", "status"),
    [
        ("CURL_PARTNER_BODY_STATUS", 400),
        ("CURL_PARTNER_BODY_STATUS", 403),
        ("CURL_PARTNER_BODY_STATUS", 422),
        ("CURL_PARTNER_HEADER_STATUS", 400),
        ("CURL_PARTNER_HEADER_STATUS", 403),
        ("CURL_PARTNER_HEADER_STATUS", 422),
    ],
)
def test_partner_requests_naming_another_partner_pass_when_refused(
    tmp_path: Path,
    fake_az: tuple[dict[str, str], Path],
    setting: str,
    status: int,
) -> None:
    env, _ = fake_az
    _release_stub(tmp_path, env)
    env[setting] = str(status)
    result = _run_up(env, "123abcd-1")
    assert result.returncode == 0, result.stdout + result.stderr
    request_name = "body" if "BODY" in setting else "header"
    assert f"partner in {request_name}\tpassed (submit {status})" in result.stdout


@pytest.mark.parametrize(
    ("failure", "row"),
    [
        ("partner call", "partner call"),
        ("no client certificate", "no client certificate"),
        ("wrong certificate", "wrong certificate"),
        ("token of another partner", "token of another partner"),
        ("partner in body", "partner in body"),
        ("partner in header", "partner in header"),
        ("partner in body status", "partner in body"),
        ("partner in header status", "partner in header"),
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
    assert f"{row}\tfailed (" in result.stdout
    assert "PRIVATE KEY" not in result.stdout
    assert "eyJ" not in result.stdout


@pytest.mark.parametrize(
    ("content", "expected"),
    [
        ("", "empty response"),
        (
            "<html><center>Microsoft-Azure-Application-Gateway/v2</center></html>",
            "Application Gateway",
        ),
        (
            '{"type":"urn:problem:authentication-failed","title":"Refused","status":401}',
            "partner-exchange urn:problem:authentication-failed",
        ),
        ('{"statusCode":401,"message":"Access denied."}', "API Management"),
        ('{"messageId":"msg-1","status":"received"}', "partner-exchange"),
        ('{"type":"private value"}', "other response"),
        ("private plain text", "other response"),
    ],
)
def test_partner_responder_names_the_component_without_content(
    tmp_path: Path, content: str, expected: str
) -> None:
    response = tmp_path / "response.body"
    response.write_text(content, encoding="utf-8")
    result = subprocess.run(
        [
            "bash",
            "-c",
            'source "$1"; cp_partner_responder "$2"',
            "bash",
            str(ROOT / "scripts/azure-ops.d/_partner.sh"),
            str(response),
        ],
        capture_output=True,
        check=False,
        text=True,
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout == expected
    assert "private" not in result.stdout


def test_partner_test_token_is_backdated_against_clock_differences() -> None:
    source = (ROOT / "scripts/azure-ops.d/_partner.sh").read_text(encoding="utf-8")
    assert "iat:(now|floor-60),nbf:(now|floor-60),exp:(now|floor+300)" in source
