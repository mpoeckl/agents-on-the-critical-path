"""Verify recovery eligibility and locking under sections 4.15 and 11.2."""

from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any

import pytest
from critical_path.agents import intake
from critical_path.core.clock import ManualClock
from critical_path.core.errors import ContentFreeError


@pytest.mark.parametrize("recheck", [None, ("case", "hello", '["subject"]')])
def test_recovery_rechecks_under_lock_and_skips_changed_runs(monkeypatch, recheck) -> None:
    events: list[str] = []

    class Cursor:
        def execute(self, query: str, *args: Any) -> "Cursor":
            events.append("recheck" if "AND r.run_id = ?" in query else "scan")
            return self

        def fetchall(self) -> list[tuple[str]]:
            return [("run",)]

        def fetchone(self) -> Any:
            return recheck

        def close(self) -> None:
            pass

    class Connection:
        def cursor(self) -> Cursor:
            return Cursor()

        def close(self) -> None:
            pass

    definition = SimpleNamespace(workflow="hello", version=1)
    monkeypatch.setattr(
        intake, "_run_lock", lambda factory, run_id: events.append("lock") or object()
    )
    monkeypatch.setattr(intake, "_release_lock", lambda lock, run_id: events.append("release"))
    monkeypatch.setattr(intake, "execute_run", lambda **kwargs: events.append("resume"))
    registration = SimpleNamespace(renew_token=lambda run_id: events.append("renew") or "token")
    count = intake.resume_unfinished(
        connection_factory=Connection,
        registration=registration,
        gateway=SimpleNamespace(),
        definitions={("hello", 1): definition},
        decision_types={},
        clock=ManualClock(datetime(2026, 1, 1, tzinfo=UTC)),
    )
    assert events == (
        ["scan", "lock", "recheck", "release"]
        if recheck is None
        else ["scan", "lock", "recheck", "renew", "resume", "release"]
    )
    assert count == (0 if recheck is None else 1)


def test_recovery_continues_after_one_run_fails_and_skips_busy_run(monkeypatch) -> None:
    events: list[str] = []

    class Cursor:
        def execute(self, query: str, *args: Any) -> "Cursor":
            return self

        def fetchall(self) -> list[tuple[str]]:
            return [("busy",), ("failed",), ("later",)]

        def fetchone(self) -> tuple[str, str, str]:
            return ("case", "hello", '["subject"]')

        def close(self) -> None:
            pass

    class Connection:
        def cursor(self) -> Cursor:
            return Cursor()

        def close(self) -> None:
            pass

    def lock(factory: Any, run_id: str) -> object | None:
        events.append("lock:" + run_id)
        return None if run_id == "busy" else run_id

    def renew(run_id: str) -> str:
        events.append("renew:" + run_id)
        if run_id == "failed":
            raise ContentFreeError("registration-unavailable")
        return "token"

    monkeypatch.setattr(intake, "_run_lock", lock)
    monkeypatch.setattr(
        intake, "_release_lock", lambda lock, run_id: events.append("release:" + run_id)
    )
    monkeypatch.setattr(
        intake, "execute_run", lambda **kwargs: events.append("resume:" + kwargs["_resume_run_id"])
    )
    count = intake.resume_unfinished(
        connection_factory=Connection,
        registration=SimpleNamespace(renew_token=renew),
        gateway=SimpleNamespace(),
        definitions={("hello", 1): SimpleNamespace(workflow="hello", version=1)},
        decision_types={},
        clock=ManualClock(datetime(2026, 1, 1, tzinfo=UTC)),
    )
    assert count == 1
    assert events == [
        "lock:busy",
        "lock:failed",
        "renew:failed",
        "release:failed",
        "lock:later",
        "renew:later",
        "resume:later",
        "release:later",
    ]
