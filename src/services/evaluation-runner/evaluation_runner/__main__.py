"""Command line for the batch evaluation workload, section 15.5."""

import argparse
import json
from collections.abc import Sequence
from pathlib import Path

from pydantic import ValidationError

from evaluation_runner.gate import gate
from evaluation_runner.release import ReleaseRecord, check_release_record
from evaluation_runner.runner import read_report


def main(arguments: Sequence[str] | None = None) -> int:
    """Recompute an evaluation gate or validate a release record, section 15.5."""
    parser = argparse.ArgumentParser(description="Run evaluation workload checks.")
    commands = parser.add_subparsers(dest="command", required=True)
    gate_command = commands.add_parser("gate", help="Recompute a report gate result.")
    gate_command.add_argument("--report", required=True, type=Path)
    gate_command.add_argument("--previous", type=Path)
    gate_command.add_argument("--baseline", type=Path)
    release_command = commands.add_parser("check-release", help="Validate a release record.")
    release_command.add_argument("--record", required=True, type=Path)
    options = parser.parse_args(arguments)

    try:
        if options.command == "gate":
            report = read_report(options.report)
            previous = read_report(options.previous) if options.previous else None
            baseline = read_report(options.baseline) if options.baseline else None
            result = gate(report, previous=previous, baseline=baseline)
            print(json.dumps(result.model_dump(by_alias=True), sort_keys=True, indent=2))
            return 0 if result.passed else 1

        record = ReleaseRecord.model_validate_json(options.record.read_text(encoding="utf-8"))
        check_release_record(record)
        print(json.dumps({"valid": True}, sort_keys=True))
        return 0
    except (OSError, ValueError, ValidationError):
        print(json.dumps({"valid": False}, sort_keys=True))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
