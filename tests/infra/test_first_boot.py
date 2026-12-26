from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml  # type: ignore[import-untyped]

ROOT = Path(__file__).resolve().parents[2]
SOURCE = ROOT / "infra/sites/cloud/first-boot"
SETTINGS = {
    "SITE_RUN": "r123abc",
    "SITE_CLUSTER_NAME": "arc-example-r123abc",
    "SITE_RESOURCE_GROUP": "test-group",
    "SITE_LOCATION": "westeurope",
    "SITE_SUBSCRIPTION_ID": "11111111-1111-1111-1111-111111111111",
    "SITE_TENANT_ID": "22222222-2222-2222-2222-222222222222",
    "SITE_REGISTRY": "registry.azurecr.io",
    "SITE_REGISTRY_TOKEN": "site-pull",
    "SITE_KEY_VAULT_NAME": "example-vault",
    "SITE_REGISTRY_SECRET": "registry-pull-password",
    "SITE_IDENTITY_MODE": "workload-identity",
    "SITE_EXCHANGE_CERTIFICATE_SECRET": "",
    "SITE_NODE_LABELS": "critical-path/system=true,critical-path/app=true",
    "SITE_SQL_ENDPOINT": "sql.local-data.svc.cluster.local,1433",
    "SITE_SQL_ADMIN_SECRET": "",
    "SITE_EXCHANGE_NAMESPACE": "exchange.servicebus.windows.net",
    "SITE_PRIVATE_ENDPOINT_PREFIX": "10.40.0.0/24",
    "SITE_GATEWAY_CLIENT_ID": "",
    "SITE_GATEWAY_TENANT_ID": "",
    "SITE_NODE_ROLE": "server",
    "SITE_SERVER_ADDRESS": "10.44.0.4",
    "SITE_NODE_COUNT": "1",
    "SITE_NODE_SUBNET_PREFIX": "10.44.0.0/24",
    "SITE_NODE_POOL_LABELS": "",
    "SITE_NODE_POOL_TAINTS": "",
    "SITE_JOIN_SECRET": "site-r123abc-join",
    "SITE_EGRESS_PROXY": "",
    "SITE_EGRESS_NO_PROXY": "",
}
NODE_VALUES = {
    "__K3S_ROLE__": "server",
    "__K3S_SERVER_ADDRESS__": "10.44.0.4",
    "__K3S_EXPECTED_NODES__": "1",
    "__K3S_NODE_SUBNET_PREFIX__": "10.44.0.0/24",
    "__K3S_NODE_LABELS__": "",
    "__K3S_NODE_TAINTS__": "",
    "__K3S_TOKEN_SECRET__": "site-r123abc-join",
    "__SITE_EGRESS_PROXY__": "",
    "__SITE_EGRESS_NO_PROXY__": "",
}
NODE_NAMES = {
    "__K3S_ROLE__": "SITE_NODE_ROLE",
    "__K3S_SERVER_ADDRESS__": "SITE_SERVER_ADDRESS",
    "__K3S_EXPECTED_NODES__": "SITE_NODE_COUNT",
    "__K3S_NODE_SUBNET_PREFIX__": "SITE_NODE_SUBNET_PREFIX",
    "__K3S_NODE_LABELS__": "SITE_NODE_POOL_LABELS",
    "__K3S_NODE_TAINTS__": "SITE_NODE_POOL_TAINTS",
    "__K3S_TOKEN_SECRET__": "SITE_JOIN_SECRET",
    "__SITE_EGRESS_PROXY__": "SITE_EGRESS_PROXY",
    "__SITE_EGRESS_NO_PROXY__": "SITE_EGRESS_NO_PROXY",
}


@pytest.fixture
def renderer(tmp_path: Path) -> Path:
    for name in ("render.sh", "cloud-init.yaml"):
        shutil.copy(SOURCE / name, tmp_path / name)
    for name in ("first-boot.sh", "site-secrets.sh"):
        script = "#!/bin/bash\n"
        if name == "first-boot.sh":
            script += "# BEGIN SERVER ONLY\nserver-only\n# END SERVER ONLY\n"
            script += "# BEGIN SERVER TOOLS\nserver-tools\n# END SERVER TOOLS\n"
        (tmp_path / name).write_text(script + f"# {name}\n", encoding="utf-8")
    return tmp_path / "render.sh"


def render(renderer: Path, settings: dict[str, str]) -> subprocess.CompletedProcess[str]:
    environment = {key: value for key, value in os.environ.items() if not key.startswith("SITE_")}
    return subprocess.run(  # noqa: S603
        ["/bin/bash", str(renderer)], env=environment | settings, text=True, capture_output=True
    )


def node_document(document: str, values: dict[str, str] | None = None) -> str:
    for marker, value in (NODE_VALUES | (values or {})).items():
        assert document.count(marker) == 1
        document = document.replace(
            f"{NODE_NAMES[marker]}='{NODE_VALUES[marker]}' # {marker}",
            f"{NODE_NAMES[marker]}='{value}'",
        )
    return document


@pytest.mark.parametrize("name", SETTINGS)
def test_missing_setting_is_refused_without_document(renderer: Path, name: str) -> None:
    settings = SETTINGS.copy()
    del settings[name]
    result = render(renderer, settings)
    assert result.returncode != 0
    assert not result.stdout
    assert result.stderr == f"first-boot: invalid {name}\n"


def test_first_boot_wait_limits_are_centralised() -> None:
    source = (SOURCE / "first-boot.sh").read_text(encoding="utf-8")
    assert "readonly FIRST_BOOT_WAIT_SECONDS=600" in source
    assert "readonly FIRST_BOOT_CRD_WAIT_SECONDS=120" in source
    assert source.count("SECONDS + FIRST_BOOT_WAIT_SECONDS") == 6
    assert '--timeout="${FIRST_BOOT_CRD_WAIT_SECONDS}s"' in source
    assert "SECONDS + 600" not in source
    assert "--timeout=120s" not in source


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("SITE_RUN", "invalid"),
        ("SITE_CLUSTER_NAME", "bad/name"),
        ("SITE_CLUSTER_NAME", "bad-"),
        ("SITE_RESOURCE_GROUP", "bad/group"),
        ("SITE_LOCATION", "west europe"),
        ("SITE_SUBSCRIPTION_ID", "invalid"),
        ("SITE_TENANT_ID", "invalid"),
        ("SITE_REGISTRY", "https://registry.azurecr.io"),
        ("SITE_REGISTRY_TOKEN", "bad token"),
        ("SITE_KEY_VAULT_NAME", "bad/name"),
        ("SITE_KEY_VAULT_NAME", "bad--vault"),
        ("SITE_REGISTRY_SECRET", "bad/name"),
        ("SITE_IDENTITY_MODE", "unknown"),
        ("SITE_EXCHANGE_CERTIFICATE_SECRET", "bad/name"),
        ("SITE_NODE_LABELS", "bad label"),
        ("SITE_NODE_LABELS", "bad..domain/name=true"),
        ("SITE_SQL_ENDPOINT", "host,99999"),
        ("SITE_EXCHANGE_NAMESPACE", "bad/name"),
        ("SITE_PRIVATE_ENDPOINT_PREFIX", "10.40.0.1/24"),
        ("SITE_PRIVATE_ENDPOINT_PREFIX", "10.40.0.0/255.255.255.0"),
        ("SITE_GATEWAY_CLIENT_ID", "invalid"),
        ("SITE_GATEWAY_TENANT_ID", "invalid"),
        ("SITE_NODE_ROLE", "unknown"),
        ("SITE_SERVER_ADDRESS", "10.44.0.999"),
        ("SITE_SERVER_ADDRESS", "10.45.0.4"),
        ("SITE_SERVER_ADDRESS", "10.44.0.0"),
        ("SITE_NODE_SUBNET_PREFIX", "10.44.0.1/24"),
        ("SITE_NODE_COUNT", "0"),
        ("SITE_NODE_POOL_LABELS", "bad..domain/name=true"),
        ("SITE_NODE_POOL_TAINTS", "gpu=true:unknown"),
        ("SITE_JOIN_SECRET", ""),
        ("SITE_JOIN_SECRET", "site-r123abd-join"),
        ("SITE_JOIN_SECRET", "bad-secret"),
        ("SITE_EGRESS_PROXY", "https://proxy:8080"),
        ("SITE_EGRESS_NO_PROXY", "example.com"),
    ],
)
def test_malformed_setting_is_refused_without_document(
    renderer: Path, name: str, value: str
) -> None:
    result = render(renderer, SETTINGS | {name: value})
    assert result.returncode != 0
    assert not result.stdout
    assert result.stderr == f"first-boot: invalid {name}\n"


def test_renderer_produces_cloud_init_with_protected_settings(renderer: Path) -> None:
    result = render(renderer, SETTINGS)
    assert result.returncode == 0, result.stderr
    assert result.stdout.startswith("#cloud-config\n")
    document = yaml.safe_load(result.stdout)
    files = {entry["path"]: entry for entry in document["write_files"]}
    assert files["/opt/critical-path/first-boot.sh"]["content"].endswith("# first-boot.sh\n")
    assert files["/opt/critical-path/site-secrets.sh"]["content"].endswith("# site-secrets.sh\n")
    assert files["/opt/critical-path/settings"]["permissions"] == "0600"
    assert files["/opt/critical-path/settings"]["owner"] == "root:root"
    config = yaml.safe_load(files["/etc/rancher/k3s/config.yaml"]["content"])
    assert config["node-label"] == ["critical-path/system=true", "critical-path/app=true"]
    assert config["disable"] == ["traefik"]
    assert config["flannel-backend"] == "none"
    assert document["runcmd"] == [["bash", "/opt/critical-path/first-boot.sh"]]


def test_identical_settings_produce_identical_cloud_init(renderer: Path) -> None:
    first = render(renderer, SETTINGS)
    second = render(renderer, SETTINGS)
    assert first.returncode == second.returncode == 0
    assert first.stdout == second.stdout


def test_renderer_accepts_agent_settings(renderer: Path) -> None:
    settings = SETTINGS | {
        "SITE_NODE_ROLE": "agent",
        "SITE_NODE_COUNT": "2",
        "SITE_NODE_POOL_LABELS": "critical-path/gpu=true",
        "SITE_NODE_POOL_TAINTS": "gpu=true:NoSchedule",
    }
    result = render(renderer, settings)
    assert result.returncode == 0, result.stderr
    files = yaml.safe_load(result.stdout)["write_files"]
    config = yaml.safe_load(next(f["content"] for f in files if f["path"].endswith("config.yaml")))
    assert config == {
        "server": "https://10.44.0.4:6443",
        "node-label": ["critical-path/gpu=true"],
        "node-taint": ["gpu=true:NoSchedule"],
    }
    assert all(result.stdout.count(marker) == 1 for marker in NODE_VALUES)
    assert not any(f["path"].endswith("site-secrets.sh") for f in files)
    first_boot = next(f["content"] for f in files if f["path"].endswith("first-boot.sh"))
    assert "server-only" not in first_boot


@pytest.mark.parametrize(
    "name",
    ["SITE_EXCHANGE_CERTIFICATE_SECRET", "SITE_GATEWAY_CLIENT_ID", "SITE_GATEWAY_TENANT_ID"],
)
def test_certificate_mode_requires_certificate_settings(renderer: Path, name: str) -> None:
    settings = SETTINGS | {
        "SITE_IDENTITY_MODE": "certificate",
        "SITE_EXCHANGE_CERTIFICATE_SECRET": "exchange-certificate",
        "SITE_GATEWAY_CLIENT_ID": "33333333-3333-3333-3333-333333333333",
        "SITE_GATEWAY_TENANT_ID": "44444444-4444-4444-4444-444444444444",
    }
    settings[name] = ""
    result = render(renderer, settings)
    assert result.returncode != 0
    assert not result.stdout
    assert result.stderr == f"first-boot: invalid {name}\n"


def test_certificate_mode_renders_valid_settings(renderer: Path) -> None:
    settings = SETTINGS | {
        "SITE_IDENTITY_MODE": "certificate",
        "SITE_EXCHANGE_CERTIFICATE_SECRET": "exchange-certificate",
        "SITE_GATEWAY_CLIENT_ID": "33333333-3333-3333-3333-333333333333",
        "SITE_GATEWAY_TENANT_ID": "44444444-4444-4444-4444-444444444444",
    }
    result = render(renderer, settings)
    assert result.returncode == 0, result.stderr
    files = yaml.safe_load(result.stdout)["write_files"]
    content = next(entry["content"] for entry in files if entry["path"].endswith("/settings"))
    assert "SITE_IDENTITY_MODE=certificate\n" in content
    assert "SITE_EXCHANGE_CERTIFICATE_SECRET=exchange-certificate\n" in content


def test_renderer_refuses_missing_script_without_partial_output(renderer: Path) -> None:
    renderer.with_name("site-secrets.sh").unlink()
    result = render(renderer, SETTINGS)
    assert result.returncode != 0
    assert not result.stdout
    assert result.stderr == "first-boot: renderer unavailable\n"


def test_metadata_failure_stops_boot_without_command_output(renderer: Path, tmp_path: Path) -> None:
    document = yaml.safe_load(node_document(render(renderer, SETTINGS).stdout))
    settings = next(
        entry["content"]
        for entry in document["write_files"]
        if entry["path"] == "/opt/critical-path/settings"
    )
    root = tmp_path / "node"
    boot = root / "opt/critical-path"
    boot.mkdir(parents=True)
    (boot / "settings").write_text(settings, encoding="utf-8")
    fakebin = tmp_path / "bin"
    fakebin.mkdir()
    systemctl = fakebin / "systemctl"
    systemctl.write_text("#!/bin/sh\necho suppressed-output\nexit 1\n", encoding="utf-8")
    systemctl.chmod(0o755)
    env = os.environ | {"FIRST_BOOT_ROOT": str(root), "PATH": f"{fakebin}:{os.environ['PATH']}"}
    result = subprocess.run(  # noqa: S603
        ["/bin/bash", str(SOURCE / "first-boot.sh")], env=env, text=True, capture_output=True
    )
    assert result.returncode != 0
    assert result.stdout == (
        "first-boot: metadata-block started\nfirst-boot: metadata-block failed\n"
    )
    assert not result.stderr
    assert not list((root / "run").glob("critical-path.*"))


@pytest.fixture
def secret_node(renderer: Path, tmp_path: Path) -> tuple[Path, Path, dict[str, str]]:
    root = tmp_path / "node"
    boot = root / "opt/critical-path"
    boot.mkdir(parents=True)
    document = yaml.safe_load(render(renderer, SETTINGS).stdout)
    settings = next(
        entry["content"]
        for entry in document["write_files"]
        if entry["path"] == "/opt/critical-path/settings"
    )
    (boot / "settings").write_text(settings, encoding="utf-8")
    work = root / "run/work"
    work.mkdir(parents=True, mode=0o700)
    (work / "registry-password").write_text(os.urandom(24).hex(), encoding="utf-8")
    (work / "registry-password").chmod(0o600)
    fakebin = tmp_path / "bin"
    fakebin.mkdir()
    k3s = fakebin / "k3s"
    k3s.write_text(
        """#!/usr/bin/env python3
import base64, json, os, pathlib, sys
args = sys.argv[1:]
state_dir = pathlib.Path(os.environ["FAKE_STATE"])
state_dir.mkdir(exist_ok=True)
with (state_dir / "commands").open("a") as log:
    log.write(json.dumps(args) + "\\n")
assert args.pop(0) == "kubectl"
if args[:1] == ["apply"]:
    assert args == ["apply", "-f", "-"]
    content = sys.stdin.read()
    with (state_dir / "applied").open("a") as output:
        output.write(content + "\\n")
elif args[:2] == ["create", "namespace"]:
    (state_dir / ("namespace-" + args[2])).touch()
elif args[:1] == ["get"] and args[1:2] == ["namespace"]:
    path = state_dir / ("namespace-" + args[2])
    if path.exists(): print("namespace/" + args[2])
else:
    assert args.pop(0) == "-n"
    namespace = args.pop(0)
    command = args.pop(0)
    if command == "get":
        assert args.pop(0) == "secret"
        name = args.pop(0)
        path = state_dir / (namespace + "_" + name)
        if path.exists():
            if args[-1] == "json": print(path.read_text())
            else: print("secret/" + name)
    elif command == "create":
        assert args.pop(0) == "secret"
        kind = args.pop(0)
        if kind == "tls":
            name = args.pop(0)
            path = state_dir / (namespace + "_" + name)
            assert not path.exists()
            data = {}
            for flag in ("--cert=", "--key="):
                filename = next(arg[len(flag):] for arg in args if arg.startswith(flag))
                file = pathlib.Path(filename)
                assert file.stat().st_mode & 0o777 == 0o600
                data["tls.crt" if flag == "--cert=" else "tls.key"] = base64.b64encode(
                    file.read_bytes()
                ).decode()
            path.write_text(json.dumps({"data": data}))
            sys.exit(0)
        assert kind == "generic"
        name = args.pop(0)
        path = state_dir / (namespace + "_" + name)
        assert not path.exists()
        if os.environ.get("FAIL_SECRET") == name and not (state_dir / "failed").exists():
            (state_dir / "failed").touch()
            sys.exit(1)
        data = {}
        for arg in args:
            if not arg.startswith("--from-file="): continue
            spec = arg[len("--from-file="):]
            key, sep, filename = spec.partition("=")
            if not sep: filename = key; key = pathlib.Path(filename).name
            file = pathlib.Path(filename)
            assert file.stat().st_mode & 0o777 == 0o600
            data[key] = base64.b64encode(file.read_bytes()).decode()
        path.write_text(json.dumps({"data": data}))
    elif command == "patch":
        assert args[:2] == ["secret", "unit-logins"]
        path = state_dir / (namespace + "_unit-logins")
        patch = json.loads(pathlib.Path(args[args.index("--patch-file") + 1]).read_text())
        secret = json.loads(path.read_text())
        secret["data"].update(patch["data"])
        path.write_text(json.dumps(secret))
    else: raise ValueError(command)
""",
        encoding="utf-8",
    )
    k3s.chmod(0o755)
    env = os.environ | {
        "FIRST_BOOT_ROOT": str(root),
        "PATH": f"{fakebin}:{os.environ['PATH']}",
        "FAKE_STATE": str(tmp_path / "state"),
    }
    return root, work, env


def run_secrets(work: Path, env: dict[str, str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(  # noqa: S603
        ["/bin/bash", str(SOURCE / "site-secrets.sh"), str(work)],
        env=env,
        text=True,
        capture_output=True,
    )


@pytest.mark.parametrize("line_ending", ["\n", "\r\n"])
def test_generated_registry_credential_is_staged_without_line_ending(
    secret_node: tuple[Path, Path, dict[str, str]], tmp_path: Path, line_ending: str
) -> None:
    import base64

    _, work, env = secret_node
    credentials = tmp_path / "credentials"
    credentials.mkdir()
    az = Path(env["PATH"].split(":")[0]) / "az"
    az.write_text(
        '#!/usr/bin/env python3\nimport os, sys\nsys.stdout.write(os.environ["RESPONSE"])\n',
        encoding="utf-8",
    )
    az.chmod(0o755)
    password = os.urandom(24).hex()
    command = (
        "source scripts/azure-ops.d/tier-b-site-up.sh >/dev/null 2>&1 || true; "
        "set +e +u; "
        'TIER_B_SITE_TEMP_DIR="$CREDENTIAL_DIR"; RG_PLATFORM=rg-platform; '
        "TIER_B_SITE_REGISTRY_LOGIN_SERVER=registry.azurecr.io; "
        "TIER_B_SITE_TOKEN=site-pull; tier_b_site_credentials"
    )
    result = subprocess.run(  # noqa: S603
        ["/bin/bash", "-c", command],
        cwd=ROOT,
        env=env | {"CREDENTIAL_DIR": str(credentials), "RESPONSE": password + line_ending},
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    credential_file = credentials / "registry-password"
    assert credential_file.read_bytes() == password.encode()
    assert credential_file.stat().st_mode & 0o777 == 0o600

    result = run_secrets(work, env | {"SITE_REGISTRY_PASSWORD_FILE": str(credential_file)})
    assert result.returncode == 0, result.stderr
    assert result.stdout == result.stderr == ""
    pull = json.loads((Path(env["FAKE_STATE"]) / "flux-system_registry-pull").read_text())
    config = json.loads(base64.b64decode(pull["data"][".dockerconfigjson"]))
    auth = config["auths"][SETTINGS["SITE_REGISTRY"]]["auth"]
    assert base64.b64decode(auth).decode() == f"{SETTINGS['SITE_REGISTRY_TOKEN']}:{password}"


def test_site_secrets_add_verifier_to_existing_logins(
    secret_node: tuple[Path, Path, dict[str, str]],
) -> None:
    _, work, env = secret_node
    assert run_secrets(work, env).returncode == 0
    state = Path(env["FAKE_STATE"])
    path = state / "local-data_unit-logins"
    secret = json.loads(path.read_text())
    del secret["data"]["log-verifier"]
    path.write_text(json.dumps(secret))
    (state / "decision-service_ledger-verification-database").unlink()
    assert run_secrets(work, env).returncode == 0
    updated = json.loads(path.read_text())["data"]
    assert {key: value for key, value in updated.items() if key != "log-verifier"} == secret["data"]
    assert "log-verifier" in updated
    assert (state / "decision-service_ledger-verification-database").exists()
    assert run_secrets(work, env).returncode == 0
    assert json.loads(path.read_text())["data"] == updated


def test_site_secrets_create_and_resume_without_regenerating(
    secret_node: tuple[Path, Path, dict[str, str]],
) -> None:
    import base64

    _, work, env = secret_node
    result = run_secrets(work, env | {"FAIL_SECRET": "database"})
    assert result.returncode != 0
    assert result.stdout == result.stderr == ""
    state = Path(env["FAKE_STATE"])
    original = (state / "local-data_unit-logins").read_bytes()
    result = run_secrets(work, env)
    assert result.returncode == 0, result.stderr
    assert result.stdout == result.stderr == ""
    assert (state / "local-data_unit-logins").read_bytes() == original
    logins = json.loads(original)["data"]
    assert set(logins) == {
        "decision-service",
        "workflow-host",
        "tool-gateway",
        "connector-host",
        "action-executor",
        "boundary-gateway",
        "evaluation-runner",
        "log-verifier",
    }
    for unit, encoded in logins.items():
        password = base64.b64decode(encoded).decode()
        assert len(password) == 32 and password.isalnum()
        if unit != "evaluation-runner":
            secret_name = (
                "decision-service_ledger-verification-database"
                if unit == "log-verifier"
                else f"{unit}_database"
            )
            secret = json.loads((state / secret_name).read_text())["data"]
            connection = base64.b64decode(secret["connection-string"]).decode()
            assert connection == (
                f"Server={SETTINGS['SITE_SQL_ENDPOINT']};Database=critical_path;"
                + f"UID={unit}-login;"
                + "P"
                + "WD="
                + password
                + ";Encrypt=yes;TrustServerCertificate=no"
            )
        assert password not in (state / "commands").read_text()
    assert run_secrets(work, env).returncode == 0
    assert (state / "local-data_unit-logins").read_bytes() == original
    expected_namespaces = {
        "flux-system",
        "kyverno",
        "cert-manager",
        "istio-system",
        "istio-ingress",
        *(unit for unit in logins if unit != "log-verifier"),
        "model-serving",
        "local-data",
        "tier-a-tests",
        "release-check",
        "telemetry-collector",
    }
    registry_password = (work / "registry-password").read_text(encoding="utf-8")
    for namespace in expected_namespaces:
        assert (state / f"namespace-{namespace}").exists()
        pull = json.loads((state / f"{namespace}_registry-pull").read_text())["data"]
        assert set(pull) == {".dockerconfigjson"}
        config = json.loads(base64.b64decode(pull[".dockerconfigjson"]))
        auth = config["auths"][SETTINGS["SITE_REGISTRY"]]["auth"]
        assert base64.b64decode(auth).decode() == (
            f"{SETTINGS['SITE_REGISTRY_TOKEN']}:{registry_password}"
        )
    admin = json.loads((state / "local-data_sql-admin").read_text())["data"]
    assert set(admin) == {
        "password",
        "connection-string",
    }
    admin_password = base64.b64decode(admin["password"]).decode()
    admin_connection = base64.b64decode(admin["connection-string"]).decode()
    assert admin_connection == (
        f"Server={SETTINGS['SITE_SQL_ENDPOINT']};UID=sa;"
        + "P"
        + "WD="
        + admin_password
        + ";Encrypt=yes;TrustServerCertificate=no"
    )
    assert admin_password not in (state / "commands").read_text()
    assert set(json.loads((state / "decision-service_run-token-signing").read_text())["data"]) == {
        "private.pem"
    }
    assert set(json.loads((state / "tool-gateway_run-token-verification").read_text())["data"]) == {
        "public.pem"
    }
    original_secrets = {
        path.name: path.read_bytes() for path in state.iterdir() if "_" in path.name
    }
    result = run_secrets(work, env)
    assert result.returncode == 0, result.stderr
    assert result.stdout == result.stderr == ""
    assert {
        path.name: path.read_bytes() for path in state.iterdir() if "_" in path.name
    } == original_secrets


def test_fidelity_sql_admin_uses_run_secret(secret_node: tuple[Path, Path, dict[str, str]]) -> None:
    import base64

    _, work, env = secret_node
    expected_secret = "Fidelity" + "-Admin-" + "Password-7!"
    provided_password = Path(env["FIRST_BOOT_ROOT"]).parent / "provided-sql-password"
    provided_password.write_text(expected_secret, encoding="utf-8")
    settings_path = Path(env["FIRST_BOOT_ROOT"]) / "opt/critical-path/settings"
    text = settings_path.read_text(encoding="utf-8")
    text = text.replace(SETTINGS["SITE_SQL_ENDPOINT"], "10.45.1.4,1433")
    text = text.replace("SITE_SQL_ADMIN_SECRET=", "SITE_SQL_ADMIN_SECRET=site-r123abc-sql")
    settings_path.write_text(text, encoding="utf-8")
    settings = SETTINGS | {
        "SITE_SQL_ENDPOINT": "10.45.1.4,1433",
        "SITE_SQL_ADMIN_SECRET": "site-r123abc-sql",
        "SITE_SQL_ADMIN_PASSWORD_FILE": str(provided_password),
    }
    result = run_secrets(work, env | settings)
    assert result.returncode == 0, result.stderr
    state = Path(env["FAKE_STATE"])
    admin = json.loads((state / "local-data_sql-admin").read_text())["data"]
    assert base64.b64decode(admin["password"]).decode() == expected_secret
    assert base64.b64decode(admin["connection-string"]).decode() == (
        f"Server={settings['SITE_SQL_ENDPOINT']};UID=cpadmin;"
        + "P"
        + "WD="
        + expected_secret
        + ";Encrypt=yes;TrustServerCertificate=no"
    )


def test_runner_secrets_use_cluster_connect_kubectl_and_operator_ca(
    secret_node: tuple[Path, Path, dict[str, str]], tmp_path: Path
) -> None:
    import base64

    root, work, env = secret_node
    operator_ca = tmp_path / "operator-ca"
    operator_ca.mkdir()
    for name in ("tls.crt", "tls.key", "ca.crt"):
        path = operator_ca / name
        path.write_text(f"private fixture {name}", encoding="utf-8")
        path.chmod(0o600)
    sql_password = tmp_path / "sql-admin-password"
    sql_password.write_text("Test-Sql-Admin-Password-7!", encoding="utf-8")
    sql_password.chmod(0o600)
    registry_password = tmp_path / "registry-password"
    registry_password.write_text("registry-password-fixture", encoding="utf-8")
    registry_password.chmod(0o600)
    kubeconfig = tmp_path / "cluster-connect.kubeconfig"
    kubeconfig.write_text("private kubeconfig fixture", encoding="utf-8")
    kubectl_log = tmp_path / "kubectl-calls.jsonl"
    kubectl = Path(env["PATH"].split(":")[0]) / "kubectl"
    kubectl.write_text(
        """#!/usr/bin/env python3
import json, os, subprocess, sys
args = sys.argv[1:]
assert args[:2] == ["--kubeconfig", os.environ["EXPECTED_KUBECONFIG"]]
with open(os.environ["KUBECTL_CALL_LOG"], "a") as log:
    log.write(json.dumps(args) + "\\n")
sys.exit(subprocess.run([os.environ["FAKE_K3S"], "kubectl", *args[2:]]).returncode)
""",
        encoding="utf-8",
    )
    kubectl.chmod(0o755)
    runner_env = env | {
        "FIRST_BOOT_ROOT": str(root / "runner"),
        "SITE_KUBECTL": f"kubectl --kubeconfig {kubeconfig}",
        "SITE_OPERATOR_CA_DIR": str(operator_ca),
        "SITE_REGISTRY_PASSWORD_FILE": str(registry_password),
        "SITE_SQL_ADMIN_PASSWORD_FILE": str(sql_password),
        "SITE_SQL_ADMIN_SECRET": "site-r123abc-sql",
        "SITE_REGISTRY": SETTINGS["SITE_REGISTRY"],
        "SITE_REGISTRY_TOKEN": SETTINGS["SITE_REGISTRY_TOKEN"],
        "SITE_SQL_ENDPOINT": "sql-r123abc.cp-tierb.internal,1433",
        "SITE_IDENTITY_MODE": "workload-identity",
        "EXPECTED_KUBECONFIG": str(kubeconfig),
        "KUBECTL_CALL_LOG": str(kubectl_log),
        "FAKE_K3S": f"{env['PATH'].split(':')[0]}/k3s",
    }
    result = run_secrets(work, runner_env)
    assert result.returncode == 0, result.stderr
    assert result.stdout == result.stderr == ""
    state = Path(env["FAKE_STATE"])
    assert (state / "namespace-cert-manager").exists()
    assert (state / "cert-manager_operator-ca").exists()
    sql_tls = json.loads((state / "local-data_sql-tls").read_text())["data"]
    assert base64.b64decode(sql_tls["ca.crt"]).decode() == "private fixture ca.crt"
    admin = json.loads((state / "local-data_sql-admin").read_text())["data"]
    assert base64.b64decode(admin["password"]).decode() == "Test-Sql-Admin-Password-7!"
    commands = (state / "commands").read_text()
    assert "private fixture" not in commands
    assert "Test-Sql-Admin-Password-7!" not in commands
    calls = [json.loads(line) for line in kubectl_log.read_text().splitlines()]
    assert calls
    assert all(call[:2] == ["--kubeconfig", str(kubeconfig)] for call in calls)
    before_operator_ca = (state / "cert-manager_operator-ca").read_bytes()
    before_sql_tls = (state / "local-data_sql-tls").read_bytes()
    assert run_secrets(work, runner_env).returncode == 0
    assert (state / "cert-manager_operator-ca").read_bytes() == before_operator_ca
    assert (state / "local-data_sql-tls").read_bytes() == before_sql_tls


def test_certificate_secret_is_created_only_in_certificate_mode(
    secret_node: tuple[Path, Path, dict[str, str]],
) -> None:
    root, work, env = secret_node
    settings = root / "opt/critical-path/settings"
    settings.write_text(
        settings.read_text().replace(
            "SITE_IDENTITY_MODE=workload-identity", "SITE_IDENTITY_MODE=certificate"
        ),
        encoding="utf-8",
    )
    (work / "certificate.pem").write_bytes(os.urandom(32))
    (work / "certificate.pem").chmod(0o600)
    assert run_secrets(work, env).returncode == 0
    state = Path(env["FAKE_STATE"])
    certificate = json.loads((state / "boundary-gateway_exchange-certificate").read_text())
    assert set(certificate["data"]) == {"certificate.pem"}
    before = (state / "boundary-gateway_exchange-certificate").read_bytes()
    assert run_secrets(work, env).returncode == 0
    assert (state / "boundary-gateway_exchange-certificate").read_bytes() == before


def test_renderer_embeds_actual_scripts_deterministically() -> None:
    renderer = SOURCE / "render.sh"
    first = render(renderer, SETTINGS)
    second = render(renderer, SETTINGS)
    assert first.returncode == second.returncode == 0
    assert first.stdout == second.stdout
    files = yaml.safe_load(first.stdout)["write_files"]
    for name in ("first-boot.sh", "site-secrets.sh"):
        entry = next(entry for entry in files if entry["path"].endswith(name))
        assert entry["content"] == (SOURCE / name).read_text()


def test_actual_agent_document_omits_server_only_sections() -> None:
    result = render(SOURCE / "render.sh", SETTINGS | {"SITE_NODE_ROLE": "agent"})
    assert result.returncode == 0, result.stderr
    files = yaml.safe_load(result.stdout)["write_files"]
    assert not any(entry["path"].endswith("site-secrets.sh") for entry in files)
    script = next(entry["content"] for entry in files if entry["path"].endswith("first-boot.sh"))
    assert "start wait-server" in script
    assert "start calico" not in script
    assert "start arc" not in script
    assert "start secrets" not in script
    assert "helm-v3.22.1" not in script
    assert "tigera-operator.yaml" not in script


@pytest.fixture
def boot_node(renderer: Path, tmp_path: Path) -> tuple[Path, dict[str, str]]:
    root = tmp_path / "node"
    boot = root / "opt/critical-path"
    config = root / "etc/rancher/k3s"
    boot.mkdir(parents=True)
    config.mkdir(parents=True)
    files = yaml.safe_load(node_document(render(renderer, SETTINGS).stdout))["write_files"]
    for entry in files:
        if entry["path"].endswith(("/settings", "/config.yaml")):
            path = root / entry["path"].lstrip("/")
            path.write_text(entry["content"], encoding="utf-8")
    (boot / "site-secrets.sh").write_text(
        '#!/bin/bash\nset -eu\ntest -s "$1/registry-password"\necho suppressed-output\n',
        encoding="utf-8",
    )
    fakebin = tmp_path / "bin"
    fakebin.mkdir()
    command = fakebin / "fake"
    command.write_text(
        """#!/usr/bin/env python3
import json, os, pathlib, sys
name = pathlib.Path(sys.argv[0]).name
args = sys.argv[1:]
state = pathlib.Path(os.environ["FAKE_BOOT_STATE"])
state.mkdir(exist_ok=True)
with (state / "commands").open("a") as log:
    log.write(json.dumps([name] + args) + "\\n")
if name == "curl":
    output = pathlib.Path(args[args.index("-o") + 1])
    if "identity.json" in str(output):
        output.write_text(json.dumps({"access_token": os.environ["FAKE_TOKEN"]}))
    elif "vault.json" in str(output):
        if any("/secrets/site-r123abc-join?" in arg for arg in args):
            counter = state / "join-requests"
            count = int(counter.read_text()) + 1 if counter.exists() else 1
            counter.write_text(str(count))
            if os.environ.get("FAIL_JOIN") == "always" or (
                os.environ.get("FAIL_JOIN") == "once" and count == 1
            ): sys.exit(1)
        output.write_text(json.dumps({"value": os.environ["FAKE_VALUE"]}))
    elif output.name == "tigera-operator.yaml":
        mode = os.environ.get("OPERATOR_MANIFEST")
        tag = "v1.44.2" if mode == "mismatch" else "v1.44.1"
        manifest = "image: quay.io/tigera/operator:" + tag + "\\n"
        if mode == "mixed": manifest += "image: quay.io/tigera/operator:v1.44.2\\n"
        output.write_text(manifest)
    else: output.write_text("download")
elif name == "gpg":
    if "--show-keys" in args:
        if args[-1].endswith("nvidia.asc"):
            print("pub:::::::::")
            print("fpr:::::::::" + os.environ.get(
                "NVIDIA_FINGERPRINT", "C95B321B61E88C1809C4F759DDCAE044F796ECB0"
            ) + ":")
        else: print("fpr:::::::::BC528686B50D79E339D3721CEB3E94ADBE1229CF:")
    else: print("key")
elif name == "modinfo": print(os.environ.get("NVIDIA_MODULE_VERSION", "580.173.02"))
elif name == "nvidia-smi":
    print(os.environ.get("NVIDIA_GPUS", "GPU 0: private-device (UUID: private-uuid)"))
elif name == "sha256sum":
    sys.stdin.read()
    counter = state / "checksum-count"
    count = int(counter.read_text()) + 1 if counter.exists() else 1
    counter.write_text(str(count))
    if os.environ.get("FAIL_CHECKSUM") == str(count): sys.exit(1)
elif name == "tar":
    target = pathlib.Path(args[args.index("-C") + 1]) / "linux-amd64"
    target.mkdir(exist_ok=True)
    (target / "helm").write_text("binary")
elif name == "az":
    if args[:2] == ["connectedk8s", "connect"]:
        counter = state / "arc-attempts"
        count = int(counter.read_text()) + 1 if counter.exists() else 1
        counter.write_text(str(count))
        errors = json.loads(os.environ.get("ARC_CONNECT_ERRORS", "[]"))
        if count <= len(errors):
            if os.environ.get("ARC_PARTIAL"): (state / "disconnected").touch()
            print(errors[count - 1] + " private-error-value", file=sys.stderr)
            sys.exit(1)
        (state / "connected").touch()
    if args[:2] == ["connectedk8s", "show"]:
        if os.environ.get("ARC_SHOW_ERROR"):
            print(os.environ["ARC_SHOW_ERROR"] + " private-error-value", file=sys.stderr)
            sys.exit(1)
        if not (state / "connected").exists() and not (state / "disconnected").exists():
            print("ERROR: (ResourceNotFound) private-error-value", file=sys.stderr)
            sys.exit(1)
        if "--query" in args:
            query = args[args.index("--query") + 1]
            if query == "connectivityStatus":
                print("Connected" if (state / "connected").exists() else "Disconnected")
            else: print("https://issuer.example/cluster/")
    if args[:2] == ["connectedk8s", "delete"]:
        (state / "disconnected").unlink(missing_ok=True)
elif name == "k3s" and args[:3] == ["kubectl", "get", "nodes"]:
    count_file = state / "node-queries"
    count = int(count_file.read_text()) + 1 if count_file.exists() else 1
    count_file.write_text(str(count))
    missing = os.environ.get("MISSING_NODES") == "always" or (
        os.environ.get("MISSING_NODES") == "once" and count == 1
    )
    nodes = [{"status": {"conditions": [{"type": "Ready", "status": "True"}]}}]
    if not missing and os.environ.get("TWO_NODES"): nodes *= 2
    print(json.dumps({"items": nodes}))
elif name == "timeout":
    if os.environ.get("FAIL_SERVER"): sys.exit(1)
elif name == "getent": print("10.40.0.4 STREAM host")
else: print("suppressed-output")
""",
        encoding="utf-8",
    )
    command.chmod(0o755)
    for name in (
        "apt-get",
        "az",
        "curl",
        "gpg",
        "iptables",
        "k3s",
        "systemctl",
        "sha256sum",
        "tar",
        "getent",
        "timeout",
        "modinfo",
        "modprobe",
        "nvidia-smi",
        "sysctl",
    ):
        (fakebin / name).symlink_to(command)
    env = os.environ | {
        "FIRST_BOOT_ROOT": str(root),
        "PATH": f"{fakebin}:{os.environ['PATH']}",
        "FAKE_BOOT_STATE": str(tmp_path / "state"),
        "FAKE_TOKEN": os.urandom(24).hex(),
        "FAKE_VALUE": os.urandom(24).hex(),
    }
    return root, env


def run_boot(env: dict[str, str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(  # noqa: S603
        ["/bin/bash", env.get("FIRST_BOOT_SCRIPT", str(SOURCE / "first-boot.sh"))],
        env=env,
        text=True,
        capture_output=True,
    )


@pytest.mark.parametrize(
    ("errors", "partial", "expected_attempts", "success"),
    [
        (["ERROR: (ServiceUnavailable)"], True, 2, True),
        (["HTTP 429"] * 4, True, 4, False),
        (["HTTP 503"], False, 2, True),
        (["connection reset"], False, 2, True),
        (["ERROR: (Conflict) Resource already exists"], True, 1, False),
        (["ERROR: (Conflict) HTTP 503 Resource already exists"], True, 1, False),
        (["ERROR: (HCRP409) Resource already exists"], True, 2, True),
        (["ERROR: (HCRP409)"] * 4, True, 4, False),
        (["HTTP 409: Resource already exists"], True, 1, False),
        (["ERROR: (Conflict) OperationInProgress"], True, 2, True),
        (["ERROR: (OperationInProgress)"], True, 2, True),
        (["ERROR: (HCRP409) Another operation is currently in progress"], True, 2, True),
        (["HTTP 409: Another operation is in progress"], True, 2, True),
        (["ERROR: (Conflict) Another operation on this resource is in progress"], True, 2, True),
        (["ERROR: (Conflict) No operation is in progress"], True, 1, False),
        (["ERROR: (ResourceNotFound) OperationInProgress"], False, 1, False),
        (["ERROR: (Forbidden)"], True, 1, False),
        (["ERROR: (ResourceNotFound)"], False, 1, False),
    ],
)
def test_arc_connect_retries_only_transient_failures(
    boot_node: tuple[Path, dict[str, str]],
    tmp_path: Path,
    errors: list[str],
    partial: bool,
    expected_attempts: int,
    success: bool,
) -> None:
    _, env = boot_node
    sleep = tmp_path / "arc-sleep"
    sleep.write_text('sleep() { echo "$1" >>"$ARC_SLEEP_LOG"; }\n')
    result = run_boot(
        env
        | {
            "ARC_CONNECT_ERRORS": json.dumps(errors),
            "ARC_PARTIAL": "1" if partial else "",
            "BASH_ENV": str(sleep),
            "ARC_SLEEP_LOG": str(tmp_path / "arc-delays"),
        }
    )
    commands = [
        json.loads(line)
        for line in (Path(env["FAKE_BOOT_STATE"]) / "commands").read_text().splitlines()
    ]
    connects = [row for row in commands if row[:3] == ["az", "connectedk8s", "connect"]]
    deletes = [row for row in commands if row[:3] == ["az", "connectedk8s", "delete"]]
    assert len(connects) == expected_attempts
    assert len(deletes) == (
        expected_attempts - int(success) if partial and expected_attempts > 1 else 0
    )
    assert (result.returncode == 0) is success
    assert result.stdout.count("first-boot: arc retry ") == expected_attempts - 1
    if expected_attempts > 1:
        assert (tmp_path / "arc-delays").read_text().splitlines() == ["30", "60", "120"][
            : expected_attempts - 1
        ]
    assert "private-error-value" not in result.stdout + result.stderr


@pytest.mark.parametrize(
    "error",
    [
        "ERROR: (Forbidden)",
        "ERROR: (ResourceGroupNotFound)",
        "ERROR: (Conflict) Resource already exists",
    ],
)
def test_arc_show_permanent_failure_does_not_connect(
    boot_node: tuple[Path, dict[str, str]], error: str
) -> None:
    _, env = boot_node
    result = run_boot(env | {"ARC_SHOW_ERROR": error})
    commands = (Path(env["FAKE_BOOT_STATE"]) / "commands").read_text()
    assert result.returncode != 0
    assert '"connectedk8s", "connect"' not in commands
    assert "first-boot: arc retry" not in result.stdout
    assert "private-error-value" not in result.stdout + result.stderr


@pytest.mark.parametrize(
    "error",
    [
        "ERROR: (Conflict) OperationInProgress",
        "ERROR: (HCRP409) Another operation is in progress",
        "ERROR: (HCRP409) Resource already exists",
    ],
)
def test_arc_show_retries_operation_in_progress(
    boot_node: tuple[Path, dict[str, str]], tmp_path: Path, error: str
) -> None:
    _, env = boot_node
    sleep = tmp_path / "arc-sleep"
    sleep.write_text("sleep() { :; }\n")
    result = run_boot(env | {"ARC_SHOW_ERROR": error, "BASH_ENV": str(sleep)})
    commands = [
        json.loads(line)
        for line in (Path(env["FAKE_BOOT_STATE"]) / "commands").read_text().splitlines()
    ]
    assert result.returncode != 0
    assert sum(row[:3] == ["az", "connectedk8s", "show"] for row in commands) == 4
    assert not any(row[:3] == ["az", "connectedk8s", "connect"] for row in commands)
    assert result.stdout.count("first-boot: arc retry ") == 3
    assert "private-error-value" not in result.stdout + result.stderr


def test_arc_cleans_existing_partial_cluster(boot_node: tuple[Path, dict[str, str]]) -> None:
    _, env = boot_node
    state = Path(env["FAKE_BOOT_STATE"])
    state.mkdir()
    (state / "disconnected").touch()
    result = run_boot(env)
    commands = [json.loads(line) for line in (state / "commands").read_text().splitlines()]
    delete = next(
        i for i, row in enumerate(commands) if row[:3] == ["az", "connectedk8s", "delete"]
    )
    connect = next(
        i for i, row in enumerate(commands) if row[:3] == ["az", "connectedk8s", "connect"]
    )
    assert result.returncode == 0
    assert delete < connect


@pytest.mark.parametrize("mode", ["workload-identity", "certificate"])
def test_boot_steps_and_identity_mode(boot_node: tuple[Path, dict[str, str]], mode: str) -> None:
    root, env = boot_node
    settings = root / "opt/critical-path/settings"
    if mode == "certificate":
        settings.write_text(
            settings.read_text()
            .replace("SITE_IDENTITY_MODE=workload-identity", "SITE_IDENTITY_MODE=certificate")
            .replace(
                "SITE_EXCHANGE_CERTIFICATE_SECRET=''", "SITE_EXCHANGE_CERTIFICATE_SECRET=cert"
            ),
            encoding="utf-8",
        )
    result = run_boot(env)
    assert result.returncode == 0, (result.stdout, result.stderr)
    steps = [
        "metadata-block",
        "tools",
        "node-config",
        "kernel-limits",
        "registry-credential",
        "k3s",
        "calico",
        "arc",
    ]
    if mode == "workload-identity":
        steps.append("issuer")
    steps += ["secrets", "resolve"]
    expected = []
    for step in steps:
        expected.append(f"first-boot: {step} started")
        if step == "resolve":
            expected += [
                "first-boot: resolve-servicebus private",
                "first-boot: resolve-registry private",
            ]
        expected.append(f"first-boot: {step} ok")
    assert result.stdout.splitlines() == [*expected, "first-boot: done"]
    assert result.stderr == ""
    commands = Path(env["FAKE_BOOT_STATE"]).joinpath("commands").read_text()
    assert env["FAKE_TOKEN"] not in commands
    assert env["FAKE_VALUE"] not in commands
    assert ("--enable-oidc-issuer" in commands) == (mode == "workload-identity")
    recorded = [json.loads(line) for line in commands.splitlines()]
    connect = next(
        command for command in recorded if command[:3] == ["az", "connectedk8s", "connect"]
    )
    tags = connect[connect.index("--tags") + 1 : connect.index("--tags") + 4]
    assert tags == ["project=agents-on-the-critical-path", "layer=site", "run=r123abc"]
    assert "--proxy-http" not in connect
    assert not (root / "etc/apt/apt.conf.d/90critical-path-proxy").exists()
    limits = root / "etc/sysctl.d/90-critical-path-inotify.conf"
    assert limits.read_text().splitlines() == [
        "fs.inotify.max_user_instances = 8192",
        "fs.inotify.max_user_watches = 524288",
    ]
    assert limits.stat().st_mode & 0o777 == 0o644
    assert ["sysctl", "-p", str(limits)] in recorded
    assert recorded.index(["sysctl", "-p", str(limits)]) < recorded.index(
        ["systemctl", "start", "--no-block", "k3s.service"]
    )
    assert not list((root / "run").glob("critical-path.*"))


def set_node_values(root: Path, values: dict[str, str]) -> None:
    settings = root / "opt/critical-path/settings"
    content = settings.read_text()
    for marker, value in values.items():
        content = content.replace(
            f"{NODE_NAMES[marker]}='{NODE_VALUES[marker]}'", f"{NODE_NAMES[marker]}='{value}'"
        )
    settings.write_text(content)


def test_proxy_boot_configures_apt_k3s_and_arc(boot_node: tuple[Path, dict[str, str]]) -> None:
    root, env = boot_node
    proxy = "http://10.40.2.4:8080"
    bypass = "10.45.0.0/22,.svc,169.254.169.254"
    set_node_values(root, {"__SITE_EGRESS_PROXY__": proxy, "__SITE_EGRESS_NO_PROXY__": bypass})
    result = run_boot(env)
    assert result.returncode == 0, (result.stdout, result.stderr)
    apt = (root / "etc/apt/apt.conf.d/90critical-path-proxy").read_text()
    assert f'Acquire::http::Proxy "{proxy}";' in apt
    assert f'Acquire::https::Proxy "{proxy}";' in apt
    service = (root / "etc/systemd/system/k3s.service").read_text()
    assert "EnvironmentFile=/etc/systemd/system/k3s.service.env" in service
    service_env = (root / "etc/systemd/system/k3s.service.env").read_text()
    assert f"HTTP_PROXY={proxy}\nHTTPS_PROXY={proxy}\nNO_PROXY={bypass}\n" == service_env
    commands = [
        json.loads(line)
        for line in Path(env["FAKE_BOOT_STATE"]).joinpath("commands").read_text().splitlines()
    ]
    connect = next(
        command for command in commands if command[:3] == ["az", "connectedk8s", "connect"]
    )
    for argument, expected in (
        ("--proxy-http", proxy),
        ("--proxy-https", proxy),
        ("--proxy-skip-range", bypass),
    ):
        assert connect[connect.index(argument) + 1] == expected
    metadata = next(
        command for command in commands if any("169.254.169.254/metadata" in arg for arg in command)
    )
    assert metadata[metadata.index("--noproxy") + 1] == "*"


def use_rendered_agent(root: Path, env: dict[str, str]) -> None:
    result = render(SOURCE / "render.sh", SETTINGS | {"SITE_NODE_ROLE": "agent"})
    assert result.returncode == 0, result.stderr
    files = yaml.safe_load(result.stdout)["write_files"]
    content = next(f["content"] for f in files if f["path"].endswith("first-boot.sh"))
    script = root / "opt/critical-path/first-boot.sh"
    script.write_text(content, encoding="utf-8")
    env["FIRST_BOOT_SCRIPT"] = str(script)


def test_proxy_agent_configures_k3s_environment(boot_node: tuple[Path, dict[str, str]]) -> None:
    root, env = boot_node
    use_rendered_agent(root, env)
    set_node_values(
        root,
        {
            "__K3S_ROLE__": "agent",
            "__SITE_EGRESS_PROXY__": "http://10.40.2.4:8080",
            "__SITE_EGRESS_NO_PROXY__": "10.45.0.0/22,.svc",
        },
    )
    result = run_boot(env)
    assert result.returncode == 0, (result.stdout, result.stderr)
    service = (root / "etc/systemd/system/k3s-agent.service").read_text()
    assert "EnvironmentFile=/etc/systemd/system/k3s-agent.service.env" in service
    environment = (root / "etc/systemd/system/k3s-agent.service.env").read_text()
    assert "HTTPS_PROXY=http://10.40.2.4:8080\n" in environment
    assert "NO_PROXY=10.45.0.0/22,.svc\n" in environment


def test_agent_joins_without_server_only_steps(boot_node: tuple[Path, dict[str, str]]) -> None:
    root, env = boot_node
    use_rendered_agent(root, env)
    set_node_values(
        root,
        {
            "__K3S_ROLE__": "agent",
            "__K3S_EXPECTED_NODES__": "2",
            "__K3S_NODE_LABELS__": "critical-path/app=true",
            "__K3S_NODE_TAINTS__": "gpu=true:NoSchedule",
            "__K3S_TOKEN_SECRET__": "site-r123abc-join",
        },
    )
    result = run_boot(env)
    assert result.returncode == 0, (result.stdout, result.stderr)
    assert "first-boot: done" in result.stdout
    assert "first-boot: wait-server started\nfirst-boot: wait-server ok\n" in result.stdout
    assert "first-boot: gpu-driver" not in result.stdout
    assert all(f"first-boot: {step}" not in result.stdout for step in ("calico", "arc", "secrets"))
    assert env["FAKE_VALUE"] not in result.stdout + result.stderr
    config_path = root / "etc/rancher/k3s/config.yaml"
    config = yaml.safe_load(config_path.read_text())
    assert config == {
        "server": "https://10.44.0.4:6443",
        "token": env["FAKE_VALUE"],
        "node-label": ["critical-path/app=true"],
        "node-taint": ["gpu=true:NoSchedule"],
    }
    assert config_path.stat().st_mode & 0o777 == 0o600
    service = (root / "etc/systemd/system/k3s-agent.service").read_text()
    assert "Requires=critical-path-metadata-block.service" in service
    assert "ExecStart=/usr/local/bin/k3s agent" in service
    firewall = (root / "etc/systemd/system/critical-path-metadata-block.service").read_text()
    assert "Before=k3s.service k3s-agent.service" in firewall
    commands = Path(env["FAKE_BOOT_STATE"]).joinpath("commands").read_text()
    assert env["FAKE_TOKEN"] not in commands and env["FAKE_VALUE"] not in commands
    assert "/secrets/site-r123abc-join?" in commands
    assert '"kubectl"' not in commands
    assert "connectedk8s-1.11.6" not in commands
    assert "helm-v3.22.1" not in commands
    assert "tigera-operator.yaml" not in commands
    assert "operator-crds.yaml" not in commands
    assert "k3s-airgap-images" in commands


def test_gpu_agent_installs_pinned_driver_before_k3s(
    boot_node: tuple[Path, dict[str, str]],
) -> None:
    root, env = boot_node
    use_rendered_agent(root, env)
    set_node_values(
        root,
        {
            "__K3S_ROLE__": "agent",
            "__K3S_EXPECTED_NODES__": "2",
            "__K3S_NODE_LABELS__": "critical-path/app=true,critical-path/gpu=true",
            "__K3S_NODE_TAINTS__": "nvidia.com/gpu=present:NoSchedule",
        },
    )
    env["NVIDIA_GPUS"] = "GPU 0: private-device (UUID: private-uuid)\nGPU 1: other-device"
    result = run_boot(env)
    assert result.returncode == 0, (result.stdout, result.stderr)
    assert (
        "first-boot: wait-server ok\n"
        "first-boot: gpu-driver started\n"
        "first-boot: gpu-driver gpus=2\n"
        "first-boot: gpu-driver ok\n"
        "first-boot: k3s started\n"
    ) in result.stdout
    assert "private-device" not in result.stdout + result.stderr
    assert "private-uuid" not in result.stdout + result.stderr
    commands = [
        json.loads(line)
        for line in Path(env["FAKE_BOOT_STATE"]).joinpath("commands").read_text().splitlines()
    ]
    install = next(
        command for command in commands if "nvidia-container-toolkit=1.20.2-1" in command
    )
    assert install[:5] == [
        "apt-get",
        "install",
        "-y",
        "--no-install-recommends",
        f"linux-modules-nvidia-580-server-{os.uname().release}",
    ]
    assert install[5:] == [
        "nvidia-utils-580-server=580.173.02-0ubuntu0.24.04.1",
        "nvidia-compute-utils-580-server=580.173.02-0ubuntu0.24.04.1",
        "libnvidia-compute-580-server=580.173.02-0ubuntu0.24.04.1",
        "nvidia-container-toolkit=1.20.2-1",
        "nvidia-container-toolkit-base=1.20.2-1",
        "libnvidia-container-tools=1.20.2-1",
        "libnvidia-container1=1.20.2-1",
    ]
    assert commands.index(install) < commands.index(["modprobe", "nvidia"])
    assert commands.index(["modprobe", "nvidia"]) < commands.index(
        ["modinfo", "-F", "version", "nvidia"]
    )
    assert commands.index(["modinfo", "-F", "version", "nvidia"]) < commands.index(
        ["nvidia-smi", "-L"]
    )
    assert commands.index(["nvidia-smi", "-L"]) < commands.index(
        ["systemctl", "start", "--no-block", "k3s-agent.service"]
    )
    key = root / "usr/share/keyrings/nvidia-container-toolkit-keyring.gpg"
    assert key.stat().st_mode & 0o777 == 0o644
    source = (root / "etc/apt/sources.list.d/nvidia-container-toolkit.list").read_text()
    assert source == (
        "deb [signed-by=/usr/share/keyrings/nvidia-container-toolkit-keyring.gpg] "
        "https://nvidia.github.io/libnvidia-container/stable/deb/amd64 /\n"
    )


@pytest.mark.parametrize(
    ("variable", "value"),
    [
        ("NVIDIA_FINGERPRINT", "wrong"),
        ("NVIDIA_MODULE_VERSION", "wrong"),
        ("NVIDIA_GPUS", ""),
    ],
)
def test_gpu_agent_fails_closed(
    boot_node: tuple[Path, dict[str, str]], variable: str, value: str
) -> None:
    root, env = boot_node
    use_rendered_agent(root, env)
    set_node_values(
        root, {"__K3S_ROLE__": "agent", "__K3S_NODE_LABELS__": "critical-path/gpu=true"}
    )
    env[variable] = value
    result = run_boot(env)
    assert result.returncode != 0
    assert result.stdout.endswith("first-boot: gpu-driver failed\n")
    assert "first-boot: k3s started" not in result.stdout
    if variable == "NVIDIA_FINGERPRINT":
        assert not (root / "usr/share/keyrings/nvidia-container-toolkit-keyring.gpg").exists()


def test_agent_without_join_secret_fails_closed(boot_node: tuple[Path, dict[str, str]]) -> None:
    root, env = boot_node
    set_node_values(
        root, {"__K3S_ROLE__": "agent", "__K3S_EXPECTED_NODES__": "2", "__K3S_TOKEN_SECRET__": ""}
    )
    result = run_boot(env)
    assert result.returncode != 0
    assert result.stdout.endswith("first-boot: node-config failed\n")
    assert not (root / "etc/systemd/system/k3s-agent.service").exists()


def test_agent_server_wait_hits_deadline(
    boot_node: tuple[Path, dict[str, str]], tmp_path: Path
) -> None:
    root, env = boot_node
    set_node_values(root, {"__K3S_ROLE__": "agent", "__K3S_EXPECTED_NODES__": "2"})
    sleep = tmp_path / "fast-sleep"
    sleep.write_text("sleep() { SECONDS=$((SECONDS + 1000)); }\n")
    result = run_boot(env | {"FAIL_SERVER": "1", "BASH_ENV": str(sleep)})
    assert result.returncode != 0
    assert result.stdout.endswith("first-boot: wait-server failed\n")
    assert not (root / "etc/systemd/system/k3s-agent.service").exists()


@pytest.mark.parametrize("failure", ["once", "always"])
def test_join_secret_retries_are_bounded_and_content_free(
    boot_node: tuple[Path, dict[str, str]], tmp_path: Path, failure: str
) -> None:
    root, env = boot_node
    sleep = tmp_path / "fast-sleep"
    sleep.write_text(
        "sleep() { SECONDS=$((SECONDS + 1000)); }\n" if failure == "always" else "sleep() { :; }\n"
    )
    result = run_boot(env | {"FAIL_JOIN": failure, "BASH_ENV": str(sleep)})
    assert (result.returncode == 0) == (failure == "once")
    assert env["FAKE_VALUE"] not in result.stdout + result.stderr
    assert env["FAKE_TOKEN"] not in result.stdout + result.stderr
    assert int(Path(env["FAKE_BOOT_STATE"]).joinpath("join-requests").read_text()) >= 2
    if failure == "always":
        assert result.stdout.endswith("first-boot: node-config failed\n")
    assert not list((root / "run").glob("critical-path.*"))


def test_server_waits_for_expected_nodes_before_arc(
    boot_node: tuple[Path, dict[str, str]], tmp_path: Path
) -> None:
    root, env = boot_node
    set_node_values(
        root, {"__K3S_EXPECTED_NODES__": "2", "__K3S_TOKEN_SECRET__": "site-r123abc-join"}
    )
    sleep = tmp_path / "fast-sleep"
    sleep.write_text("sleep() { :; }\n")
    result = run_boot(env | {"MISSING_NODES": "once", "TWO_NODES": "1", "BASH_ENV": str(sleep)})
    assert result.returncode == 0, (result.stdout, result.stderr)
    commands = [
        json.loads(line)
        for line in Path(env["FAKE_BOOT_STATE"]).joinpath("commands").read_text().splitlines()
    ]
    reads = [
        index
        for index, command in enumerate(commands)
        if command[:4] == ["k3s", "kubectl", "get", "nodes"]
    ]
    arc = next(
        index
        for index, command in enumerate(commands)
        if command[:3] == ["az", "connectedk8s", "connect"]
    )
    assert len(reads) >= 2 and reads[1] < arc
    config = yaml.safe_load((root / "etc/rancher/k3s/config.yaml").read_text())
    assert config["token"] == env["FAKE_VALUE"]
    assert config["disable"] == ["traefik"]
    assert env["FAKE_VALUE"] not in str(commands)


def test_missing_nodes_hit_deadline_without_arc(
    boot_node: tuple[Path, dict[str, str]], tmp_path: Path
) -> None:
    root, env = boot_node
    set_node_values(
        root, {"__K3S_EXPECTED_NODES__": "2", "__K3S_TOKEN_SECRET__": "site-r123abc-join"}
    )
    sleep = tmp_path / "fast-sleep"
    sleep.write_text("sleep() { SECONDS=$((SECONDS + 1000)); }\n")
    result = run_boot(env | {"MISSING_NODES": "always", "BASH_ENV": str(sleep)})
    assert result.returncode != 0
    assert result.stdout.endswith("first-boot: calico failed\n")
    commands = Path(env["FAKE_BOOT_STATE"]).joinpath("commands").read_text()
    assert '"connectedk8s", "connect"' not in commands


def test_metadata_block_inserts_both_firewall_rules(
    boot_node: tuple[Path, dict[str, str]],
) -> None:
    root, env = boot_node
    assert run_boot(env).returncode == 0
    fakebin = Path(env["PATH"].split(":")[0])
    iptables = fakebin / "iptables"
    iptables.unlink()
    iptables.write_text(
        '#!/bin/bash\nprintf "%s\\n" "$*" >>"$FAKE_BOOT_STATE/iptables"\n'
        '[[ " $* " != *" -C "* ]]\n',
        encoding="utf-8",
    )
    iptables.chmod(0o755)
    result = subprocess.run(  # noqa: S603
        ["/bin/bash", str(root / "usr/local/sbin/critical-path-metadata-block")],
        env=env,
        text=True,
        capture_output=True,
    )
    assert result.returncode == 0, result.stderr
    calls = Path(env["FAKE_BOOT_STATE"]).joinpath("iptables").read_text().splitlines()
    expected = []
    for address in ("169.254.169.254", "168.63.129.16"):
        for table, chain in (("filter", "FORWARD"), ("raw", "PREROUTING")):
            rule = f"-s 10.42.0.0/16 -d {address} -j DROP"
            expected += [
                f"-w -t {table} -C {chain} {rule}",
                f"-w -t {table} -I {chain} 1 {rule}",
            ]
    assert calls == expected


@pytest.mark.parametrize("download", range(1, 7))
def test_wrong_download_checksum_stops_boot(
    boot_node: tuple[Path, dict[str, str]], download: int
) -> None:
    root, env = boot_node
    result = run_boot(env | {"FAIL_CHECKSUM": str(download)})
    assert result.returncode != 0
    assert result.stdout.splitlines() == [
        "first-boot: metadata-block started",
        "first-boot: metadata-block ok",
        "first-boot: tools started",
        "first-boot: tools failed",
    ]
    assert result.stderr == ""
    assert not list((root / "run").glob("critical-path.*"))


@pytest.mark.parametrize("manifest", ["mismatch", "mixed"])
def test_unexpected_operator_tag_stops_boot(
    boot_node: tuple[Path, dict[str, str]], manifest: str
) -> None:
    root, env = boot_node
    result = run_boot(env | {"OPERATOR_MANIFEST": manifest})
    assert result.returncode != 0
    assert result.stdout.splitlines() == [
        "first-boot: metadata-block started",
        "first-boot: metadata-block ok",
        "first-boot: tools started",
        "first-boot: tools failed",
    ]
    assert result.stderr == ""
    commands = Path(env["FAKE_BOOT_STATE"]).joinpath("commands").read_text()
    assert '"kubectl"' not in commands
    assert not list((root / "run").glob("critical-path.*"))
