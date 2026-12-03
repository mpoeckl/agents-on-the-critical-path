from __future__ import annotations

import errno
import io
import json
import socket
from collections.abc import Callable

import pytest
from critical_path.security import reachability


def _connector(outcomes: dict[str, BaseException | None]) -> Callable[..., None]:
    def connect(host: str, port: int, timeout: float) -> None:
        assert port > 0
        assert timeout == 5
        outcome = outcomes[host]
        if outcome is not None:
            raise outcome

    return connect


@pytest.mark.parametrize(
    ("error", "expected"),
    [
        (None, "connected"),
        (TimeoutError(), "timeout"),
        (TimeoutError(), "timeout"),
        (ConnectionRefusedError(), "refused"),
        (OSError(errno.ETIMEDOUT, "timed out"), "timeout"),
        (OSError(errno.ECONNREFUSED, "refused"), "refused"),
        (OSError(errno.ENETUNREACH, "unreachable"), "unreachable"),
        (socket.gaierror(), "unreachable"),
    ],
)
def test_probe_classifies_connection_outcomes(error: BaseException | None, expected: str) -> None:
    assert (
        reachability._probe(
            reachability.Endpoint("example.test", 443), _connector({"example.test": error})
        )
        == expected
    )


def test_run_passes_only_for_control_connection_and_target_timeouts() -> None:
    output = io.StringIO()
    targets = [reachability.Endpoint("one.test", 22), reachability.Endpoint("two.test", 443)]
    control = reachability.Endpoint("control.test", 1433)
    result = reachability.run(
        targets,
        control,
        _connector({"one.test": TimeoutError(), "two.test": TimeoutError(), "control.test": None}),
        output,
    )
    assert result == 0
    rows = [json.loads(line) for line in output.getvalue().splitlines()]
    assert rows == [
        {"target": 1, "port": 22, "result": "timeout"},
        {"target": 2, "port": 443, "result": "timeout"},
        {"control": True, "port": 1433, "result": "connected"},
    ]
    assert "one.test" not in output.getvalue()
    assert "control.test" not in output.getvalue()


@pytest.mark.parametrize(
    ("target_error", "control_error"),
    [
        (None, None),
        (ConnectionRefusedError(), None),
        (OSError(errno.ENETUNREACH, "unreachable"), None),
        (TimeoutError(), ConnectionRefusedError()),
        (TimeoutError(), TimeoutError()),
        (TimeoutError(), OSError(errno.ENETUNREACH, "unreachable")),
    ],
)
def test_run_fails_when_target_or_control_is_not_expected(
    target_error: BaseException | None, control_error: BaseException | None
) -> None:
    output = io.StringIO()
    result = reachability.run(
        [reachability.Endpoint("target.test", 22)],
        reachability.Endpoint("control.test", 1433),
        _connector({"target.test": target_error, "control.test": control_error}),
        output,
    )
    assert result == 1


@pytest.mark.parametrize(
    "environment",
    [
        {},
        {"PROBE_TARGETS": "host.test:22"},
        {"PROBE_CONTROL": "control.test:1433"},
        {"PROBE_TARGETS": "", "PROBE_CONTROL": "control.test:1433"},
        {"PROBE_TARGETS": "host.test:22,", "PROBE_CONTROL": "control.test:1433"},
        {"PROBE_TARGETS": "host.test:22", "PROBE_CONTROL": "control.test"},
        {"PROBE_TARGETS": "host.test:0", "PROBE_CONTROL": "control.test:1433"},
        {"PROBE_TARGETS": "host.test:65536", "PROBE_CONTROL": "control.test:1433"},
        {"PROBE_TARGETS": "2001:db8::1:22", "PROBE_CONTROL": "control.test:1433"},
        {"PROBE_TARGETS": "bad host:22", "PROBE_CONTROL": "control.test:1433"},
        {
            "PROBE_TARGETS": ",".join(f"host{index}.test:22" for index in range(33)),
            "PROBE_CONTROL": "control.test:1433",
        },
    ],
)
def test_invalid_settings_are_rejected(environment: dict[str, str]) -> None:
    with pytest.raises(ValueError):
        reachability.parse_settings(environment)


def test_main_returns_two_for_invalid_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("PROBE_TARGETS", raising=False)
    monkeypatch.delenv("PROBE_CONTROL", raising=False)
    assert reachability.main() == 2
