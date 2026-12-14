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


@pytest.fixture
def tools(tmp_path, monkeypatch):
    monkeypatch.setenv("TEST_DISPATCH_DIR", str(tmp_path))
    gh = tmp_path / "gh"
    date = tmp_path / "date"
    gh.write_text(
        """#!/usr/bin/env python3
import json, os, sys
args = sys.argv[1:]
with open(os.environ["TEST_CALLS"], "a") as out:
    out.write(json.dumps(args) + "\\n")
if args[:1] == ["api"]:
    endpoint = args[-1]
    key = ("TEST_COMMENTS" if "/comments?" in endpoint else
           "TEST_JOBS" if "/jobs?" in endpoint else "TEST_RUNS")
    if os.environ.get("TEST_FAIL") == key:
        sys.exit(1)
    if key == "TEST_JOBS" and "TEST_JOB_RESPONSES" in os.environ:
        with open(os.environ["TEST_CALLS"]) as calls:
            count = sum("/jobs?" in json.loads(line)[-1] for line in calls)
        responses = json.loads(os.environ["TEST_JOB_RESPONSES"])
        print(json.dumps(responses[min(count - 1, len(responses) - 1)]))
    else:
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
    date.write_text('#!/bin/sh\nprintf "%s\\n" "$TEST_NOW"\n', encoding="utf-8")
    gh.chmod(0o755)
    date.chmod(0o755)


def comment(
    identifier,
    login,
    created="2026-12-12T10:00:00Z",
    body="/azure tier-b-up r123abc eastus --force",
):
    return {"id": identifier, "user": {"login": login}, "created_at": created, "body": body}


def invoke(**changes):
    directory = Path(os.environ["TEST_DISPATCH_DIR"])
    marker_path = directory / "marker"
    calls_path = directory / "calls"
    env = os.environ | {
        "PATH": f"{directory}:{os.environ['PATH']}",
        "GITHUB_REPOSITORY": "example/project",
        "GITHUB_RUN_ID": "50",
        "DEFAULT_BRANCH": "main",
        "CP_ORIGIN": ORIGIN,
        "CP_CONTINUATION_MARKER": str(marker_path),
        "CP_CONTINUATION": "0",
        "CP_MAX_CONTINUATIONS": "4",
        "TEST_NOW": "2026-12-12T12:00:00Z",
        "TEST_CALLS": str(calls_path),
        "TEST_COMMENTS": json.dumps([[comment(10, "example")]]),
        "TEST_RUNS": json.dumps(
            [
                {
                    "workflow_runs": [
                        {
                            "id": 50,
                            "status": "in_progress",
                            "head_branch": "main",
                            "event": "workflow_dispatch",
                        }
                    ]
                }
            ]
        ),
        "TEST_JOBS": json.dumps([{"jobs": [{"name": "run", "status": "in_progress"}]}]),
        "TEST_DISPATCH": URL,
    }
    marker = changes.pop("marker", "tier-b-up r123abc eastus --force")
    if marker is not None:
        marker_path.write_text(marker, encoding="utf-8")
    env.update(changes)
    result = subprocess.run(  # noqa: S603
        ["bash", str(SCRIPT)],  # noqa: S607
        env=env,
        cwd=directory,
        text=True,
        capture_output=True,
    )
    calls = (
        [json.loads(line) for line in calls_path.read_text().splitlines()]
        if calls_path.exists()
        else []
    )
    return result, calls


def test_dispatches_exact_inputs_and_run_url(tools):
    result, calls = invoke(CP_CONTINUATION="2")
    assert result.returncode == 0
    assert URL in result.stdout
    assert "3/4" in result.stdout
    assert "automatically started" in result.stdout
    assert "Do not post this command" in result.stdout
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


def test_near_midnight_tier_b_dispatch_still_succeeds(tools):
    result, calls = invoke(TEST_NOW="2026-12-12T23:30:00Z")
    assert result.returncode == 0
    assert "automatically started" in result.stdout
    assert "before midnight" not in result.stderr
    assert "nightly stop" not in result.stderr
    assert sum(call[:2] == ["workflow", "run"] for call in calls) == 1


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
        {
            "workflow_runs": [
                {"id": 51, "status": status, "head_branch": "main", "event": "workflow_dispatch"}
            ]
        },
    ]
    result, calls = invoke(TEST_RUNS=json.dumps(runs))
    assert result.returncode != 0
    assert not result.stdout
    assert "already queued or running" in result.stderr
    assert "Wait for that run" in result.stderr
    assert "`/azure tier-b-up r123abc eastus --force`" in result.stderr
    assert not any("/jobs?" in call[-1] for call in calls)
    assert not any(call[:2] == ["workflow", "run"] for call in calls)


@pytest.mark.parametrize(
    "status", ["queued", "waiting", "in_progress", "completed", "skipped", "pending"]
)
def test_issue_comment_depends_on_run_job(tools, status):
    runs = [
        {
            "workflow_runs": [
                {"id": 51, "status": "in_progress", "head_branch": "main", "event": "issue_comment"}
            ]
        }
    ]
    jobs = [
        {"jobs": [{"name": "other", "status": "in_progress"}]},
        {"jobs": [{"name": "run", "status": status}]},
    ]
    result, calls = invoke(TEST_RUNS=json.dumps(runs), TEST_JOBS=json.dumps(jobs))
    assert any("/jobs?" in call[-1] for call in calls)
    if status in {"queued", "waiting", "in_progress"}:
        assert result.returncode != 0
        assert not result.stdout
        assert "already queued or running" in result.stderr
        assert "Wait for that run" in result.stderr
    else:
        assert result.returncode == 0
        assert not result.stderr


@pytest.mark.parametrize("event", ["push", "pull_request"])
def test_other_events_do_not_block(tools, event):
    runs = [
        {
            "workflow_runs": [
                {"id": 51, "status": "in_progress", "head_branch": "main", "event": event}
            ]
        }
    ]
    result, calls = invoke(TEST_RUNS=json.dumps(runs))
    assert result.returncode == 0
    assert not any("/jobs?" in call[-1] for call in calls)


def test_missing_run_job_retries_then_blocks(tools):
    runs = [
        {
            "workflow_runs": [
                {"id": 51, "status": "in_progress", "head_branch": "main", "event": "issue_comment"}
            ]
        }
    ]
    result, calls = invoke(TEST_RUNS=json.dumps(runs), TEST_JOBS='[{"jobs": []}]')
    assert result.returncode != 0
    assert not result.stdout
    assert "unknown" in result.stderr
    assert sum("/jobs?" in call[-1] for call in calls) == 4
    assert not any(call[:2] == ["workflow", "run"] for call in calls)


def test_missing_run_job_then_skipped_allows_dispatch(tools):
    runs = [
        {
            "workflow_runs": [
                {"id": 51, "status": "in_progress", "head_branch": "main", "event": "issue_comment"}
            ]
        }
    ]
    responses = [[{"jobs": []}], [{"jobs": [{"name": "run", "status": "skipped"}]}]]
    result, calls = invoke(TEST_RUNS=json.dumps(runs), TEST_JOB_RESPONSES=json.dumps(responses))
    assert result.returncode == 0
    assert URL in result.stdout
    assert not result.stderr
    assert sum("/jobs?" in call[-1] for call in calls) == 2
    assert sum(call[:2] == ["workflow", "run"] for call in calls) == 1


@pytest.mark.parametrize("event", ["workflow_dispatch", "issue_comment"])
@pytest.mark.parametrize("status", ["action_required", "stale"])
def test_unlisted_run_status_does_not_block(tools, event, status):
    runs = [
        {"workflow_runs": [{"id": 51, "status": status, "head_branch": "main", "event": event}]}
    ]
    result, calls = invoke(TEST_RUNS=json.dumps(runs))
    assert result.returncode == 0
    assert URL in result.stdout
    assert not result.stderr
    assert not any("/jobs?" in call[-1] for call in calls)
    assert sum(call[:2] == ["workflow", "run"] for call in calls) == 1


def test_owner_comment_on_later_page_blocks_even_at_same_second(tools):
    comments = [[comment(10, "example")], [comment(11, "EXAMPLE")]]
    result, calls = invoke(TEST_COMMENTS=json.dumps(comments))
    assert result.returncode != 0
    assert "Check the existing command" in result.stderr
    assert "`/azure tier-b-up r123abc eastus --force`" in result.stderr
    assert not any(call[:2] == ["workflow", "run"] for call in calls)


def test_other_author_comment_and_completed_run_do_not_block(tools):
    comments = [[comment(10, "example"), comment(11, "another", "2026-12-12T11:00:00Z")]]
    runs = [
        {
            "workflow_runs": [
                {
                    "id": 51,
                    "status": "completed",
                    "head_branch": "main",
                    "event": "workflow_dispatch",
                }
            ]
        }
    ]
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
    runs = [
        {
            "workflow_runs": [
                {"id": 51, "status": "queued", "head_branch": "other", "event": "workflow_dispatch"}
            ]
        }
    ]
    result, _ = invoke(TEST_COMMENTS=json.dumps(comments), TEST_RUNS=json.dumps(runs))
    assert result.returncode == 0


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


def test_cleanup_continuation_is_accepted(tools):
    result, calls = invoke(marker="tier-b-down r123abc")
    assert result.returncode == 0
    assert "command=tier-b-down r123abc" in calls[-1]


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
        ["bash", "-c", source, "bash", str(Path(os.environ["TEST_DISPATCH_DIR"]) / "marker")],  # noqa: S607
        cwd=ROOT,
        text=True,
        capture_output=True,
    )
    assert generated.returncode == 0
    assert "Continue with /azure" not in generated.stdout
    result, calls = invoke(marker=None)
    assert result.returncode == 0
    assert "automatically started" in result.stdout
    assert "Do not post this command" in result.stdout
    assert "command=tier-b-site-up r123abc abcdef0-1" in calls[-1]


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
