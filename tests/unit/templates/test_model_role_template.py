"""Bind model-role profile checks to the local-inner-loop reasoning role."""

import importlib.util
import sys
from pathlib import Path

import pytest
from critical_path.models import ClientProfile, ModelRole, load_model_roles, load_profiles

from tests.model_double import ScriptedModel

ROOT = Path(__file__).resolve().parents[3]
path = ROOT / "templates/model-role/test_model_role.py"
spec = importlib.util.spec_from_file_location("model_role_template_tests", path)
assert spec is not None and spec.loader is not None
template = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = template
spec.loader.exec_module(template)

PROFILES = load_profiles(ROOT / "config/models/profiles")
ROLES = load_model_roles(ROOT / "config/models", zone="local", environment="inner-loop")


@pytest.fixture
def model_role() -> ModelRole:
    """Provide the reasoning role served in the local inner loop."""
    return ROLES["reasoning"]


@pytest.fixture
def client_profile(model_role: ModelRole) -> ClientProfile:
    """Provide the role's chat-tools-structured-v1 profile."""
    return PROFILES[model_role.profile]


@pytest.fixture
def scripted_model() -> ScriptedModel:
    """Provide a deterministic test endpoint for the reusable profile checks."""
    return ScriptedModel()


class TestLocalInnerLoopModelRoleContract(template.TestModelRoleContract):
    """Apply the reusable client profile checks to the released reasoning role."""
