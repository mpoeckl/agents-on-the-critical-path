"""Tests for the Tier B cluster diagnostic rows."""

# ruff: noqa: S603, S607

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]


def _cluster_rows(mode: str, listing: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [
            "bash",
            "-c",
            f"source scripts/azure-ops.d/_tier_b_site.sh; tier_b_site_cluster_rows {mode}",
        ],
        cwd=ROOT,
        input=listing,
        capture_output=True,
        text=True,
        check=False,
    )


def _listing(items: list[dict[str, object]]) -> str:
    return json.dumps({"items": items})


def test_log_rows_select_first_failures_and_platform_lines_then_tail_in_order() -> None:
    prefix = []
    expected = []
    for index in range(30):
        failure = f"CPU error {index}"
        platform = f"CPU memory {index}"
        prefix.extend([failure, platform, f"ordinary {index}"])
        if index < 25:
            expected.append(failure)
        if index < 15:
            expected.append(platform)
    tail = [f"tail {index}" for index in range(40)]
    tail[0] = "CPU error in tail"
    tail[1] = "CPU memory in tail"

    result = _cluster_rows("log", "\n".join(prefix + tail))

    assert result.returncode == 0
    assert result.stdout.splitlines() == expected + tail


def test_log_rows_mask_and_clean_before_cutting() -> None:
    token = "eyJ" + "a" * 12 + "." + "b" * 12
    identifier = "12345678-1234-1234-1234-123456789abc"
    address = "192.0.2.123"
    encoded = "aB3_" * 14
    long_line = "x " * 150
    result = _cluster_rows("log", f"{token}\t{identifier}|{address}`{encoded}\n{long_line}\n")

    assert result.returncode == 0
    assert result.stdout.splitlines() == ["<token> <id> <ip> <data>", long_line.strip()[:240]]
    assert all(value not in result.stdout for value in (token, identifier, address, encoded))
    assert not any(character in result.stdout for character in "\t|`")


@pytest.mark.parametrize("lines", [[], ["one", "two", "three"], [f"line {i}" for i in range(39)]])
def test_short_log_rows_are_printed_whole(lines: list[str]) -> None:
    result = _cluster_rows("log", "\n".join(lines))

    assert result.returncode == 0
    assert result.stdout.splitlines() == lines


def test_pod_rows_skip_ready_and_succeeded_pods_and_report_failures() -> None:
    result = _cluster_rows(
        "pods",
        _listing(
            [
                {
                    "metadata": {"namespace": "workloads", "name": "ready"},
                    "status": {
                        "phase": "Running",
                        "containerStatuses": [{"ready": True}, {"ready": True}],
                    },
                },
                {
                    "metadata": {"namespace": "workloads", "name": "completed"},
                    "status": {"phase": "Succeeded"},
                },
                {
                    "metadata": {"namespace": "workloads", "name": "init-wait"},
                    "status": {
                        "phase": "Pending",
                        "initContainerStatuses": [
                            {
                                "name": "setup",
                                "state": {
                                    "waiting": {
                                        "reason": "ImagePullBackOff",
                                        "message": "registry is unavailable",
                                    }
                                },
                            }
                        ],
                    },
                },
                {
                    "metadata": {"namespace": "workloads", "name": "crash"},
                    "status": {
                        "phase": "Running",
                        "containerStatuses": [
                            {
                                "name": "worker",
                                "restartCount": 4,
                                "state": {
                                    "waiting": {
                                        "reason": "CrashLoopBackOff",
                                        "message": "process exited",
                                    }
                                },
                                "lastState": {
                                    "terminated": {"exitCode": 137, "reason": "OOMKilled"}
                                },
                            }
                        ],
                    },
                },
                {
                    "metadata": {"namespace": "workloads", "name": "terminated"},
                    "status": {
                        "phase": "Failed",
                        "containerStatuses": [
                            {
                                "name": "worker",
                                "restartCount": 3,
                                "state": {
                                    "terminated": {
                                        "exitCode": 42,
                                        "reason": "Error",
                                        "message": "terminated diagnostic must be suppressed",
                                    }
                                },
                            }
                        ],
                    },
                },
                {
                    "metadata": {"namespace": "workloads", "name": "unschedulable"},
                    "status": {
                        "phase": "Pending",
                        "conditions": [
                            {
                                "type": "PodScheduled",
                                "status": "False",
                                "message": "no nodes match the requested resources",
                            }
                        ],
                    },
                },
            ]
        ),
    )

    assert result.returncode == 0, result.stderr
    assert "terminated diagnostic must be suppressed" not in result.stdout
    assert "terminated diagnostic must be suppressed" not in result.stderr
    rows = [line.split("\t") for line in result.stdout.splitlines()]
    assert rows == [
        [
            "workloads/init-wait",
            "Pending",
            "setup: ImagePullBackOff",
            "registry is unavailable",
        ],
        [
            "workloads/crash",
            "Running",
            "worker: CrashLoopBackOff (restarts 4, last exit 137 OOMKilled)",
            "process exited",
        ],
        [
            "workloads/terminated",
            "Failed",
            "worker: Error (exit 42, restarts 3)",
            "-",
        ],
        [
            "workloads/unschedulable",
            "Pending",
            "-",
            "no nodes match the requested resources",
        ],
    ]


@pytest.mark.parametrize(
    ("mode", "items", "expected"),
    [
        (
            "flux",
            [
                {
                    "kind": "Kustomization",
                    "metadata": {"namespace": "workloads", "name": "safe"},
                    "status": {
                        "conditions": [
                            {
                                "type": "Ready",
                                "status": "False",
                                "reason": "BuildFailed",
                                "message": "failed safely",
                            }
                        ]
                    },
                },
                {
                    "kind": "HelmRelease",
                    "metadata": {"namespace": "workloads", "name": "unsafe"},
                    "status": {
                        "conditions": [
                            {
                                "type": "Ready",
                                "status": "False",
                                "reason": "unsafe reason",
                                "message": "failed",
                            }
                        ]
                    },
                },
            ],
            [
                "Kustomization workloads/safe\tFalse BuildFailed\tfailed safely",
                "HelmRelease workloads/unsafe\tFalse withheld\tfailed",
            ],
        ),
        (
            "pods",
            [
                {
                    "metadata": {"namespace": "workloads", "name": "safe"},
                    "status": {"phase": "Pending", "reason": "Unschedulable"},
                },
                {
                    "metadata": {"namespace": "workloads", "name": "unsafe"},
                    "status": {"phase": "Pending", "reason": "unsafe reason"},
                },
            ],
            [
                "workloads/safe\tPending\tUnschedulable\t-",
                "workloads/unsafe\tPending\twithheld\t-",
            ],
        ),
        (
            "events",
            [
                {
                    "metadata": {
                        "creationTimestamp": "2026-12-09T17:00:00Z",
                    },
                    "reason": "FailedScheduling",
                    "message": "no available nodes",
                    "involvedObject": {
                        "kind": "Pod",
                        "namespace": "workloads",
                        "name": "safe",
                    },
                },
                {
                    "metadata": {
                        "creationTimestamp": "2026-12-09T17:01:00Z",
                    },
                    "reason": "unsafe reason",
                    "message": "image pull failed",
                    "involvedObject": {
                        "kind": "Pod",
                        "namespace": "workloads",
                        "name": "unsafe",
                    },
                },
            ],
            [
                "2026-12-09T17:00:00Z\tPod workloads/safe\tFailedScheduling\t1\tno available nodes",
                "2026-12-09T17:01:00Z\tPod workloads/unsafe\twithheld\t1\timage pull failed",
            ],
        ),
    ],
)
def test_diagnostic_reasons_preserve_safe_values_and_withhold_unsafe_values(
    mode: str, items: list[dict[str, object]], expected: list[str]
) -> None:
    result = _cluster_rows(mode, _listing(items))

    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines() == expected


def test_flux_rows_skip_suspended_and_ready_objects_and_mark_missing_conditions_unknown() -> None:
    result = _cluster_rows(
        "flux",
        _listing(
            [
                {
                    "kind": "Kustomization",
                    "metadata": {"namespace": "flux-system", "name": "suspended"},
                    "spec": {"suspend": True},
                    "status": {"conditions": []},
                },
                {
                    "kind": "HelmRelease",
                    "metadata": {"namespace": "workloads", "name": "ready"},
                    "status": {"conditions": [{"type": "Ready", "status": "True"}]},
                },
                {
                    "kind": "OCIRepository",
                    "metadata": {"namespace": "flux-system", "name": "unknown"},
                    "status": {},
                },
            ]
        ),
    )

    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines() == [
        "OCIRepository flux-system/unknown\tUnknown -\t-",
    ]


@pytest.mark.parametrize(
    "conditions",
    [
        {"Ready": "bad"},
        ["bad"],
    ],
)
def test_flux_rows_malformed_conditions_print_unknown_without_traceback(
    conditions: object,
) -> None:
    result = _cluster_rows(
        "flux",
        _listing(
            [
                {
                    "kind": "Kustomization",
                    "metadata": {"namespace": "flux-system", "name": "malformed"},
                    "status": {"conditions": conditions},
                }
            ]
        ),
    )

    assert result.returncode == 0, result.stderr
    assert "Traceback" not in result.stderr
    assert result.stdout.splitlines() == ["Kustomization flux-system/malformed\tUnknown -\t-"]


def test_event_rows_keep_latest_twenty_and_accept_regarding_and_note() -> None:
    events: list[dict[str, object]] = []
    for index in range(23):
        timestamp = f"2026-12-09T17:{index:02d}:00Z"
        event: dict[str, object] = {
            "metadata": {"creationTimestamp": timestamp},
            "reason": "WarningReason",
            "count": index + 1,
        }
        if index % 3 == 0:
            event["lastTimestamp"] = timestamp
        elif index % 3 == 1:
            event["eventTime"] = timestamp
        if index == 22:
            event["regarding"] = {
                "kind": "HelmRelease",
                "namespace": "workloads",
                "name": "release",
            }
            event["note"] = "latest warning"
        else:
            event["involvedObject"] = {
                "kind": "Pod",
                "namespace": "workloads",
                "name": f"pod-{index:02d}",
            }
            event["message"] = f"warning-{index:02d}"
        events.append(event)

    result = _cluster_rows("events", _listing(events))

    assert result.returncode == 0, result.stderr
    rows = [line.split("\t") for line in result.stdout.splitlines()]
    assert len(rows) == 20
    assert [row[0] for row in rows] == [f"2026-12-09T17:{index:02d}:00Z" for index in range(3, 23)]
    assert rows[0][1:] == ["Pod workloads/pod-03", "WarningReason", "4", "warning-03"]
    assert rows[-1][1:] == [
        "HelmRelease workloads/release",
        "WarningReason",
        "23",
        "latest warning",
    ]


@pytest.mark.parametrize(
    "listing",
    [
        "not JSON",
        "null",
        "[]",
        '{"kind":"Pod","metadata":{"namespace":"workloads","name":"single"}}',
        '{"items":null}',
        '{"items":1}',
        '{"items":"text"}',
        '{"items":["not an object",null,3]}',
    ],
)
def test_invalid_cluster_listing_prints_nothing(listing: str) -> None:
    result = _cluster_rows("pods", listing)

    assert result.returncode == 0, result.stderr
    assert result.stderr == ""
    assert result.stdout == ""
