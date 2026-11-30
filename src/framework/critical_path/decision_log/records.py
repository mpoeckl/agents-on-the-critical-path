"""Audit record models and hash chains for sections 6.3 and 6.4."""

from dataclasses import dataclass
from typing import Any

from critical_path.core.canonical import content_hash


@dataclass(frozen=True, slots=True)
class AuditRecord:
    """An immutable audit record following the contract in section 6.3."""

    chain_id: str
    event_type: str
    zone: str
    correlation_id: str
    actor: dict[str, str]
    versions: dict[str, Any]
    evidence: tuple[str, ...]
    outcome: str
    record_id: str | None = None
    record_sequence: int | None = None
    recorded_at: str | None = None
    occurred_at: str | None = None
    late_entry: bool | None = None
    case_id: str | None = None
    run_id: str | None = None
    decision_id: str | None = None
    version: int | None = None
    action_id: str | None = None
    message_id: str | None = None
    subject_ref: str | None = None
    from_state: str | None = None
    to_state: str | None = None
    report_sequence: int | None = None
    previous_hash: str | None = None
    record_hash: str | None = None

    def to_contract(self) -> dict[str, object]:
        """Return the contract-shaped object with absent optional fields omitted."""
        values: dict[str, object] = {
            "chainId": self.chain_id,
            "eventType": self.event_type,
            "zone": self.zone,
            "correlationId": self.correlation_id,
            "actor": self.actor,
            "versions": self.versions,
            "evidence": list(self.evidence),
            "outcome": self.outcome,
            "previousHash": self.previous_hash,
        }
        optional = {
            "recordId": self.record_id,
            "recordSequence": self.record_sequence,
            "recordedAt": self.recorded_at,
            "occurredAt": self.occurred_at,
            "lateEntry": self.late_entry,
            "caseId": self.case_id,
            "runId": self.run_id,
            "decisionId": self.decision_id,
            "version": self.version,
            "actionId": self.action_id,
            "messageId": self.message_id,
            "subjectRef": self.subject_ref,
            "fromState": self.from_state,
            "toState": self.to_state,
            "reportSequence": self.report_sequence,
            "recordHash": self.record_hash,
        }
        values.update({key: value for key, value in optional.items() if value is not None})
        return values


def chain_id_for(
    action_id: str | None,
    decision_id: str | None,
    case_id: str | None,
    writing_unit: str,
) -> str:
    """Apply the chain precedence in section 6.3."""
    return action_id or decision_id or case_id or f"unit:{writing_unit}"


def record_hash(record: AuditRecord) -> str:
    """Hash the contract record without its database sequence or its own hash."""
    values = record.to_contract()
    values.pop("recordSequence", None)
    values.pop("recordHash", None)
    values["previousHash"] = record.previous_hash
    return content_hash(values)
