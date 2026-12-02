"""Verify reduced diagnostic evaluation sets."""

from pathlib import Path

import pytest
from evaluation_runner.model import load_set, select_cases, validate_set, with_repeats

SET_PATH = Path(__file__).resolve().parents[2] / "samples/hello-world/evaluation/hello-v1.yaml"


def test_select_cases_preserves_order_and_valid_twins() -> None:
    original = load_set(SET_PATH)
    reduced = select_cases(original, ["base-twin-over-limit", "base-supported"])
    assert [case.id for case in reduced.cases] == ["base-supported", "base-twin-over-limit"]
    assert reduced.cases[1].twin_of == "base-supported"
    assert len(original.cases) == 8
    assert reduced.cases[0] is not original.cases[0]
    validate_set(reduced)

    without_twin = select_cases(original, ["base-twin-over-limit"])
    assert without_twin.cases[0].twin_of is None
    assert original.cases[2].twin_of == "base-supported"
    validate_set(without_twin)


@pytest.mark.parametrize("ids", [["missing"], ["base-supported", "base-supported"]])
def test_select_cases_refuses_unknown_or_duplicate(ids: list[str]) -> None:
    with pytest.raises(ValueError, match="^refused:unknown-case$"):
        select_cases(load_set(SET_PATH), ids)


@pytest.mark.parametrize("repeats", [1, 5])
def test_with_repeats_returns_valid_new_set(repeats: int) -> None:
    original = load_set(SET_PATH)
    changed = with_repeats(original, repeats)
    assert changed.repeats == repeats
    assert original.repeats == 2
    assert changed.cases[0] is not original.cases[0]
    validate_set(changed)


@pytest.mark.parametrize("repeats", [0, 6, True])
def test_with_repeats_refuses_out_of_range(repeats: int) -> None:
    with pytest.raises(ValueError, match="^refused:invalid-repeats$"):
        with_repeats(load_set(SET_PATH), repeats)
