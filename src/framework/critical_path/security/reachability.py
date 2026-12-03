"""Probe network boundaries under section 9.10."""

from __future__ import annotations

import errno
import ipaddress
import json
import os
import re
import socket
import sys
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import TextIO

PROBE_TIMEOUT_SECONDS = 5
MAX_TARGETS = 32

Outcome = str
Connector = Callable[[str, int, float], None]


@dataclass(frozen=True)
class Endpoint:
    host: str
    port: int


def _valid_host(host: str) -> bool:
    try:
        ipaddress.IPv4Address(host)
        return True
    except ipaddress.AddressValueError:
        if len(host) > 253 or not host:
            return False
        name = host[:-1] if host.endswith(".") else host
        return bool(name) and all(
            1 <= len(label) <= 63
            and re.fullmatch(r"[A-Za-z0-9](?:[A-Za-z0-9-]*[A-Za-z0-9])?", label)
            for label in name.split(".")
        )


def _parse_endpoint(value: str) -> Endpoint:
    host, separator, raw_port = value.strip().partition(":")
    if not separator or ":" in raw_port or not raw_port.isdecimal() or not _valid_host(host):
        raise ValueError
    port = int(raw_port)
    if not 1 <= port <= 65535:
        raise ValueError
    return Endpoint(host, port)


def parse_settings(environment: Mapping[str, str]) -> tuple[list[Endpoint], Endpoint]:
    """Validate probe settings under section 9.10 without retaining output addresses."""
    raw_targets = environment.get("PROBE_TARGETS", "")
    raw_control = environment.get("PROBE_CONTROL", "")
    if not raw_targets or not raw_control:
        raise ValueError
    target_values = raw_targets.split(",")
    if not 1 <= len(target_values) <= MAX_TARGETS or any(
        not item.strip() for item in target_values
    ):
        raise ValueError
    return [_parse_endpoint(value) for value in target_values], _parse_endpoint(raw_control)


def _connect(host: str, port: int, timeout: float) -> None:
    with socket.create_connection((host, port), timeout=timeout):
        pass


def _probe(endpoint: Endpoint, connector: Connector) -> Outcome:
    try:
        connector(endpoint.host, endpoint.port, PROBE_TIMEOUT_SECONDS)
    except TimeoutError:
        return "timeout"
    except ConnectionRefusedError:
        return "refused"
    except OSError as error:
        if error.errno == errno.ETIMEDOUT:
            return "timeout"
        if error.errno == errno.ECONNREFUSED:
            return "refused"
        return "unreachable"
    return "connected"


def run(
    targets: list[Endpoint],
    control: Endpoint,
    connector: Connector,
    output: TextIO,
) -> int:
    """Return success only for a reachable control and dropped target traffic."""
    passed = True
    for position, endpoint in enumerate(targets, start=1):
        result = _probe(endpoint, connector)
        print(
            json.dumps(
                {"target": position, "port": endpoint.port, "result": result},
                separators=(",", ":"),
            ),
            file=output,
        )
        passed = passed and result == "timeout"
    control_result = _probe(control, connector)
    print(
        json.dumps(
            {"control": True, "port": control.port, "result": control_result},
            separators=(",", ":"),
        ),
        file=output,
    )
    return 0 if passed and control_result == "connected" else 1


def main() -> int:
    try:
        targets, control = parse_settings(os.environ)
    except ValueError:
        print("Invalid probe settings.")
        return 2
    return run(targets, control, _connect, sys.stdout)


if __name__ == "__main__":
    raise SystemExit(main())
