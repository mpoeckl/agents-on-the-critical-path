"""Decision type switches in the caller's transaction, sections 5.5 and 13.4."""

from dataclasses import dataclass
from typing import Any

from critical_path.core.clock import Clock, utc_timestamp
from critical_path.core.errors import ContentFreeError
from critical_path.decision_log._database import Cursor
from critical_path.decision_log.records import AuditRecord
from critical_path.decision_log.writer import AuditWriter

from . import cases, events
from .interfaces import ActionCancellations


@dataclass(frozen=True, slots=True)
class Switches:
    """The switches in force for a decision type under section 13.4."""

    agent_step: bool
    r3: bool
    intake: bool
    suspended: bool

    def __post_init__(self) -> None:
        """Reject non-boolean values under the decision type contract."""
        if any(
            type(value) is not bool
            for value in (self.agent_step, self.r3, self.intake, self.suspended)
        ):
            raise ContentFreeError("refused:invalid-arguments")


def get(cursor: Cursor, decision_type: dict[str, Any], *, lock: bool = False) -> Switches:
    """Return recorded switches or the current released defaults, section 13.4."""
    query = (
        "SELECT agent_step, r3, intake, suspended FROM ops.[switch] WITH (HOLDLOCK) "
        "WHERE decision_type_id = ?"
        if lock
        else "SELECT agent_step, r3, intake, suspended FROM ops.[switch] WHERE decision_type_id = ?"
    )
    row = cursor.execute(query, decision_type["id"]).fetchone()
    if row is not None:
        return Switches(*(bool(value) for value in row))
    defaults = decision_type["switches"]
    return Switches(
        defaults["agentStep"], defaults["r3"], defaults["intake"], defaults["suspended"]
    )


def set(
    cursor: Cursor,
    writer: AuditWriter,
    clock: Clock,
    decision_type: dict[str, Any],
    switches: Switches,
    cancellations: ActionCancellations,
    actor: dict[str, str],
    correlation_id: str,
) -> Switches:
    """Record a switch change and cancel R3 actions atomically, sections 5.5 and 13.4."""
    type_id = decision_type["id"]
    row = cursor.execute(
        "SELECT agent_step, r3, intake, suspended FROM ops.[switch] WITH (UPDLOCK, HOLDLOCK) "
        "WHERE decision_type_id = ?",
        type_id,
    ).fetchone()
    if row is None:
        defaults = decision_type["switches"]
        previous = Switches(
            defaults["agentStep"], defaults["r3"], defaults["intake"], defaults["suspended"]
        )
    else:
        previous = Switches(*(bool(value) for value in row))
    if switches == previous:
        return previous
    timestamp = utc_timestamp(clock.now())
    values = (switches.agent_step, switches.r3, switches.intake, switches.suspended, timestamp)
    if row is None:
        cursor.execute(
            "INSERT INTO ops.[switch] "
            "(agent_step, r3, intake, suspended, updated_at, decision_type_id) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            *values,
            type_id,
        )
    else:
        cursor.execute(
            "UPDATE ops.[switch] SET agent_step = ?, r3 = ?, intake = ?, suspended = ?, "
            "updated_at = ? WHERE decision_type_id = ?",
            *values,
            type_id,
        )
    if previous.r3 and not switches.r3:
        cancellations.cancel_decision_type(cursor, type_id, reason="r3-switched-off")
    audit_actor = cases.audit_actor(cursor, actor)
    for name, old, new in (
        ("agent-step", previous.agent_step, switches.agent_step),
        ("r3", previous.r3, switches.r3),
        ("intake", previous.intake, switches.intake),
        ("suspended", previous.suspended, switches.suspended),
    ):
        if old != new:
            events.record(
                cursor,
                writer,
                AuditRecord(
                    chain_id="unit:decision-service",
                    event_type="config.switched",
                    zone="local",
                    correlation_id=correlation_id,
                    actor=audit_actor,
                    versions={"decisionType": f"{type_id}@{decision_type['version']}"},
                    evidence=(),
                    outcome=f"switched:{name}-{'on' if new else 'off'}",
                ),
                unit="decision-service",
            )
    return switches
