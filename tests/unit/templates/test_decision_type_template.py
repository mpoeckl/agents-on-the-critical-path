"""Bind the decision-type template checks to the hello-world release."""

import importlib.util
import sys
from pathlib import Path
from typing import Any

import pytest
from critical_path.decisions.config import load_decision_types

ROOT = Path(__file__).resolve().parents[3]
path = ROOT / "templates/decision-type/test_decision_type.py"
spec = importlib.util.spec_from_file_location("decision_type_template_tests", path)
assert spec is not None and spec.loader is not None
template = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = template
spec.loader.exec_module(template)

DECISION_TYPES = load_decision_types(ROOT / "config/decision-types", ROOT / "contracts")
EXAMPLE_DECISION_TYPES = load_decision_types(ROOT / "templates/decision-type", ROOT / "contracts")


@pytest.fixture
def decision_type() -> dict[str, Any]:
    """Provide the released hello-world decision type under section 11.9."""
    return DECISION_TYPES[("hello-decision", 1)]


class TestHelloDecisionTypeContract(template.TestDecisionTypeContract):
    """Apply the reusable protocol checks to hello-decision."""


def test_example_decision_type_loads_from_the_template() -> None:
    """Validate the copied YAML against the released decision-type schema."""
    assert ("example-decision", 1) in EXAMPLE_DECISION_TYPES
