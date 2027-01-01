from __future__ import annotations

import json
import os
import re
import signal
import subprocess  # noqa: S404
import time
from collections.abc import Iterator
from contextlib import contextmanager, suppress
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
COMMANDS = ROOT / "scripts/azure-ops.d"


@contextmanager
def process_group(
    args: list[str], env: dict[str, str], **kwargs: object
) -> Iterator[subprocess.Popen[str]]:
    process = subprocess.Popen(  # noqa: S603
        args, env=env, start_new_session=True, **kwargs
    )
    try:
        yield process
    finally:
        if process.poll() is None:
            with suppress(ProcessLookupError):
                os.killpg(process.pid, signal.SIGKILL)
            process.communicate()


@pytest.fixture
def commands(tmp_path: Path) -> tuple[dict[str, str], Path]:
    state = tmp_path / "state"
    state.mkdir()
    fake = tmp_path / "commands"
    fake.mkdir()
    up = fake / "site-up.sh"
    up.write_text(
        """#!/usr/bin/env bash
echo "$1" > "$STATE/run"
echo $$ > "$STATE/child"
trap 'touch "$STATE/trapped"' EXIT
if [ "${UP_FAIL:-0}" = 1 ]; then exit 1; fi
mkfifo "$STATE/child-wait"
read -r _ < "$STATE/child-wait" &
echo $! > "$STATE/descendant"
touch "$STATE/ready"
wait
"""
    )
    (fake / "sweep.sh").write_text("exit 0\n")
    az = tmp_path / "az"
    az.write_text(
        """#!/usr/bin/env python3
import json, os, sys
from pathlib import Path
s = Path(os.environ["STATE"])
a = sys.argv[1:]
if a[:2] == ["account", "show"]:
    print("test-subscription")
    raise SystemExit(0)
with (s / "calls").open("a") as f:
    f.write(json.dumps(a) + "\\n")
run = (s / "run").read_text().strip() if (s / "run").exists() else ""
def output(value):
    print(json.dumps(value))
if a[:3] == ["stack", "group", "list"]:
    (s / "sweeping").touch()
    output([] if (s / "removed").exists() or not run else [
        {"name": "cp-site-" + run, "tags": {"run": run},
         "provisioningState": "succeeded"}])
elif a[:3] == ["stack", "group", "show"]:
    if (s / "removed").exists():
        print("ResourceNotFound", file=sys.stderr)
        sys.exit(1)
    if "--query" not in a:
        output({"properties": {"provisioningState": "succeeded" if
               (s / "sweeping").exists() else "deploying" if (s / "ready").exists()
               else "not-found", "deploymentId": "/deployments/site-deployment", "resources": []}})
        raise SystemExit(0)
    q = a[a.index("--query") + 1]
    if q == "provisioningState":
        print("succeeded" if (s / "sweeping").exists() else
              "deploying" if (s / "ready").exists() else "not-found")
    elif q == "deploymentId":
        print("/deployments/site-deployment")
    elif q == "outputs.identityMode.value":
        output("workload-identity")
    elif q == "outputs.clusterName.value":
        output("arc-cp-" + run)
    elif q == "tags.createdAt":
        print("None")
    else:
        output(None)
elif a[:3] == ["stack", "group", "delete"]:
    (s / "removed").touch()
elif a[:2] == ["connectedk8s", "list"]:
    output([{"id": "/clusters/arc-cp-" + run, "name": "arc-cp-" + run,
             "tags": {"run": run}, "provisioningState": "Succeeded"}]
           if os.environ.get("AFTER_ARC") == "1" and (s / "ready").exists()
           and not (s / "cluster-deleted").exists() else [])
elif a[:2] == ["connectedk8s", "show"]:
    calls = [json.loads(line) for line in (s / "calls").read_text().splitlines()]
    count = sum(call[:2] == ["connectedk8s", "show"] for call in calls)
    print("Disconnected" if os.environ.get("AFTER_ARC") == "1" and count == 1 else "Connected")
elif a[:3] == ["deployment", "group", "show"]:
    calls = [json.loads(line) for line in (s / "calls").read_text().splitlines()]
    count = sum(call[:3] == ["deployment", "group", "show"] for call in calls)
    print("false" if os.environ.get("AFTER_ARC") == "1" and count == 1 else "true")
elif a[:4] == ["deployment", "operation", "group", "list"]:
    output([{"properties": {"provisioningState": "Running"}}])
elif a[:3] in (["k8s-configuration", "flux", "list"], ["k8s-extension", "list", "--cluster-name"]):
    output([])
elif a[:3] == ["resource", "delete", "--ids"] and "/clusters/" in a[3]:
    (s / "cluster-deleted").touch()
elif a[:2] == ["identity", "list"]:
    output([])
elif a[:2] == ["disk", "list"]:
    output([{"id": "/disks/osdisk-cp-site-" + run + "-0",
             "name": "osdisk-cp-site-" + run + "-0"}]
           if os.environ.get("DISK_LEFTOVER") == "1" and (s / "removed").exists() else [])
elif a[:2] == ["role", "assignment"] and a[2:3] == ["list"]:
    output([])
elif a[:2] == ["resource", "list"]:
    output([{"id": "/subscriptions/test-subscription/resourceGroups/test-group/"
                   "providers/Test/resources/resource-" + run,
             "name": "resource-" + run, "type": "Test/resources", "tags": {"run": run}}]
           if (s / "ready").exists() and
           (not (s / "removed").exists() or os.environ.get("LEFTOVER") == "1") else [])
elif a[:2] == ["extension", "show"]:
    versions = {"connectedk8s": "1.11.6", "k8s-configuration": "2.3.0",
                "k8s-extension": "1.9.5"}
    print(versions[a[a.index("--name") + 1]])
"""
    )
    az.chmod(0o755)
    return os.environ | {
        "STATE": str(state),
        "CP_COMMAND_DIR": str(fake),
        "CP_WAIT_INTERVAL": "0",
        "CP_STALL_SECONDS": "5",
        "AZURE_RESOURCE_GROUP": "test-group",
        "AZURE_LOCATION": "swedencentral",
        "AZURE_SUBSCRIPTION_ID": "test-subscription",
        "PATH": f"{tmp_path}:{os.environ['PATH']}",
    }, state


def run(name: str, env: dict[str, str], *arguments: str) -> subprocess.CompletedProcess[str]:
    args = ["/bin/bash", str(COMMANDS / f"{name}.sh"), "0123456-42", *arguments]
    with process_group(
        args, env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True
    ) as process:
        stdout, stderr = process.communicate(timeout=15)
        return subprocess.CompletedProcess(args, process.returncode, stdout, stderr)


def assert_private(result: subprocess.CompletedProcess[str]) -> None:
    assert not re.search(r"r[0-9a-f]{6}", result.stdout + result.stderr)
    assert not re.search(r"[0-9a-f]{8}-[0-9a-f-]{27}", result.stdout + result.stderr, re.IGNORECASE)


@pytest.mark.parametrize("leftover", [False, True])
def test_cancel_check_kills_group_and_sweeps_only_its_run(
    commands: tuple[dict[str, str], Path], leftover: bool
) -> None:
    env, state = commands
    if leftover:
        env["LEFTOVER"] = "1"
    result = run("cancel-check", env)
    assert result.returncode == int(leftover), result.stdout + result.stderr
    assert not (state / "trapped").exists()
    for file in ("child", "descendant"):
        process = Path("/proc") / (state / file).read_text().strip() / "stat"
        assert not process.exists() or process.read_text().split()[2] == "Z"
    calls = [json.loads(line) for line in (state / "calls").read_text().splitlines()]
    deleted = [call for call in calls if call[:3] == ["stack", "group", "delete"]]
    assert deleted
    assert all(f"cp-site-{(state / 'run').read_text().strip()}" in call for call in deleted)
    assert "| Step | Result |" in result.stdout
    assert "| deployment interrupted | passed |" in result.stdout
    assert f"| nothing left | {'failed' if leftover else 'passed'} |" in result.stdout
    assert "minutes before interruption" in result.stdout
    assert_private(result)


def test_cancel_check_after_arc_deletes_cluster_before_stack(
    commands: tuple[dict[str, str], Path],
) -> None:
    env, state = commands
    result = run("cancel-check", env | {"AFTER_ARC": "1"}, "after-arc")
    assert result.returncode == 0, result.stdout + result.stderr
    calls = [json.loads(line) for line in (state / "calls").read_text().splitlines()]
    sweep = next(i for i, call in enumerate(calls) if call[:3] == ["stack", "group", "list"])
    assert sum(call[:3] == ["deployment", "group", "show"] for call in calls[:sweep]) >= 2
    assert sum(call[:2] == ["connectedk8s", "show"] for call in calls[:sweep]) >= 2
    cluster = next(
        i
        for i, call in enumerate(calls)
        if call[:3] == ["resource", "delete", "--ids"] and "/clusters/" in call[3]
    )
    stack = next(i for i, call in enumerate(calls) if call[:3] == ["stack", "group", "delete"])
    assert cluster < stack
    assert "| nothing left | passed |" in result.stdout
    assert_private(result)


def test_cancel_check_after_arc_fails_on_remaining_os_disk(
    commands: tuple[dict[str, str], Path],
) -> None:
    env, state = commands
    result = run("cancel-check", env | {"AFTER_ARC": "1", "DISK_LEFTOVER": "1"}, "after-arc")
    assert result.returncode != 0
    assert (state / "cluster-deleted").exists()
    assert (state / "removed").exists()
    assert "| nothing left | failed |" in result.stdout
    assert_private(result)


@pytest.mark.parametrize(("operation", "expected"), [("Running", 0), ("Succeeded", 4)])
@pytest.mark.parametrize("mode", ["before-arc", "after-arc"])
def test_cancel_check_counts_running_deployment_as_progress(
    operation: str, expected: int, mode: str
) -> None:
    script = r"""
source "$1"
source <(sed -n '/^deployment_started_probe() {/,/^}/p' "$2")
child=$$
SITE_STACK=stack
RG_SITE=group
cancel_mode="$MODE"
calls=0
CP_WAIT_INTERVAL=0
cp_stack_state() { echo deploying; }
site_tagged_resources() { (( calls < 3 )) || echo resource; }
cp_stack_settle_probe() {
  calls=$((calls + 1))
  SECONDS=$((SECONDS + 2))
  [ "$OPERATION" != Running ] || CP_WAIT_ACTIVE=true
  echo unchanged
  return 1
}
site_cluster_name() { echo cluster; }
az() {
  case "$1 $2 $3" in
    "stack group show") echo /deployments/deployment ;;
    "deployment group show") echo true ;;
    "connectedk8s show "*) echo Connected ;;
  esac
}
cp_wait_progress "site deployment start" 1 deployment_started_probe
"""
    result = subprocess.run(  # noqa: S603
        [
            "/bin/bash",
            "-c",
            script,
            "bash",
            str(COMMANDS / "_site.sh"),
            str(COMMANDS / "cancel-check.sh"),
        ],
        env=os.environ | {"MODE": mode, "OPERATION": operation},
        capture_output=True,
        text=True,
        check=False,
        timeout=10,
    )
    assert result.returncode == expected, result.stdout + result.stderr
    assert ("stalled" in result.stderr) == (expected == 4)


def test_cancel_check_reads_deployment_show_with_warning() -> None:
    script = r"""
source "$1"
source <(sed -n '/^deployment_started_probe() {/,/^}/p' "$2")
child=$$
SITE_STACK=stack
RG_SITE=group
cancel_mode=after-arc
cp_stack_state() { echo deploying; }
site_tagged_resources() { echo resource; }
cp_stack_settle_probe() { return 1; }
site_cluster_name() { echo cluster; }
az() {
  echo "WARNING: Azure notice" >&2
  case "$1 $2 $3" in
    "stack group show") echo /deployments/deployment ;;
    "deployment group show") echo true ;;
    "connectedk8s show "*) echo Connected ;;
  esac
}
deployment_started_probe
"""
    result = subprocess.run(  # noqa: S603
        [
            "/bin/bash",
            "-c",
            script,
            "bash",
            str(COMMANDS / "_site.sh"),
            str(COMMANDS / "cancel-check.sh"),
        ],
        capture_output=True,
        text=True,
        check=False,
        timeout=10,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "Arc connected and cluster configuration started" in result.stdout


@pytest.mark.parametrize("bounded", [False, True])
def test_cancel_check_only_bounds_azure_calls_with_caller_deadline(
    commands: tuple[dict[str, str], Path], bounded: bool
) -> None:
    env, state = commands
    timeout = Path(env["PATH"].split(":")[0]) / "timeout"
    timeout.write_text(
        '#!/usr/bin/env bash\nprintf "%s\\n" "$*" >> "$STATE/timeouts"\n'
        'exec /usr/bin/timeout "$@"\n'
    )
    timeout.chmod(0o755)
    if bounded:
        env["CP_MAX_MINUTES"] = "1"
    else:
        env.pop("CP_MAX_MINUTES", None)
        env.pop("CP_MAX_END_EPOCH", None)
    result = run("cancel-check", env)
    assert result.returncode == 0, result.stdout + result.stderr
    calls = (state / "timeouts").read_text().splitlines()
    assert any(" az " in f" {call} " for call in calls) == bounded
    assert any(re.match(r"--kill-after=1 [1-9][0-9]* bash ", call) for call in calls) == bounded
    if not bounded:
        assert any(call.startswith("--kill-after=1 0 bash ") for call in calls)


def test_cancel_check_cleans_up_after_failed_child(
    commands: tuple[dict[str, str], Path],
) -> None:
    env, state = commands
    result = run("cancel-check", env | {"UP_FAIL": "1"})
    assert result.returncode == 1
    assert (state / "sweeping").exists()
    assert "| deployment started | failed |" in result.stdout
    assert_private(result)


@pytest.mark.parametrize("failure", ["", "site-up", "tier-a-test", "site-down"])
def test_tier_a_run_orders_steps_and_always_removes_run(
    commands: tuple[dict[str, str], Path], failure: str
) -> None:
    env, state = commands
    fake = Path(env["CP_COMMAND_DIR"])
    for step in ("site-up", "tier-a-test", "site-down"):
        (fake / f"{step}.sh").write_text(
            f"""#!/usr/bin/env bash
echo "{step}:$1" >> "$STATE/order"
echo "${{CP_SITE_REMOVE_ON_FAILURE:-unset}}" > "$STATE/{step}.cleanup"
echo "${{CP_SITE_UP_BUDGET_SECONDS:-unset}}" > "$STATE/{step}.budget"
echo "result $1 11111111-2222-3333-4444-555555555555"
[ "${{FAIL_STEP:-}}" != "{step}" ]
"""
        )
    result = run("tier-a-run", env | {"FAIL_STEP": failure})
    assert result.returncode == int(bool(failure)), result.stdout + result.stderr
    order = [line.split(":")[0] for line in (state / "order").read_text().splitlines()]
    expected = ["site-up"]
    if failure != "site-up":
        expected.append("tier-a-test")
    expected.append("site-down")
    if failure == "site-down":
        expected.append("site-down")
    assert order == expected
    for step in set(expected):
        assert (state / f"{step}.cleanup").read_text().strip() == (
            "false" if step == "site-up" else "unset"
        )
        assert (state / f"{step}.budget").read_text().strip() == "unset"
    runs = {line.split(":")[1] for line in (state / "order").read_text().splitlines()}
    assert len(runs) == 1
    assert "| Step | Result | Minutes |" in result.stdout
    assert f"| {failure or 'site-down'} | {'failed' if failure else 'passed'} |" in result.stdout
    assert_private(
        subprocess.CompletedProcess(
            result.args,
            result.returncode,
            re.sub(r"r[0-9a-f]{6}", "<run>", result.stdout),
            result.stderr,
        )
    )


def test_tier_a_run_reuses_supplied_run(
    commands: tuple[dict[str, str], Path],
) -> None:
    env, state = commands
    fake = Path(env["CP_COMMAND_DIR"])
    (fake / "site-up.sh").write_text(
        'mkdir -p "$STATE/sites/$1"\necho "$1" >> "$STATE/deployments"\n'
    )
    for step in ("tier-a-test", "site-down"):
        (fake / f"{step}.sh").write_text('echo "$1" >> "$STATE/steps"\n')
    for _ in range(2):
        result = run("tier-a-run", env | {"CP_RUN_ID": "r123abc"})
        assert result.returncode == 0, result.stdout + result.stderr
    assert (state / "deployments").read_text().splitlines() == ["r123abc", "r123abc"]
    assert [path.name for path in (state / "sites").iterdir()] == ["r123abc"]
    assert (state / "steps").read_text().splitlines() == ["r123abc"] * 4


@pytest.mark.parametrize(("deployment_seconds", "test_limit"), [(0, 5100), (4100, 1000)])
def test_tier_a_run_budgets_keep_the_removal_reserve(
    commands: tuple[dict[str, str], Path], deployment_seconds: int, test_limit: int
) -> None:
    env, _ = commands
    script = (COMMANDS / "tier-a-run.sh").read_text()
    main = script.split("main() {", 1)[1].split("\nexec 3>&1", 1)[0]
    harness = f"""
source "{COMMANDS / "lib.sh"}"
date() {{ printf '100000\\n'; }}
unset SECONDS
SECONDS=0
main() {{{main}
run_step() {{
  echo "$1:$2"
  if [ "$1" = site-up ]; then SECONDS=$((SECONDS + {deployment_seconds})); fi
}}
finish() {{ :; }}
main 0123456-42
echo "deadline:$CP_DEADLINE"
"""
    result = subprocess.run(  # noqa: S603
        ["/bin/bash", "-c", harness],
        env=env | {"CP_MAX_MINUTES": "110", "CP_MAX_END_EPOCH": ""},
        capture_output=True,
        text=True,
        check=True,
        timeout=10,
    )
    limits = dict(line.split(":") for line in result.stdout.splitlines())
    assert int(limits["deadline"]) == 6600
    assert int(limits["site-up"]) == 5100
    assert int(limits["tier-a-test"]) == test_limit
    assert int(limits["site-down"]) - test_limit >= 1500


def test_tier_a_run_passes_effective_site_up_limit(
    commands: tuple[dict[str, str], Path],
) -> None:
    env, state = commands
    (Path(env["CP_COMMAND_DIR"]) / "site-up.sh").write_text(
        'echo "$CP_SITE_UP_BUDGET_SECONDS" > "$STATE/effective-budget"\n'
    )
    script = (COMMANDS / "tier-a-run.sh").read_text()
    run_step = script.split("run_step() {", 1)[1].split("\nfinish()", 1)[0]
    harness = f"""
source "{COMMANDS / "lib.sh"}"
run_step() {{{run_step}
step_grace=120
declare -A results minutes
run_step site-up 320 run version
"""
    subprocess.run(  # noqa: S603
        ["/bin/bash", "-c", harness],
        env=env | {"CP_MAX_MINUTES": "110"},
        capture_output=True,
        text=True,
        check=True,
        timeout=10,
    )
    assert (state / "effective-budget").read_text().strip() == "200"


def test_tier_a_run_passes_test_budget_and_keeps_configuration(
    commands: tuple[dict[str, str], Path],
) -> None:
    env, state = commands
    (Path(env["CP_COMMAND_DIR"]) / "tier-a-test.sh").write_text(
        'echo "$CP_TIER_A_TEST_BUDGET_SECONDS:$TIER_A_TEST_KEEP_CONFIGURATION" '
        '> "$STATE/effective-budget"\n'
    )
    script = (COMMANDS / "tier-a-run.sh").read_text()
    run_step = script.split("run_step() {", 1)[1].split("\nfinish()", 1)[0]
    harness = f"""
source "{COMMANDS / "lib.sh"}"
run_step() {{{run_step}
step_grace=120
declare -A results minutes
run_step tier-a-test 1000 run
"""
    subprocess.run(  # noqa: S603
        ["/bin/bash", "-c", harness],
        env=env | {"CP_MAX_MINUTES": "110"},
        capture_output=True,
        text=True,
        check=True,
        timeout=10,
    )
    assert (state / "effective-budget").read_text().strip() == "880:true"


def test_tier_a_run_skips_step_with_insufficient_budget(
    commands: tuple[dict[str, str], Path],
) -> None:
    env, state = commands
    result = subprocess.run(  # noqa: S603
        [
            "/bin/bash",
            str(ROOT / "deploy.sh"),
            "--subscription",
            "test-subscription",
            "--location",
            "swedencentral",
            "--resource-group",
            "test-group",
            "--log-dir",
            str(state / "logs"),
            "--max-minutes",
            "2",
            "tier-a-run",
            "0123456-42",
        ],
        env=env
        | {
            "CP_RUN_ID": "r123abc",
            "CP_MAX_END_EPOCH": "",
            "CP_TIER_A_TEARDOWN_RESERVE_SECONDS": "0",
        },
        capture_output=True,
        text=True,
        check=False,
        timeout=10,
    )
    assert result.returncode == 75
    assert not (state / "run").exists()
    assert "Remove this run with: ./deploy.sh site-down r123abc" in result.stdout
    assert (
        "RESULT command=tier-a-run status=incomplete exit=75 "
        'resume="CP_RUN_ID=r123abc tier-a-run 0123456-42"'
    ) in result.stdout


def test_tier_a_run_skips_cleanup_below_reserve(commands: tuple[dict[str, str], Path]) -> None:
    env, _ = commands
    script = (COMMANDS / "tier-a-run.sh").read_text()
    main = script.split("main() {", 1)[1].split("\nexec 3>&1", 1)[0]
    finish = script.split("finish() {", 1)[1].split("\nmain()", 1)[0]
    harness = f"""
source "{COMMANDS / "lib.sh"}"
unset SECONDS
SECONDS=0
exec 3>&1
finish() {{{finish}
main() {{{main}
run_step() {{
  echo "step:$1"
  if [ "$1" = site-up ]; then SECONDS=$((SECONDS + 4100)); fi
  if [ "$1" = tier-a-test ]; then SECONDS=$((SECONDS + 1100)); fi
}}
main 0123456-42
"""
    result = subprocess.run(  # noqa: S603
        ["/bin/bash", "-c", harness],
        env=env | {"CP_MAX_MINUTES": "110", "CP_MAX_END_EPOCH": "", "CP_RUN_ID": "r123abc"},
        capture_output=True,
        text=True,
        check=False,
        timeout=10,
    )
    assert result.returncode == 75
    assert "step:site-up" in result.stdout and "step:tier-a-test" in result.stdout
    assert "step:site-down" not in result.stdout
    assert "Remove this run with: ./deploy.sh site-down r123abc" in result.stdout


def test_tier_a_run_preserves_sanitised_output_after_step_timeout(
    commands: tuple[dict[str, str], Path],
) -> None:
    env, state = commands
    fake = Path(env["CP_COMMAND_DIR"])
    (fake / "site-up.sh").write_text(
        f'source "{COMMANDS / "lib.sh"}"\n'
        'mkfifo "$STATE/timeout-pipe"\n'
        '{ echo "deployment phase 11111111-2222-3333-4444-555555555555"; '
        'read -r _ < "$STATE/timeout-pipe"; } | cp_sanitise\n'
    )
    (fake / "site-down.sh").write_text('touch "$STATE/down"\n')
    wrapper = Path(env["PATH"].split(":")[0]) / "timeout"
    wrapper.write_text('#!/bin/bash\nshift 3\nexec /usr/bin/timeout --kill-after=1 1 "$@"\n')
    wrapper.chmod(0o755)

    result = run("tier-a-run", env)

    assert result.returncode == 75, result.stdout + result.stderr
    assert "deployment phase <id>" in result.stdout
    assert "| site-up | failed |" in result.stdout
    assert "| tier-a-test | skipped |" in result.stdout
    assert "| site-down | skipped |" in result.stdout
    assert not (state / "down").exists()
    stdout = re.sub(
        r"Remove this run with: \./deploy\.sh site-down r[0-9a-f]{6}\n", "", result.stdout
    )
    assert_private(
        subprocess.CompletedProcess(result.args, result.returncode, stdout, result.stderr)
    )


def test_tier_a_run_leaves_run_after_term(commands: tuple[dict[str, str], Path]) -> None:
    env, state = commands
    ready = state / "ready-pipe"
    block = state / "block-pipe"
    os.mkfifo(ready)
    os.mkfifo(block)
    fake = Path(env["CP_COMMAND_DIR"])
    (fake / "site-up.sh").write_text(
        'echo "$1" > "$STATE/run"\necho ready > "$STATE/ready-pipe"\n'
        'read -r _ < "$STATE/block-pipe"\n'
    )
    (fake / "site-down.sh").write_text('echo "$1" > "$STATE/down"\n')
    with process_group(
        ["/bin/bash", str(COMMANDS / "tier-a-run.sh"), "0123456-42"],
        env=env | {"CP_RUN_ID": "r123abc", "CP_TIER_A_STEP_GRACE_SECONDS": "1"},
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    ) as process:
        with ready.open() as pipe:
            assert pipe.readline().strip() == "ready"
        process.send_signal(signal.SIGTERM)
        stdout, stderr = process.communicate(timeout=10)
        assert process.returncode == 75, stdout + stderr
    assert not (state / "down").exists()
    assert "Remove this run with: ./deploy.sh site-down r123abc" in stdout
    assert "| site-up | failed |" in stdout
    assert "| site-down | skipped |" in stdout


@pytest.mark.parametrize("ignore_term", [False, True])
def test_dispatcher_stops_tier_a_step(
    commands: tuple[dict[str, str], Path], ignore_term: bool
) -> None:
    env, state = commands
    fake = Path(env["CP_COMMAND_DIR"])
    handler = "''" if ignore_term else "': > \"$STATE/handled\"; exit 0'"
    (fake / "site-up.sh").write_text(
        f"trap {handler} TERM\n"
        'mkfifo "$STATE/fifo"\nexec 3<>"$STATE/fifo"\n'
        'echo $$ > "$STATE/step-pid"\n: > "$STATE/ready"\n'
        "while :; do read -r -t 0.1 -u 3 _ || :; done\n"
    )
    (fake / "site-down.sh").write_text('touch "$STATE/down"\n')
    with process_group(
        [
            "/bin/bash",
            str(ROOT / "deploy.sh"),
            "--subscription",
            "test-subscription",
            "--location",
            "swedencentral",
            "--resource-group",
            "test-group",
            "--log-dir",
            str(state / "logs"),
            "tier-a-run",
            "0123456-42",
        ],
        env=env
        | {
            "CP_RUN_ID": "r123abc",
            "CP_TIER_A_STEP_GRACE_SECONDS": "10" if not ignore_term else "1",
            "CP_STOP_GRACE_SECONDS": "20" if not ignore_term else "5",
        },
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    ) as process:
        deadline = time.monotonic() + 10
        while not (state / "ready").exists() and time.monotonic() < deadline:
            time.sleep(0.01)
        assert (state / "ready").exists()
        pid = int((state / "step-pid").read_text())
        started = time.monotonic()
        process.send_signal(signal.SIGTERM)
        stdout, stderr = process.communicate(timeout=30 if not ignore_term else 10)
        assert process.returncode == 75, stdout + stderr
    process_stat = Path("/proc") / str(pid) / "stat"
    if not ignore_term:
        if process_stat.exists():
            assert process_stat.read_text().split()[2] == "Z", (
                "tier-a-run returned before its step process ended"
            )
        assert (state / "handled").exists(), (
            f"step was killed before its TERM trap ran\nstdout:\n{stdout}\nstderr:\n{stderr}"
        )
    else:
        deadline = time.monotonic() + 2
        while process_stat.exists() and process_stat.read_text().split()[2] != "Z":
            if time.monotonic() >= deadline:
                break
            time.sleep(0.01)
        assert not (state / "handled").exists()
    assert not (state / "down").exists()
    assert "Remove this run with: ./deploy.sh site-down r123abc" in stdout
    assert [line for line in stdout.splitlines() if line.startswith("RESULT ")] == [
        "RESULT command=tier-a-run status=incomplete exit=75 "
        'resume="CP_RUN_ID=r123abc tier-a-run 0123456-42"'
    ]
    if ignore_term:
        assert time.monotonic() - started >= 0.8
        assert not process_stat.exists() or process_stat.read_text().split()[2] == "Z"


def test_cancel_check_sweeps_after_term(commands: tuple[dict[str, str], Path]) -> None:
    env, state = commands
    ready = state / "ready-pipe"
    os.mkfifo(ready)
    os.mkfifo(state / "block-pipe")
    (Path(env["CP_COMMAND_DIR"]) / "site-up.sh").write_text(
        'echo "$1" > "$STATE/run"\ntrap \'touch "$STATE/trapped"\' EXIT\n'
        'echo ready > "$STATE/ready-pipe"\nread -r _ < "$STATE/block-pipe"\n'
    )
    with process_group(
        ["/bin/bash", str(COMMANDS / "cancel-check.sh"), "0123456-42"],
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    ) as process:
        with ready.open() as pipe:
            assert pipe.readline().strip() == "ready"
        process.send_signal(signal.SIGTERM)
        stdout, stderr = process.communicate(timeout=10)
        assert process.returncode == 1, stdout + stderr
    assert (state / "sweeping").exists()
    assert (state / "removed").exists()
    assert not (state / "trapped").exists()
    assert_private(subprocess.CompletedProcess([], 1, stdout, stderr))


@pytest.mark.parametrize("name", ["cancel-check", "tier-a-run"])
def test_run_commands_reject_bad_version_without_starting_children(
    commands: tuple[dict[str, str], Path], name: str
) -> None:
    env, state = commands
    result = subprocess.run(  # noqa: S603
        ["/bin/bash", str(COMMANDS / f"{name}.sh"), "invalid/version"],
        env=env,
        capture_output=True,
        text=True,
        check=False,
        timeout=10,
    )
    assert result.returncode == 3
    assert not (state / "calls").exists()
    assert not (state / "run").exists()
    assert_private(result)


@pytest.mark.parametrize(
    ("name", "launcher"), [("cancel-check", "setsid"), ("tier-a-run", "timeout")]
)
def test_signal_before_child_process_group_exists_does_not_block_cleanup(
    commands: tuple[dict[str, str], Path], name: str, launcher: str
) -> None:
    env, state = commands
    ready = state / "ready-pipe"
    os.mkfifo(ready)
    os.mkfifo(state / "block-pipe")
    wrapper = Path(env["PATH"].split(":")[0]) / launcher
    wrapper.write_text(
        '#!/bin/bash\nif [ ! -f "$STATE/pending" ]; then\n'
        'echo $$ > "$STATE/pending"\necho ready > "$STATE/ready-pipe"\n'
        'read -r _ < "$STATE/block-pipe"\nfi\n'
        f'exec /usr/bin/{launcher} "$@"\n'
    )
    wrapper.chmod(0o755)
    (Path(env["CP_COMMAND_DIR"]) / "site-down.sh").write_text('touch "$STATE/down"\n')
    with process_group(
        ["/bin/bash", str(COMMANDS / f"{name}.sh"), "0123456-42"],
        env=env | {"CP_TIER_A_STEP_GRACE_SECONDS": "1"},
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    ) as process:
        with ready.open() as pipe:
            assert pipe.readline().strip() == "ready"
        process.send_signal(signal.SIGTERM)
        stdout, stderr = process.communicate(timeout=10)
        assert process.returncode == (75 if name == "tier-a-run" else 1), stdout + stderr
    child = Path("/proc") / (state / "pending").read_text().strip() / "stat"
    assert not child.exists() or child.read_text().split()[2] == "Z"
    assert (state / ("sweeping" if name == "cancel-check" else "down")).exists() == (
        name == "cancel-check"
    )
    if name == "tier-a-run":
        stdout = re.sub(r"Remove this run with: \./deploy\.sh site-down r[0-9a-f]{6}\n", "", stdout)
    assert_private(subprocess.CompletedProcess([], 1, stdout, stderr))
