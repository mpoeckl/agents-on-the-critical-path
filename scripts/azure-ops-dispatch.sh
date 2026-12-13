#!/usr/bin/env bash
# Dispatch one continuation only when the available evidence permits it.
set -euo pipefail

exec python3 - <<'PY'
import datetime as dt
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path


def fail(message):
    print(message, file=sys.stderr)
    sys.exit(1)


def gh(*args):
    result = subprocess.run(["gh", *args], text=True, capture_output=True, check=False)
    if result.returncode:
        fail("GitHub request failed; continuation not attempted.")
    return result.stdout


def timestamp(value):
    if not isinstance(value, str) or not re.fullmatch(
        r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z", value
    ):
        raise ValueError("Invalid timestamp")
    return dt.datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=dt.UTC)


def pages(endpoint):
    data = json.loads(gh("api", "--paginate", "--slurp", endpoint))
    if not isinstance(data, list) or not data:
        raise ValueError("Invalid paginated response")
    return data


def check_midnight(count, maximum, command):
    now_result = subprocess.run(
        ["date", "-u", "+%Y-%m-%dT%H:%M:%SZ"], text=True, capture_output=True, check=True
    )
    now = timestamp(now_result.stdout.strip())
    midnight = (now + dt.timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
    # The current workflow has a 120-minute timeout; use its full duration as the budget.
    if now + dt.timedelta(minutes=120) >= midnight:
        steps = {
            "resume site stack deployment", "wait for all Flux configurations",
            "write the SQL VM administrator password", "prepare registry pull token",
            "import SQL gallery image", "create Azure Local infrastructure",
            "wait for the connected cluster", "wait for the SQL VM and Arc machine",
            "read the workload identity issuer", "stage operator secrets",
            "apply the platform configuration", "apply the platform configuration of the requested release",
            "wait for platform Flux compliance", "configure SQL Server",
            "resume workload releases", "apply the Tier B site stack",
        }
        step = "unavailable"
        try:
            with Path("result.md").open(encoding="utf-8") as result:
                for line in result:
                    match = re.fullmatch(r"\| ([A-Za-z0-9 ]+) \| In progress \| ongoing \|\n?", line)
                    if match and match.group(1) in steps:
                        step = match.group(1)
        except (OSError, UnicodeError):
            pass
        fail(f"Continuation {count + 1}/{maximum} stopped before midnight UTC. "
             f"Step: {step}. After 00:00 UTC, post `/azure {command}`.")


try:
    marker_path = os.environ.get("CP_CONTINUATION_MARKER")
    if not marker_path:
        sys.exit(0)
    try:
        with Path(marker_path).open(encoding="utf-8") as marker:
            command = marker.read(4097)
    except FileNotFoundError:
        sys.exit(0)
    if len(command) > 4096:
        raise ValueError("Invalid marker")
    command = command.removesuffix("\n")
    if not command:
        sys.exit(0)
    repo = os.environ["GITHUB_REPOSITORY"]
    server = os.environ.get("GITHUB_SERVER_URL", "https://github.com").rstrip("/")
    origin = os.environ["CP_ORIGIN"]
    branch = os.environ["DEFAULT_BRANCH"]
    count_text = os.environ.get("CP_CONTINUATION", "0")
    max_text = os.environ.get("CP_MAX_CONTINUATIONS", "4")
    if not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", repo):
        raise ValueError("Invalid repository")
    if server != "https://github.com":
        raise ValueError("Unsupported GitHub server")
    parts = command.split(" ")
    if len(parts) < 2 or not re.fullmatch(r"r[0-9a-f]{6}", parts[1]):
        raise ValueError("Invalid continuation command")
    if parts[0] == "tier-b-up":
        args = parts[2:]
        regions = {
            "australiaeast", "southcentralus", "eastus", "westeurope",
            "southeastasia", "canadacentral", "japaneast", "centralindia",
        }
        if (len(args) > 2 or args.count("--force") > 1 or
            sum(arg in regions for arg in args) != len([arg for arg in args if arg != "--force"])):
            raise ValueError("Invalid continuation command")
        if len([arg for arg in args if arg in regions]) > 1:
            raise ValueError("Invalid continuation command")
    elif parts[0] == "tier-b-site-up":
        if len(parts) != 3 or not re.fullmatch(r"[0-9a-f]{7,40}-[0-9]+", parts[2]):
            raise ValueError("Invalid continuation command")
    else:
        raise ValueError("Invalid continuation command")
    if (not branch or branch.startswith("-") or
        subprocess.run(["git", "check-ref-format", "--branch", branch],
                       capture_output=True, check=False).returncode):
        raise ValueError("Invalid branch")
    if not re.fullmatch(r"(?:0|[1-9][0-9]{0,5})", count_text) or not re.fullmatch(
        r"(?:0|[1-9][0-9]{0,5})", max_text
    ):
        raise ValueError("Invalid continuation limit")
    count, maximum = int(count_text), int(max_text)
    if count >= maximum:
        fail(
            "Continuation limit reached: "
            f"{count}/{maximum} "
            f"(CP_CONTINUATION={count}, CP_MAX_CONTINUATIONS={maximum}). "
            f"Post `/azure {command}` to continue."
        )

    check_midnight(count, maximum, command)

    base = f"{server}/{repo}"
    comment_match = re.fullmatch(re.escape(base) + r"/issues/1#issuecomment-([1-9][0-9]*)", origin)
    if not comment_match:
        raise ValueError("Invalid origin")
    owner = repo.split("/")[0].casefold()
    comments = []
    for page in pages(f"repos/{repo}/issues/1/comments?per_page=100"):
        if not isinstance(page, list):
            raise ValueError("Invalid comments")
        comments.extend(page)
    origin_id = int(comment_match.group(1))
    matches = [c for c in comments if isinstance(c, dict) and c.get("id") == origin_id]
    if len(matches) != 1:
        raise ValueError("Origin comment not found")
    origin_time = timestamp(matches[0]["created_at"])

    for comment in comments:
        if not isinstance(comment, dict) or not isinstance(comment.get("id"), int):
            raise ValueError("Invalid comment")
        login = comment.get("user", {}).get("login")
        if not isinstance(login, str) or not login:
            raise ValueError("Invalid comment author")
        body = comment.get("body")
        if not isinstance(body, str):
            raise ValueError("Invalid comment body")
        created = timestamp(comment.get("created_at"))
        if login.casefold() == owner and body.split("\n", 1)[0].removesuffix("\r") == f"/azure {command}" and (
            created > origin_time or
            (created == origin_time and comment["id"] > origin_id)
        ):
            fail("An owner comment with the same command prevents continuation.")

    active = {"queued", "in_progress", "waiting"}
    current = os.environ.get("GITHUB_RUN_ID", "")
    for page in pages(f"repos/{repo}/actions/workflows/azure-ops.yml/runs?per_page=100"):
        if not isinstance(page, dict) or not isinstance(page.get("workflow_runs"), list):
            raise ValueError("Invalid workflow runs")
        for run in page["workflow_runs"]:
            if not isinstance(run, dict) or not isinstance(run.get("id"), int):
                raise ValueError("Invalid workflow run")
            status = run.get("status")
            event = run.get("event")
            if not isinstance(status, str) or not isinstance(event, str):
                raise ValueError("Invalid workflow run")
            run_branch = run.get("head_branch")
            if not isinstance(run_branch, str) or not run_branch:
                raise ValueError("Invalid workflow branch")
            if (status not in active | {"pending", "requested"} or
                event not in {"workflow_dispatch", "issue_comment"} or
                run_branch != branch or str(run["id"]) == current):
                continue
            if event == "workflow_dispatch":
                fail("An Azure operations run is already queued or running.")
            for attempt in range(4):
                jobs = []
                for jobs_page in pages(f"repos/{repo}/actions/runs/{run['id']}/jobs?per_page=100"):
                    if not isinstance(jobs_page, dict) or not isinstance(jobs_page.get("jobs"), list):
                        raise ValueError("Invalid workflow jobs")
                    jobs.extend(jobs_page["jobs"])
                if any(not isinstance(job, dict) or not isinstance(job.get("name"), str)
                       for job in jobs):
                    raise ValueError("Invalid workflow job")
                run_jobs = [job for job in jobs if job["name"] == "run"]
                if run_jobs:
                    if any(not isinstance(job.get("status"), str) for job in run_jobs):
                        raise ValueError("Invalid workflow job status")
                    if any(job["status"] in active for job in run_jobs):
                        fail("An Azure operations run is already queued or running.")
                    break
                if attempt == 3:
                    fail("An Azure operations run has unknown job status.")
                time.sleep(10)

    check_midnight(count, maximum, command)
    dispatch = subprocess.run(
        ["gh", "workflow", "run", "azure-ops.yml", "--ref", branch,
         "-f", f"command={command}", "-f", f"continuation={count + 1}",
         "-f", f"origin={origin}"],
        text=True, capture_output=True, check=False,
    )
    if dispatch.returncode:
        fail("Dispatch outcome is uncertain; do not retry blindly.")
    urls = [
        line.strip() for line in dispatch.stdout.splitlines()
        if re.fullmatch(re.escape(base) + r"/actions/runs/[1-9][0-9]*", line.strip())
    ]
    if len(urls) != 1:
        fail("Dispatch submitted, but its exact run URL was not returned; do not retry blindly.")
    print(f"Continuation {count + 1}/{maximum} dispatched: {urls[0]}")
except (AttributeError, KeyError, ValueError, TypeError, subprocess.SubprocessError, OSError):
    fail("Continuation evidence is missing or invalid; no further action taken.")
PY
