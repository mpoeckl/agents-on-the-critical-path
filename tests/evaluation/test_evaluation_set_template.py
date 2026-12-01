"""Bind reusable evaluation-set checks to hello-v1 and the template skeleton."""

import importlib.util
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
test_path = ROOT / "templates/evaluation-set/test_evaluation_set.py"
test_spec = importlib.util.spec_from_file_location("evaluation_set_template_tests", test_path)
assert test_spec is not None and test_spec.loader is not None
template_tests = importlib.util.module_from_spec(test_spec)
sys.modules[test_spec.name] = template_tests
test_spec.loader.exec_module(template_tests)
evaluation_set = template_tests.evaluation_set


class TestEvaluationSetTemplate(template_tests.TestEvaluationSetContract):
    """Apply the reusable contract to the sample set and skeleton."""

    @pytest.fixture(
        params=[
            ROOT / "samples/hello-world/evaluation/hello-v1.yaml",
            ROOT / "templates/evaluation-set/evaluation-set.yaml",
        ]
    )
    def evaluation_set_path(self, request: pytest.FixtureRequest) -> Path:
        return request.param
