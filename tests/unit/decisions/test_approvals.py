"""Approval requirement evaluation under sections 5.2 and 10.3."""

import json
from datetime import UTC, datetime, timedelta

from critical_path.decisions.approvals import _requirements_met

NOW = datetime(2026, 12, 1, tzinfo=UTC)
APPROVALS = [{"optionId": "option-a", "role": "Approver", "scope": "unit-1"}]
CONSENTS = [{"optionId": "option-a", "role": "Reviewer", "scope": "unit-1"}]


class QuorumCursor:
    def __init__(self, records: list[tuple[str, str, dict[str, str], str, datetime]]) -> None:
        self.records = records
        self.row: tuple[object, ...] | None = None

    def execute(self, query: str, *parameters: object) -> "QuorumCursor":
        if "required_approvals" in query:
            self.row = (json.dumps(APPROVALS), json.dumps(CONSENTS))
        else:
            cutoff = datetime.fromisoformat(str(parameters[-1]).replace("Z", "+00:00"))
            self.row = None
            self.records = [record for record in self.records if record[-1] > cutoff]
        return self

    def fetchone(self) -> tuple[object, ...] | None:
        return self.row

    def fetchall(self) -> list[tuple[object, ...]]:
        return [
            (option, kind, json.dumps(requirement), actor, valid_until)
            for option, kind, requirement, actor, valid_until in self.records
        ]


def record(
    option: str, kind: str, requirement: dict[str, str], actor: str, expires: datetime
) -> tuple[str, str, dict[str, str], str, datetime]:
    return option, kind, requirement, actor, expires


def test_quorum_requires_same_option_and_distinct_people() -> None:
    cursor = QuorumCursor(
        [
            record("option-a", "approval", APPROVALS[0], "person-a", NOW + timedelta(hours=1)),
            record("option-b", "consent", CONSENTS[0], "person-b", NOW + timedelta(hours=1)),
        ]
    )
    assert _requirements_met(cursor, "decision", 1, NOW) is None

    cursor.records = [
        record("option-a", "approval", APPROVALS[0], "person-a", NOW + timedelta(hours=1)),
        record("option-a", "consent", CONSENTS[0], "person-a", NOW + timedelta(hours=1)),
    ]
    assert _requirements_met(cursor, "decision", 1, NOW) is None

    cursor.records[1] = record(
        "option-a", "consent", CONSENTS[0], "person-b", NOW + timedelta(hours=1)
    )
    assert _requirements_met(cursor, "decision", 1, NOW) == "option-a"


def test_expired_or_replaced_approvals_do_not_satisfy_requirements() -> None:
    cursor = QuorumCursor(
        [
            record("option-a", "approval", APPROVALS[0], "person-a", NOW - timedelta(seconds=1)),
            record("option-a", "consent", CONSENTS[0], "person-b", NOW + timedelta(hours=1)),
        ]
    )
    assert _requirements_met(cursor, "decision", 1, NOW) is None
