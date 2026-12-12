"""Focused tests for the script-side Azure operations continuation dispatcher."""

import json
import os
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "scripts/azure-ops-dispatch.sh"
ORIGIN = "https://github.com/example/project/issues/1#issuecomment-10"
URL = "https://github.com/example/project/actions/runs/99"
GH = ROOT / "gh"
DATE = ROOT / "date"
CALLS = ROOT / ".dispatch-test-calls"
MARKER = ROOT / ".dispatch-test-marker"


@pytest.fixture
def tools():
    assert not any(path.exists() for path in (GH, DATE, CALLS, MARKER))
    GH.write_text(
        """#!/usr/bin/env python3
import json, os, sys
args = sys.argv[1:]
with open(os.environ["TEST_CALLS"], "a") as out:
    out.write(json.dumps(args) + "\\n")
if args[:1] == ["api"]:
    endpoint = args[-1]
    key = "TEST_COMMENTS" if "/comments?" in endpoint else "TEST_RUNS"
    if os.environ.get("TEST_FAIL") == key:
        sys.exit(1)
    print(os.environ[key])
elif args[:2] == ["workflow", "run"]:
    if os.environ.get("TEST_FAIL") == "TEST_DISPATCH":
        print("private diagnostic", file=sys.stderr)
        sys.exit(1)
    print(os.environ.get("TEST_DISPATCH", ""))
else:
    sys.exit(2)
""",
        encoding="utf-8",
    )
    DATE.write_text('#!/bin/sh\nprintf "%s\\n" "$TEST_NOW"\n', encoding="utf-8")
    GH.chmod(0o755)
    DATE.chmod(0o755)
    yield
    for path in (GH, DATE, CALLS, MARKER):
        path.unlink(missing_ok=True)


def comment(
    identifier,
    login,
    created="2026-12-12T10:00:00Z",
    body="/azure tier-b-up r123abc eastus --force",
):
    return {"id": identifier, "user": {"login": login}, "created_at": created, "body": body}


def invoke(**changes):
    env = os.environ | {
        "PATH": f"{ROOT}:{os.environ['PATH']}",
        "GITHUB_REPOSITORY": "example/project",
        "GITHUB_RUN_ID": "50",
        "DEFAULT_BRANCH": "main",
        "CP_ORIGIN": ORIGIN,
        "CP_CONTINUATION_MARKER": str(MARKER),
        "CP_CONTINUATION": "0",
        "CP_MAX_CONTINUATIONS": "4",
        "TEST_NOW": "2026-12-12T12:00:00Z",
        "TEST_CALLS": str(CALLS),
        "TEST_COMMENTS": json.dumps([[comment(10, "example")]]),
        "TEST_RUNS": json.dumps(
            [{"workflow_runs": [{"id": 50, "status": "in_progress", "head_branch": "main"}]}]
        ),
        "TEST_DISPATCH": URL,
    }
    marker = changes.pop("marker", "tier-b-up r123abc eastus --force")
    if marker is not None:
        MARKER.write_text(marker, encoding="utf-8")
    env.update(changes)
    result = subprocess.run(  # noqa: S603
        ["bash", str(SCRIPT)],  # noqa: S607
        env=env,
        text=True,
        capture_output=True,
    )
    calls = [json.loads(line) for line in CALLS.read_text().splitlines()] if CALLS.exists() else []
    return result, calls


def test_dispatches_exact_inputs_and_run_url(tools):
    result, calls = invoke(CP_CONTINUATION="2")
    assert result.returncode == 0
    assert URL in result.stdout
    assert "3/4" in result.stdout
    assert calls[-1] == [
        "workflow",
        "run",
        "azure-ops.yml",
        "--ref",
        "main",
        "-f",
        "command=tier-b-up r123abc eastus --force",
        "-f",
        "continuation=3",
        "-f",
        f"origin={ORIGIN}",
    ]


@pytest.mark.parametrize(
    "changes",
    [
        {"CP_CONTINUATION": "4"},
        {"CP_CONTINUATION": "-1"},
        {"CP_MAX_CONTINUATIONS": "invalid"},
        {"marker": "/azure tier-b-up run1"},
        {"marker": "tier-b-up run1\nhelp"},
        {"marker": "tier-b-up r123abc invalid-region"},
        {"marker": "tier-b-site-up r123abc not-a-release"},
        {"marker": "help r123abc"},
        {"CP_ORIGIN": "https://github.com/elsewhere/project/issues/1#issuecomment-10"},
        {"TEST_NOW": "2026-12-12T22:00:00Z"},
        {"TEST_NOW": "not a time"},
        {"TEST_FAIL": "TEST_COMMENTS"},
        {"TEST_FAIL": "TEST_RUNS"},
        {"TEST_COMMENTS": "[]"},
        {"TEST_RUNS": "not json"},
    ],
)
def test_invalid_or_uncertain_evidence_never_dispatches(tools, changes):
    result, calls = invoke(**changes)
    assert result.returncode != 0
    assert not any(call[:2] == ["workflow", "run"] for call in calls)


@pytest.mark.parametrize("status", ["queued", "in_progress", "waiting", "pending", "requested"])
def test_other_active_run_on_any_page_blocks(tools, status):
    runs = [
        {"workflow_runs": []},
        {"workflow_runs": [{"id": 51, "status": status, "head_branch": "main"}]},
    ]
    result, calls = invoke(TEST_RUNS=json.dumps(runs))
    assert result.returncode != 0
    assert not any(call[:2] == ["workflow", "run"] for call in calls)


def test_owner_comment_on_later_page_blocks_even_at_same_second(tools):
    comments = [[comment(10, "example")], [comment(11, "EXAMPLE")]]
    result, calls = invoke(TEST_COMMENTS=json.dumps(comments))
    assert result.returncode != 0
    assert not any(call[:2] == ["workflow", "run"] for call in calls)


def test_other_author_comment_and_completed_run_do_not_block(tools):
    comments = [[comment(10, "example"), comment(11, "another", "2026-12-12T11:00:00Z")]]
    runs = [{"workflow_runs": [{"id": 51, "status": "completed", "head_branch": "main"}]}]
    result, _ = invoke(TEST_COMMENTS=json.dumps(comments), TEST_RUNS=json.dumps(runs))
    assert result.returncode == 0


def test_ambiguous_dispatch_response_is_not_mistaken_for_a_run(tools):
    result, calls = invoke(TEST_DISPATCH="")
    assert result.returncode != 0
    assert "do not retry blindly" in result.stderr
    assert sum(call[:2] == ["workflow", "run"] for call in calls) == 1


def test_dispatch_failure_does_not_expose_diagnostics_or_retry(tools):
    result, calls = invoke(TEST_FAIL="TEST_DISPATCH")
    assert result.returncode != 0
    assert "private diagnostic" not in result.stderr
    assert "uncertain" in result.stderr
    assert sum(call[:2] == ["workflow", "run"] for call in calls) == 1


def test_run_origin_is_rejected(tools):
    origin = "https://github.com/example/project/actions/runs/42"
    result, calls = invoke(CP_ORIGIN=origin)
    assert result.returncode != 0
    assert not any(call[:2] == ["workflow", "run"] for call in calls)


def test_unrelated_owner_comment_and_other_branch_run_do_not_block(tools):
    comments = [[comment(10, "example"), comment(11, "example", body="/azure help")]]
    runs = [{"workflow_runs": [{"id": 51, "status": "queued", "head_branch": "other"}]}]
    result, _ = invoke(TEST_COMMENTS=json.dumps(comments), TEST_RUNS=json.dumps(runs))
    assert result.returncode == 0


def test_midnight_stop_reports_step_and_command(tools):
    result, _ = invoke(TEST_NOW="2026-12-12T22:00:00Z", CP_CONTINUATION="1")
    assert "2/4" in result.stderr
    assert "`/azure tier-b-up r123abc eastus --force`" in result.stderr
    assert "After 00:00 UTC" in result.stderr


@pytest.mark.parametrize("count,maximum", [("4", "4"), ("5", "4")])
def test_continuation_limit_names_limit_and_posts_command(tools, count, maximum):
    result, calls = invoke(CP_CONTINUATION=count, CP_MAX_CONTINUATIONS=maximum)
    assert result.returncode != 0
    assert f"{count}/{maximum}" in result.stderr
    assert f"CP_CONTINUATION={count}" in result.stderr
    assert f"CP_MAX_CONTINUATIONS={maximum}" in result.stderr
    assert "`/azure tier-b-up r123abc eastus --force`" in result.stderr
    assert not any(call[:2] == ["workflow", "run"] for call in calls)


def test_site_continuation_is_accepted(tools):
    result, calls = invoke(marker="tier-b-site-up r123abc abcdef0-1")
    assert result.returncode == 0
    assert "command=tier-b-site-up r123abc abcdef0-1" in calls[-1]


def test_slow_progressing_import_marker_dispatches(tools):
    source = """
source scripts/azure-ops.d/_tier_b_site.sh
unset SECONDS; SECONDS=0
CP_RUN_ID=r123abc; CP_WAIT_INTERVAL=300; CP_STALL_SECONDS=1200
CP_DEADLINE=900; CP_CONTINUATION_MARKER="$1"; n=0
sleep() { SECONDS=$((SECONDS + $1)); }
ready() { n=$((n + 1)); return 1; }
snapshot() { if [ "$n" -ge 3 ]; then echo changed; else echo initial; fi; }
TIER_B_SITE_FAILED_STEP="import SQL gallery image"
if tier_b_site_wait_progress import ready snapshot; then exit 90; fi
[ "$TIER_B_SITE_WAIT_STOP" = deadline ] || exit 91
tier_b_site_continue "$CP_RUN_ID" abcdef0-1
"""
    generated = subprocess.run(  # noqa: S603
        ["bash", "-c", source, "bash", str(MARKER)],  # noqa: S607
        cwd=ROOT,
        text=True,
        capture_output=True,
    )
    assert generated.returncode == 0
    result, calls = invoke(marker=None)
    assert result.returncode == 0
    assert "command=tier-b-site-up r123abc abcdef0-1" in calls[-1]


def test_midnight_reports_known_step_from_result(tools):
    result_file = ROOT / "result.md"
    assert not result_file.exists()
    try:
        result_file.write_text(
            "| configure SQL Server | In progress | ongoing |\n", encoding="utf-8"
        )
        result, _ = invoke(TEST_NOW="2026-12-12T22:00:00Z")
        assert "Step: configure SQL Server." in result.stderr
    finally:
        result_file.unlink(missing_ok=True)


@pytest.mark.parametrize(
    "changes",
    [{"marker": ""}, {"CP_CONTINUATION_MARKER": ""}, {"CP_CONTINUATION_MARKER": "missing"}],
)
def test_missing_or_empty_marker_is_a_silent_noop(tools, changes):
    result, calls = invoke(**changes)
    assert result.returncode == 0
    assert not result.stdout
    assert not result.stderr
    assert not calls
