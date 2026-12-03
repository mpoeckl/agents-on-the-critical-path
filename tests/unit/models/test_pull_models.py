from __future__ import annotations

import importlib.util
from pathlib import Path
from types import ModuleType

import pytest

ROOT = Path(__file__).resolve().parents[3]
DIGEST = "sha256:" + "a" * 64


def _pull_models() -> ModuleType:
    spec = importlib.util.spec_from_file_location("pull_models", ROOT / "scripts/pull_models.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _register(tmp_path: Path, entries: str) -> Path:
    path = tmp_path / "register.yaml"
    path.write_text("models:\n" + entries, encoding="utf-8")
    return path


def test_repository_register_selects_the_pinned_inner_loop_models() -> None:
    selected = _pull_models()._deployment_models(ROOT / "config/models/register.yaml")
    assert selected
    for model, digest in selected:
        assert model
        assert len(digest) == 64


def test_models_of_other_deployments_need_no_digest(tmp_path: Path) -> None:
    register = _register(
        tmp_path,
        f"  - model: small:1b\n    digest: {DIGEST}\n    deployments: [local-inner-loop]\n"
        "  - model: managed-mini\n    digest: null\n    deployments: [cloud-tier-a]\n"
        "  - model: hub-model\n    digest: null\n    deployments: [local-production]\n",
    )
    assert _pull_models()._deployment_models(register) == [("small:1b", "a" * 64)]


@pytest.mark.parametrize("digest", ["null", "sha256:short", "a" * 64])
def test_inner_loop_model_without_a_valid_digest_is_refused(tmp_path: Path, digest: str) -> None:
    register = _register(
        tmp_path,
        f"  - model: small:1b\n    digest: {digest}\n    deployments: [local-inner-loop]\n",
    )
    with pytest.raises(ValueError):
        _pull_models()._deployment_models(register)


def test_register_without_inner_loop_models_is_refused(tmp_path: Path) -> None:
    register = _register(
        tmp_path,
        "  - model: managed-mini\n    digest: null\n    deployments: [cloud-tier-a]\n",
    )
    with pytest.raises(ValueError):
        _pull_models()._deployment_models(register)
