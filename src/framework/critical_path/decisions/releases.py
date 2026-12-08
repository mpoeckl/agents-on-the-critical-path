"""Record immutable configuration releases under sections 5.2 and 13.4."""

import re
from collections.abc import Mapping, Sequence
from contextlib import ExitStack, closing
from dataclasses import dataclass, fields, is_dataclass
from typing import Any

from critical_path.agents.definitions import WorkflowDefinition
from critical_path.core.canonical import content_hash
from critical_path.core.clock import Clock, utc_timestamp
from critical_path.core.errors import ContentFreeError
from critical_path.core.ids import IdPrefix, new_id
from critical_path.decision_log import evidence
from critical_path.decision_log._database import Connection, Cursor
from critical_path.decision_log.records import AuditRecord
from critical_path.decision_log.writer import AuditWriter
from critical_path.decisions import events, supersession
from critical_path.decisions.interfaces import ActionCancellations
from critical_path.rules.releases import RuleSetRelease, _semantic_version_key

_UNIQUE_ERROR = re.compile(r"\b(?:2601|2627)\b")


def lock_configuration(cursor: Cursor) -> None:
    """Serialise release recordings under sections 5.2 and 13.4."""
    row = cursor.execute(
        """DECLARE @result int;
           EXEC @result = sys.sp_getapplock @Resource = 'ops.config_release',
                @LockMode = 'Exclusive', @LockOwner = 'Transaction', @LockTimeout = 10000;
           SELECT @result"""
    ).fetchone()
    if row is None or not isinstance(row[0], int) or row[0] < 0:
        raise ContentFreeError("refused:database-error")


@dataclass(frozen=True, slots=True)
class Release:
    """An immutable configuration release under section 13.4."""

    kind: str
    identifier: str
    version: str
    applies_to: str
    content_hash: str

    @property
    def reference(self) -> str:
        """Return the version reference recorded under section 13.4."""
        return f"{self.identifier}@{self.version}"


def _json_value(value: Any) -> Any:
    if is_dataclass(value) and not isinstance(value, type):
        return {field.name: _json_value(getattr(value, field.name)) for field in fields(value)}
    if isinstance(value, Mapping):
        return {key: _json_value(item) for key, item in value.items()}
    if isinstance(value, (tuple, list)):
        return [_json_value(item) for item in value]
    return value


def releases_of(
    decision_types: Mapping[tuple[str, int], dict[str, Any]],
    rule_sets: Mapping[tuple[str, str], RuleSetRelease],
    workflow_definitions: Mapping[tuple[str, int], WorkflowDefinition],
) -> list[Release]:
    """Hash the loaded configuration in release order under sections 5.2 and 13.4."""
    result = []
    for (identifier, version), decision_type in sorted(decision_types.items()):
        result.append(
            Release(
                "decision-type",
                identifier,
                str(version),
                decision_type.get("appliesTo", "new-proposals"),
                content_hash(_json_value(decision_type)),
            )
        )
    for (rule_identifier, rule_version), rule_set in sorted(
        rule_sets.items(),
        key=lambda entry: (entry[0][0], _semantic_version_key(entry[0][1]), entry[0][1]),
    ):
        result.append(
            Release(
                "rule-set",
                rule_identifier,
                rule_version,
                rule_set.applies_to,
                content_hash(_json_value(rule_set)),
            )
        )
    for (identifier, version), workflow in sorted(workflow_definitions.items()):
        result.append(
            Release(
                "workflow",
                identifier,
                str(version),
                workflow.applies_to,
                content_hash(_json_value(workflow)),
            )
        )
    return result


def _earlier(reference: object, release: Release) -> bool:
    if not isinstance(reference, str):
        return False
    identifier, separator, version = reference.rpartition("@")
    if not separator or identifier != release.identifier:
        return False
    try:
        if release.kind == "rule-set":
            return _semantic_version_key(version) < _semantic_version_key(release.version)
        if not version.isascii() or not version.isdecimal() or int(version) < 1:
            return False
        return int(version) < int(release.version)
    except ValueError:
        return False


def _matches(versions: dict[str, Any], release: Release) -> bool:
    if release.kind == "rule-set":
        references = versions.get("ruleSets")
        return isinstance(references, list) and any(
            _earlier(reference, release) for reference in references
        )
    field = "decisionType" if release.kind == "decision-type" else "workflow"
    return _earlier(versions.get(field), release)


def superseded_by_release(cursor: Cursor, versions: dict[str, Any]) -> bool:
    """Check a proposal against open-decision releases after locking its case, section 5.2."""
    rows = cursor.execute(
        "SELECT kind, identifier, version FROM ops.config_release WHERE applies_to = ?",
        "open-decisions",
    ).fetchall()
    return any(
        _matches(
            versions,
            Release(str(kind), str(identifier), str(version), "open-decisions", ""),
        )
        for kind, identifier, version in rows
    )


def _supersede_open(
    cursor: Cursor,
    writer: AuditWriter,
    clock: Clock,
    release: Release,
    cancellations: ActionCancellations,
) -> None:
    rows = cursor.execute(
        "SELECT d.decision_id, p.evidence_hash FROM ops.decision AS d "
        "JOIN ops.proposal_version AS p ON p.decision_id = d.decision_id "
        "AND p.version = d.current_version AND p.status = 'current' "
        "WHERE d.state IN ('Proposed', 'AwaitingDecision', 'Approved', 'HandedOff') "
        "AND NOT EXISTS (SELECT 1 FROM ops.handoff AS h "
        "JOIN ops.readback_candidate AS rc ON rc.handoff_id = h.handoff_id "
        "WHERE h.decision_id = d.decision_id AND h.version = d.current_version) "
        "AND NOT EXISTS (SELECT 1 FROM ops.handoff AS h "
        "JOIN ops.reconciliation AS r ON r.handoff_id = h.handoff_id "
        "WHERE h.decision_id = d.decision_id AND h.version = d.current_version) "
        "ORDER BY d.case_id, d.decision_id"
    ).fetchall()
    for decision_id, evidence_hash in rows:
        item = evidence.get(cursor, str(evidence_hash))
        if (
            item is None
            or not isinstance(item.content, dict)
            or not isinstance(item.content.get("versions"), dict)
        ):
            raise ContentFreeError("refused:database-error")
        if _matches(item.content["versions"], release):
            supersession.supersede_with_cursor(
                cursor,
                decision_id=str(decision_id),
                reason="supersession",
                writer=writer,
                clock=clock,
                cancellations=cancellations,
            )


def _recorded_hash(cursor: Cursor, release: Release) -> object | None:
    row = cursor.execute(
        "SELECT content_hash FROM ops.config_release WITH (UPDLOCK, HOLDLOCK) "
        "WHERE kind = ? AND identifier = ? AND version = ?",
        release.kind,
        release.identifier,
        release.version,
    ).fetchone()
    return row[0] if row is not None else None


def _check_hash(recorded: object, release: Release) -> None:
    if recorded != release.content_hash:
        raise ContentFreeError("refused:release-changed")


def record_releases(
    connection: Connection,
    writer: AuditWriter,
    clock: Clock,
    releases: Sequence[Release],
    *,
    cancellations: ActionCancellations,
) -> int:
    """Record each release and its supersessions atomically under sections 5.2 and 13.4."""
    count = 0
    for release in releases:
        cursors = ExitStack()
        try:
            cursor = cursors.enter_context(closing(connection.cursor()))  # type: ignore[type-var]
            lock_configuration(cursor)
            recorded = _recorded_hash(cursor, release)
            if recorded is not None:
                _check_hash(recorded, release)
                connection.commit()
                continue
            if release.applies_to == "open-decisions":
                # Lock the case key range before writing the release, as submissions lock a case
                # before reading releases. This also covers cases created during this transaction.
                cursor.execute(
                    "SELECT case_id FROM ops.[case] WITH (UPDLOCK, HOLDLOCK) ORDER BY case_id"
                ).fetchall()
            try:
                cursor.execute(
                    "INSERT INTO ops.config_release "
                    "(kind, identifier, version, applies_to, content_hash, released_at) "
                    "VALUES (?, ?, ?, ?, ?, ?)",
                    release.kind,
                    release.identifier,
                    release.version,
                    release.applies_to,
                    release.content_hash,
                    utc_timestamp(clock.now()),
                )
            except Exception as error:
                if getattr(error, "native_error", None) not in (2601, 2627) and not (
                    _UNIQUE_ERROR.search(str(error))
                ):
                    raise
                connection.rollback()
                cursors.close()
                cursor = cursors.enter_context(closing(connection.cursor()))  # type: ignore[type-var]
                lock_configuration(cursor)
                recorded = _recorded_hash(cursor, release)
                if recorded is None:
                    raise
                _check_hash(recorded, release)
                connection.commit()
                continue
            if release.applies_to == "open-decisions":
                _supersede_open(cursor, writer, clock, release, cancellations)
            key = {
                "decision-type": "decisionType",
                "rule-set": "ruleSets",
                "workflow": "workflow",
            }[release.kind]
            versions: dict[str, Any] = {
                key: [release.reference] if release.kind == "rule-set" else release.reference
            }
            events.record(
                cursor,
                writer,
                AuditRecord(
                    chain_id="unit:decision-service",
                    event_type="config.released",
                    zone="local",
                    correlation_id=new_id(IdPrefix.CORRELATION),
                    actor={"type": "workload", "ref": "decision-service"},
                    versions=versions,
                    evidence=(),
                    outcome=f"released:{release.applies_to}",
                ),
                unit="decision-service",
            )
            connection.commit()
            count += 1
        except Exception:
            connection.rollback()
            raise
        finally:
            cursors.close()
    return count
