from datetime import UTC, datetime

import pytest
from critical_path.core.errors import ContentFreeError
from critical_path.decisions.recheck import _make_handoff


def test_handoff_never_uses_ai_origin_values() -> None:
    proposal = {
        "decisionId": "dc-1",
        "version": 1,
        "contentHash": "hash",
        "inputSnapshot": {"baseVersions": [{"object": "record:1", "version": "7"}]},
        "options": [
            {
                "optionId": "option-1",
                "feasible": True,
                "values": [
                    {
                        "name": "plannedEffort",
                        "value": 6,
                        "origin": "ai",
                        "source": "model",
                    }
                ],
                "ruleResults": [],
            }
        ],
    }

    with pytest.raises(ContentFreeError, match="recheck-failed"):
        _make_handoff(
            proposal,
            {"handoffTemplate": [{"field": "effort", "optionValue": "plannedEffort"}]},
            handoff_id="ho-1",
            unit="unit-a",
            option_id="option-1",
            issued_at=datetime(2026, 11, 30, 15, tzinfo=UTC),
            acknowledgements=[],
        )
