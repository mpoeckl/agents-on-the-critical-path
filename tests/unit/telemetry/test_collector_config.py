"""Tests for the collector boundary specified in section 6.7."""

import json
from pathlib import Path

import pytest
import yaml
from critical_path.telemetry.allowlist import Allowlist
from critical_path.telemetry.collector import check_zone_file, main, render

ROOT = Path(__file__).resolve().parents[3]
ALLOWLIST = ROOT / "config/telemetry/allowlist.yaml"
GENERATED = ROOT / "config/telemetry/collector.yaml"
NAMES = ROOT / "config/telemetry/collector-names.json"


def test_generated_file_and_check(tmp_path: Path) -> None:
    config = yaml.safe_load(GENERATED.read_text(encoding="utf-8"))
    assert config == render(Allowlist(ALLOWLIST))
    assert (
        main(
            [
                "--allowlist",
                str(ALLOWLIST),
                "--output",
                str(GENERATED),
                "--names-output",
                str(NAMES),
                "--check",
            ]
        )
        == 0
    )
    copy = tmp_path / "collector.yaml"
    copy.write_text(GENERATED.read_text(encoding="utf-8") + "\n", encoding="utf-8")
    assert main(["--allowlist", str(ALLOWLIST), "--output", str(copy), "--check"]) == 1


def test_generated_names_file_matches_allowlist(tmp_path: Path) -> None:
    copy = tmp_path / "collector-names.json"
    assert (
        main(
            [
                "--allowlist",
                str(ALLOWLIST),
                "--output",
                str(GENERATED),
                "--names-output",
                str(copy),
                "--check",
            ]
        )
        == 1
    )
    assert (
        main(
            [
                "--allowlist",
                str(ALLOWLIST),
                "--output",
                str(GENERATED),
                "--names-output",
                str(copy),
            ]
        )
        == 0
    )
    assert json.loads(copy.read_text(encoding="utf-8")) == json.loads(
        NAMES.read_text(encoding="utf-8")
    )


def test_every_rule_is_rendered_and_literals_are_escaped() -> None:
    allowlist = Allowlist(ALLOWLIST)
    allowlist.attributes['quoted"\\name'] = {
        "type": "string",
        "values": ['value"\\suffix', "money$"],
    }
    statements = json.dumps(render(allowlist))
    for collection in (
        allowlist.span_names,
        allowlist.log_bodies,
        allowlist.event_names,
        allowlist.metric_names,
        allowlist.attributes,
    ):
        for value in collection:
            literal = json.dumps(value, ensure_ascii=False).replace("$", "$$")
            assert json.dumps(literal)[1:-1] in statements
    for rule in allowlist.attributes.values():
        for value in rule.get("values", []):
            literal = json.dumps(value, ensure_ascii=False).replace("$", "$$")
            assert json.dumps(literal)[1:-1] in statements
        if "pattern" in rule:
            literal = json.dumps(rule["pattern"], ensure_ascii=False).replace("$", "$$")
            assert json.dumps(literal)[1:-1] in statements


@pytest.mark.parametrize(
    "pattern",
    [r"^(?=a)a$", r"^(a)\1$", r"^\u1234$", r"^\N{SPACE}$", "^a{1001}$", "^a++$"],
)
def test_rejects_non_re2_patterns(pattern: str) -> None:
    allowlist = Allowlist(ALLOWLIST)
    allowlist.attributes["service.name"]["pattern"] = pattern
    with pytest.raises(ValueError):
        render(allowlist)


def test_intake_to_export_paths_are_filtered() -> None:
    config = render(Allowlist(ALLOWLIST))
    pipelines = config["service"]["pipelines"]
    for signal in ("traces", "logs", "metrics"):
        intake = pipelines[f"{signal}/intake"]
        clean = pipelines[f"{signal}/clean"]
        assert intake["receivers"] == ["otlp"]
        assert intake["processors"] == ["memory_limiter", "transform/mark"]
        assert set(intake["exporters"]) == {"count/dropped", f"forward/{signal}-clean"}
        assert clean["receivers"] == [f"forward/{signal}-clean"]
        assert clean["processors"] == ["transform/allowlist", "filter/allowlist"]
        assert clean["exporters"] == [f"forward/{signal}-export"]
    assert pipelines["metrics/dropped"]["receivers"] == ["count/dropped"]
    assert pipelines["metrics/dropped"]["processors"] == ["transform/dropped"]
    assert all(
        pipeline.get("receivers") != ["otlp"] or name.endswith("/intake")
        for name, pipeline in pipelines.items()
    )
    assert set(pipelines) == {
        *(
            f"{signal}/{stage}"
            for signal in ("traces", "logs", "metrics")
            for stage in ("intake", "clean")
        ),
        "metrics/dropped",
    }


def test_zone_contract() -> None:
    zone = {
        "exporters": {"debug": {}},
        "service": {
            "pipelines": {
                f"{signal}/export": {
                    "receivers": [f"forward/{signal}-export"],
                    "exporters": ["debug"],
                }
                for signal in ("traces", "logs", "metrics")
            }
        },
    }
    assert check_zone_file(zone) == []
    zone["service"]["pipelines"]["traces/export"]["receivers"] = ["otlp"]
    zone["processors"] = {"transform/allowlist": {}}
    assert len(check_zone_file(zone)) == 2
    actual = yaml.safe_load((ROOT / "deploy/inner-loop/collector.yaml").read_text(encoding="utf-8"))
    assert check_zone_file(actual) == []
