"""Extension interfaces for decision processing under section 15.4."""

from typing import Protocol

from critical_path.decision_log._database import Cursor
from critical_path.security.scope import AccessScope


class RuleEvaluator(Protocol):
    """Evaluate the rule sets bound to a proposal version under section 5.2."""

    def evaluate(
        self, proposal: dict[str, object], options: list[dict[str, object]], scope: AccessScope
    ) -> list[dict[str, object]]:
        """Return ruleResults and feasible for each option under section 5.2."""
        ...


class ActionCancellations(Protocol):
    """Cancel actions in the caller's transaction under section 5.5."""

    def cancel_decision(
        self, cursor: Cursor, decision_id: str, *, reason: str, except_option: str | None = None
    ) -> None:
        """Cancel open decision actions except the selected option under section 5.5."""
        ...

    def cancel_version(
        self, cursor: Cursor, decision_id: str, version: int, *, reason: str
    ) -> None:
        """Cancel open actions of a proposal version under section 5.5."""
        ...

    def cancel_case(self, cursor: Cursor, case_id: str, *, reason: str) -> None:
        """Cancel open case actions under section 5.5."""
        ...

    def cancel_decision_type(self, cursor: Cursor, decision_type_id: str, *, reason: str) -> None:
        """Cancel open actions of a decision type under section 5.5."""
        ...
