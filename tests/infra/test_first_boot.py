from __future__ import annotations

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
    "SITE_EXCHANGE_NAMESPACE": "exchange.servicebus.windows.net",
    "SITE_PRIVATE_ENDPOINT_PREFIX": "10.40.0.0/24",
    "SITE_GATEWAY_CLIENT_ID": "",
    "SITE_GATEWAY_TENANT_ID": "",
}


@pytest.fixture
def renderer(tmp_path: Path) -> Path:
    for name in ("render.sh", "cloud-init.yaml"):
        shutil.copy(SOURCE / name, tmp_path / name)
    for name in ("first-boot.sh", "site-secrets.sh"):
        (tmp_path / name).write_text(f"#!/bin/bash\n# {name}\n", encoding="utf-8")
    return tmp_path / "render.sh"


def render(renderer: Path, settings: dict[str, str]) -> subprocess.CompletedProcess[str]:
    environment = {key: value for key, value in os.environ.items() if not key.startswith("SITE_")}
    return subprocess.run(  # noqa: S603
        ["/bin/bash", str(renderer)], env=environment | settings, text=True, capture_output=True
    )


@pytest.mark.parametrize("name", SETTINGS)
def test_missing_setting_is_refused_without_document(renderer: Path, name: str) -> None:
    settings = SETTINGS.copy()
    del settings[name]
    result = render(renderer, settings)
    assert result.returncode != 0
    assert not result.stdout
    assert result.stderr == f"first-boot: invalid {name}\n"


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
    document = yaml.safe_load(render(renderer, SETTINGS).stdout)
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
