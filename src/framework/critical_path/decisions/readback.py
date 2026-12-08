"""Poll and reconcile system-of-record changes under section 5.4."""

import json
import uuid
from collections.abc import Mapping
from contextlib import ExitStack, closing
from datetime import datetime, timedelta
from typing import Any, cast

from critical_path.connectors import CommittedChange, ConnectorClient, MatchRule
from critical_path.core.canonical import canonical_json
from critical_path.core.clock import ManualClock, utc_timestamp
from critical_path.core.errors import ContentFreeError
from critical_path.decision_log import evidence
from critical_path.decision_log._database import Connection, Cursor
from critical_path.decision_log.records import AuditRecord
from critical_path.decision_log.writer import AuditWriter
from critical_path.decisions import cases, events
from critical_path.decisions.handoffs import invalidate
from critical_path.decisions.interfaces import ActionCancellations
from critical_path.decisions.reconciliation import (
    ReconciliationOutcome,
    attribute_late_candidates,
    classify,
)
from critical_path.decisions.supersession import supersede, supersede_dependants
from critical_path.decisions.transitions import (
    DecisionState,
    LockedDecision,
    transition_command,
)


def _json(value: object) -> str:
    return canonical_json(value).decode("utf-8")


def _database_time(value: object) -> datetime:
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        raise ContentFreeError("refused:database-error")
    return value


def _handed_off_guard(_cursor: Cursor, locked: LockedDecision) -> None:
    if locked.state != DecisionState.HANDED_OFF:
        raise ContentFreeError("state-conflict")


def _configuration(
    proposal: dict[str, Any], *, decision_types: Mapping[tuple[str, int], dict[str, Any]]
) -> dict[str, Any]:
    reference = proposal.get("versions", {}).get("decisionType")
    if not isinstance(reference, str):
        raise ContentFreeError("refused:database-error")
    name, separator, raw_version = reference.rpartition("@")
    if not separator or not raw_version.isdigit():
        raise ContentFreeError("refused:database-error")
    config = decision_types.get((name, int(raw_version)))
    if config is None:
        raise ContentFreeError("refused:database-error")
    return config


def _candidate_records(cursor: Cursor, handoff_id: str) -> list[dict[str, Any]]:
    rows = cursor.execute(
        "SELECT DISTINCT evidence_hash FROM ops.readback_candidate WHERE handoff_id = ?",
        handoff_id,
    ).fetchall()
    result = []
    for row in rows:
        item = evidence.get(cursor, str(row[0]))
        if item is None or not isinstance(item.content, dict):
            raise ContentFreeError("refused:database-error")
        result.append(item.content)
    return result


def _persist_candidates(
    cursor: Cursor,
    writer: AuditWriter,
    *,
    handoff_id: str,
    decision_id: str,
    case_id: str,
    correlation_id: str,
    version: int,
    sequence: int,
    unit: str,
    objects: set[str],
    candidates: list[CommittedChange],
    proposal: dict[str, Any],
    config: dict[str, Any],
    now: datetime,
) -> tuple[str, ...]:
    saved: list[str] = []
    for candidate in candidates:
        object_ids = {field.object for field in candidate.changed_fields if field.object in objects}
        if not object_ids:
            continue
        found = cursor.execute(
            "SELECT object_id, evidence_hash FROM ops.readback_candidate "
            "WHERE handoff_id = ? AND commit_ref = ?",
            handoff_id,
            candidate.commit_ref,
        ).fetchall()
        already = {str(row[0]) for row in found}
        if object_ids <= already:
            continue
        if found:
            evidence_hash = str(found[0][1])
        else:
            retention = config["retention"]
            days = retention.get("kinds", {}).get("readback", retention["days"])
            evidence_hash = evidence.put(
                cursor,
                content=candidate.to_contract(),
                kind="readback",
                data_class=proposal["label"]["dataClass"],
                access_attributes={
                    "unit": unit,
                    "restrictions": proposal["label"]["restrictions"],
                },
                case_id=case_id,
                decision_type=config["id"],
                retention_rule=retention["rule"],
                retain_until=now + timedelta(days=days),
            )
        for object_id in sorted(object_ids - already):
            cursor.execute(
                "INSERT INTO ops.readback_candidate "
                "(handoff_id, object_id, commit_ref, evidence_hash, observed_at) "
                "VALUES (?, ?, ?, ?, ?)",
                handoff_id,
                object_id,
                candidate.commit_ref,
                evidence_hash,
                utc_timestamp(now),
            )
        versions = proposal.get("versions")
        if not isinstance(versions, dict):
            raise ContentFreeError("refused:database-error")
        events.record(
            cursor,
            writer,
            AuditRecord(
                chain_id=decision_id,
                event_type="readback.observed",
                zone="local",
                correlation_id=correlation_id,
                case_id=case_id,
                decision_id=decision_id,
                version=version,
                actor={"type": "workload", "ref": "decision-service"},
                versions=versions,
                evidence=(evidence_hash,),
                outcome="observed",
            ),
            unit="decision-service",
            state_sequence=sequence,
            handoff_id=handoff_id,
        )
        saved.append(evidence_hash)
    return tuple(saved)


def _record_late_conflict(
    cursor: Cursor,
    writer: AuditWriter,
    *,
    handoff_id: str,
    decision_id: str,
    case_id: str,
    correlation_id: str,
    version: int,
    sequence: int,
    proposal: dict[str, Any],
    candidate: Mapping[str, Any],
    evidence_hashes: tuple[str, ...],
    now: datetime,
) -> None:
    existing = cursor.execute(
        "SELECT TOP (1) reconciliation_id FROM ops.reconciliation WHERE handoff_id = ?",
        handoff_id,
    ).fetchone()
    if existing is not None:
        return
    reconciliation_id = str(uuid.uuid4())
    cursor.execute(
        "INSERT INTO ops.reconciliation "
        "(reconciliation_id, handoff_id, outcome, candidates, committer_reason, disposition, "
        "confirmation, recorded_at, command_evidence_hashes) "
        "VALUES (?, ?, 'conflict', ?, NULL, NULL, NULL, ?, ?)",
        reconciliation_id,
        handoff_id,
        _json([candidate]),
        utc_timestamp(now),
        _json([]),
    )
    cursor.execute(
        "UPDATE ops.handoff SET next_poll_at = NULL WHERE handoff_id = ?",
        handoff_id,
    )
    versions = proposal.get("versions")
    if not isinstance(versions, dict):
        raise ContentFreeError("refused:database-error")
    events.record(
        cursor,
        writer,
        AuditRecord(
            chain_id=decision_id,
            event_type="reconciliation.recorded",
            zone="local",
            correlation_id=correlation_id,
            case_id=case_id,
            decision_id=decision_id,
            version=version,
            actor={"type": "workload", "ref": "decision-service"},
            versions=versions,
            evidence=evidence_hashes,
            outcome=ReconciliationOutcome.CONFLICT.value,
        ),
        unit="decision-service",
        state_sequence=sequence,
        handoff_id=handoff_id,
    )


def _observed_versions(candidates: list[dict[str, Any]]) -> dict[str, str]:
    versions: dict[str, str] = {}
    for candidate in candidates:
        after = candidate.get("versionsAfter")
        if not isinstance(after, list):
            continue
        for item in after:
            if (
                isinstance(item, dict)
                and isinstance(item.get("object"), str)
                and isinstance(item.get("version"), str)
            ):
                versions[item["object"]] = item["version"]
    return versions


def _supersede_observed_dependants(
    connection: Connection,
    writer: AuditWriter,
    cancellations: ActionCancellations | None,
    candidates: list[dict[str, Any]],
    now: datetime,
) -> None:
    objects = _observed_versions(candidates)
    if objects:
        if cancellations is None:
            raise ContentFreeError("refused:invalid-arguments")
        supersede_dependants(
            connection,
            writer,
            objects=objects,
            clock=ManualClock(now),
            cancellations=cancellations,
        )


def _classify_one(
    connection: Connection,
    writer: AuditWriter,
    cancellations: ActionCancellations | None,
    *,
    handoff_id: str,
    decision_id: str,
    case_id: str,
    correlation_id: str,
    version: int,
    handoff: dict[str, Any],
    candidates: list[dict[str, Any]],
    outcome: ReconciliationOutcome,
    now: datetime,
    readback_deadline: datetime,
    evidence_hashes: tuple[str, ...],
    expected_sequence: int,
) -> None:
    cursors = ExitStack()
    cursor = cursors.enter_context(closing(connection.cursor()))  # type: ignore[type-var]
    try:
        case = cursor.execute(
            "SELECT state FROM ops.[case] WITH (UPDLOCK, HOLDLOCK) WHERE case_id = ?",
            case_id,
        ).fetchone()
        if case is None:
            raise ContentFreeError("not-found")
        state = cursor.execute(
            "SELECT state, state_sequence, current_version FROM ops.decision "
            "WITH (UPDLOCK, HOLDLOCK) WHERE decision_id = ?",
            decision_id,
        ).fetchone()
        if state is None:
            raise ContentFreeError("not-found")
        if not isinstance(state[1], int):
            raise ContentFreeError("refused:database-error")
        sequence = int(state[1])
        is_current = state[2] == version and state[0] == "HandedOff"
        reconciliation_id = str(uuid.uuid4())
        cursor.execute(
            "INSERT INTO ops.reconciliation "
            "(reconciliation_id, handoff_id, outcome, candidates, committer_reason, disposition, "
            "confirmation, recorded_at, command_evidence_hashes) "
            "VALUES (?, ?, ?, ?, NULL, NULL, NULL, ?, ?)",
            reconciliation_id,
            handoff_id,
            outcome.value,
            _json(candidates),
            utc_timestamp(now),
            _json([]),
        )
        cursor.execute(
            "UPDATE ops.handoff SET next_poll_at = NULL WHERE handoff_id = ?",
            handoff_id,
        )
        if is_current:
            if outcome == ReconciliationOutcome.COMMITTED_AS_APPROVED:
                target = DecisionState.COMMITTED_AS_APPROVED
            elif outcome == ReconciliationOutcome.COMMITTED_WITH_DEVIATION:
                target = DecisionState.COMMITTED_WITH_DEVIATION
            elif outcome == ReconciliationOutcome.CONFLICT:
                target = DecisionState.CONFLICT
            else:
                target = DecisionState.OUTCOME_UNKNOWN
            if outcome == ReconciliationOutcome.COMMITTED_AS_APPROVED and cancellations is None:
                raise ContentFreeError("refused:invalid-arguments")
            sequence = transition_command(
                cursor,
                writer,
                ManualClock(now),
                cast(ActionCancellations, cancellations),
                case_id=case_id,
                decision_id=decision_id,
                target=target,
                event_type="reconciliation.recorded",
                outcome=outcome.value,
                guard=_handed_off_guard,
                actor={"type": "workload", "ref": "decision-service"},
                expected_sequence=expected_sequence,
                expected_version=version,
                handoff_id=handoff_id,
                evidence_hashes=evidence_hashes,
            )
            if outcome == ReconciliationOutcome.COMMITTED_AS_APPROVED:
                sequence = transition_command(
                    cursor,
                    writer,
                    ManualClock(now),
                    cast(ActionCancellations, cancellations),
                    case_id=case_id,
                    decision_id=decision_id,
                    target=DecisionState.CLOSED,
                    event_type="decision.closed",
                    outcome="reconciled",
                    guard=lambda _cursor, _locked: None,
                    actor={"type": "workload", "ref": "decision-service"},
                    expected_sequence=sequence,
                    expected_version=version,
                    handoff_id=handoff_id,
                    evidence_hashes=evidence_hashes,
                )
                invalidate(
                    cursor,
                    writer,
                    handoff_id=handoff_id,
                    decision_id=decision_id,
                    case_id=case_id,
                    correlation_id=correlation_id,
                    version=version,
                    state_sequence=sequence,
                    reason="decision-ended",
                    now=now,
                    evidence_hash=handoff.get("evidenceHash"),
                )
                cases.settle(
                    cursor,
                    writer,
                    ManualClock(now),
                    case_id,
                    "Closed",
                    "reconciled",
                    {"type": "workload", "ref": "decision-service"},
                )
        else:
            previous = cursor.execute(
                "SELECT evidence_hash FROM ops.proposal_version "
                "WHERE decision_id = ? AND version = ?",
                decision_id,
                version,
            ).fetchone()
            if previous is None:
                raise ContentFreeError("refused:database-error")
            proposal_item = evidence.get(cursor, str(previous[0]))
            if proposal_item is None or not isinstance(proposal_item.content, dict):
                raise ContentFreeError("refused:database-error")
            versions = proposal_item.content.get("versions")
            if not isinstance(versions, dict):
                raise ContentFreeError("refused:database-error")
            events.record(
                cursor,
                writer,
                AuditRecord(
                    chain_id=decision_id,
                    event_type="reconciliation.recorded",
                    zone="local",
                    correlation_id=correlation_id,
                    case_id=case_id,
                    decision_id=decision_id,
                    version=version,
                    actor={"type": "workload", "ref": "decision-service"},
                    versions=versions,
                    evidence=evidence_hashes,
                    outcome=outcome.value,
                ),
                unit="decision-service",
                state_sequence=sequence,
                handoff_id=handoff_id,
            )
        connection.commit()
    except Exception:
        connection.rollback()
        raise
    finally:
        cursors.close()


def poll_due(
    connection: Connection,
    writer: AuditWriter,
    *,
    decision_types: Mapping[tuple[str, int], dict[str, Any]],
    connectors: ConnectorClient,
    now: datetime,
    cancellations: ActionCancellations | None = None,
    limit: int = 100,
) -> int:
    """Poll due hand-offs outside locks and reconcile only change evidence, section 5.4."""
    if (
        not isinstance(now, datetime)
        or now.tzinfo is None
        or now.utcoffset() is None
        or type(limit) is not int
        or limit < 1
    ):
        raise ContentFreeError("refused:invalid-arguments")
    with ExitStack() as cursors:
        return _poll_due(
            connection,
            writer,
            decision_types=decision_types,
            connectors=connectors,
            now=now,
            cancellations=cancellations,
            limit=limit,
            cursors=cursors,
        )


def _poll_due(
    connection: Connection,
    writer: AuditWriter,
    *,
    decision_types: Mapping[tuple[str, int], dict[str, Any]],
    connectors: ConnectorClient,
    now: datetime,
    cancellations: ActionCancellations | None,
    limit: int,
    cursors: ExitStack,
) -> int:
    with closing(connection.cursor()) as cursor:  # type: ignore[type-var]
        rows = cursor.execute(
            "SELECT TOP (?) h.handoff_id, h.decision_id, h.version, h.evidence_hash, h.issued_at, "
            "h.readback_deadline, d.case_id, c.correlation_id, "
            "c.organisational_unit, "
            "p.evidence_hash, p.superseded_at FROM ops.handoff AS h "
            "JOIN ops.decision AS d ON d.decision_id = h.decision_id "
            "JOIN ops.[case] AS c ON c.case_id = d.case_id "
            "JOIN ops.proposal_version AS p ON p.decision_id = h.decision_id "
            "AND p.version = h.version "
            "WHERE h.next_poll_at <= ? ORDER BY h.next_poll_at, h.handoff_id",
            limit,
            utc_timestamp(now),
        ).fetchall()
    connection.rollback()
    processed = 0
    for row in rows:
        cursors.close()
        (
            raw_handoff_id,
            raw_decision_id,
            raw_version,
            handoff_hash,
            issued_at,
            readback_deadline,
            raw_case_id,
            raw_correlation_id,
            raw_unit,
            proposal_hash,
            superseded_at,
        ) = row
        handoff_id = str(raw_handoff_id)
        decision_id = str(raw_decision_id)
        case_id = str(raw_case_id)
        if not isinstance(raw_version, int):
            raise ContentFreeError("refused:database-error")
        version = raw_version
        issue_time = _database_time(issued_at)
        deadline_time = _database_time(readback_deadline)
        superseded_time = _database_time(superseded_at) if superseded_at is not None else None
        with closing(connection.cursor()) as proposal_cursor:  # type: ignore[type-var]
            proposal_item = evidence.get(proposal_cursor, str(proposal_hash))
        with closing(connection.cursor()) as handoff_cursor:  # type: ignore[type-var]
            handoff_item = evidence.get(handoff_cursor, str(handoff_hash))
        if (
            proposal_item is None
            or not isinstance(proposal_item.content, dict)
            or handoff_item is None
            or not isinstance(handoff_item.content, dict)
        ):
            raise ContentFreeError("refused:database-error")
        proposal = proposal_item.content
        handoff = handoff_item.content
        config = _configuration(proposal, decision_types=decision_types)
        readback_config = config["readBack"]
        object_ids = tuple(item["object"] for item in handoff["baseVersions"])
        with closing(connection.cursor()) as confirmation_cursor:  # type: ignore[type-var]
            confirmed = confirmation_cursor.execute(
                "SELECT TOP (1) confirmation FROM ops.reconciliation "
                "WHERE handoff_id = ? AND confirmation IS NOT NULL ORDER BY recorded_at DESC",
                handoff_id,
            ).fetchone()
        connection.rollback()
        confirmation = None
        if confirmed is not None:
            try:
                confirmation = json.loads(str(confirmed[0]))
            except (ValueError, TypeError):
                raise ContentFreeError("refused:database-error") from None
        if isinstance(confirmation, dict) and confirmation.get("outcome") == "committed":
            record_ref = confirmation.get("recordRef")
            if not isinstance(record_ref, str):
                raise ContentFreeError("refused:database-error")
            match = MatchRule.by_window((record_ref,), issue_time, now)
        elif readback_config["matchingRule"] == "reference-field":
            match = MatchRule.by_reference(handoff_id)
        else:
            match = MatchRule.by_window(object_ids, issue_time, deadline_time)
        candidates: list[CommittedChange] = []
        confirmation_retry = isinstance(confirmation, dict) and confirmation.get("outcome") == (
            "committed"
        )
        if now <= deadline_time or confirmation_retry:
            try:
                candidates = connectors.read_back(match)
            except ContentFreeError as error:
                if error.code == "source-unavailable":
                    _reschedule(connection, handoff_id, now, deadline_time, readback_config)
                    continue
                raise
        cursor = cursors.enter_context(closing(connection.cursor()))  # type: ignore[type-var]
        case = cursor.execute(
            "SELECT state FROM ops.[case] WITH (UPDLOCK, HOLDLOCK) WHERE case_id = ?",
            case_id,
        ).fetchone()
        decision = cursor.execute(
            "SELECT state, state_sequence, current_version FROM ops.decision "
            "WITH (UPDLOCK, HOLDLOCK) WHERE decision_id = ?",
            decision_id,
        ).fetchone()
        if case is None or decision is None:
            connection.rollback()
            continue
        if not isinstance(decision[1], int):
            raise ContentFreeError("refused:database-error")
        label = proposal.get("label")
        if not isinstance(label, dict) or not isinstance(label.get("restrictions"), list):
            raise ContentFreeError("refused:database-error")
        stored_candidates = _candidate_records(cursor, handoff_id)
        earlier_rows = cursor.execute(
            "SELECT h.handoff_id, h.version, h.evidence_hash, p.evidence_hash "
            "FROM ops.handoff AS h JOIN ops.proposal_version AS p "
            "ON p.decision_id = h.decision_id AND p.version = h.version "
            "WHERE h.decision_id = ? AND h.version < ?",
            decision_id,
            version,
        ).fetchall()
        earlier_handoffs = []
        earlier_by_id: dict[str, tuple[int, str, dict[str, Any]]] = {}
        for earlier_row in earlier_rows:
            handoff_item = evidence.get(cursor, str(earlier_row[2]))
            proposal_version = evidence.get(cursor, str(earlier_row[3]))
            if (
                handoff_item is not None
                and isinstance(handoff_item.content, dict)
                and proposal_version is not None
                and isinstance(proposal_version.content, dict)
            ):
                handoff_record = handoff_item.content
                earlier_handoffs.append(handoff_record)
                if not isinstance(earlier_row[1], int):
                    raise ContentFreeError("refused:database-error")
                earlier_by_id[str(earlier_row[0])] = (
                    earlier_row[1],
                    str(earlier_row[2]),
                    proposal_version.content,
                )
        current_candidates, late_candidates, ambiguous_late = attribute_late_candidates(
            handoff, candidates, earlier_handoffs
        )
        if ambiguous_late:
            current_candidates = [item.to_contract() for item in candidates]
            late_candidates = []
        if late_candidates:
            if cancellations is None:
                raise ContentFreeError("refused:invalid-arguments")
            saved_late: list[dict[str, Any]] = []
            for candidate, earlier_handoff in late_candidates:
                prior_id = str(earlier_handoff.get("handoffId", ""))
                earlier = earlier_by_id.get(prior_id)
                if earlier is None:
                    continue
                raw_prior_version, _prior_hash, prior_proposal = earlier
                if not isinstance(raw_prior_version, int):
                    raise ContentFreeError("refused:database-error")
                prior_version = raw_prior_version
                prior_objects = {item["object"] for item in earlier_handoff.get("baseVersions", [])}
                parsed_candidate = CommittedChange.model_validate(candidate)
                saved = _persist_candidates(
                    cursor,
                    writer,
                    handoff_id=prior_id,
                    decision_id=decision_id,
                    case_id=case_id,
                    correlation_id=str(raw_correlation_id),
                    version=prior_version,
                    sequence=decision[1],
                    unit=str(raw_unit),
                    objects=prior_objects,
                    candidates=[parsed_candidate],
                    proposal=prior_proposal,
                    config=_configuration(prior_proposal, decision_types=decision_types),
                    now=now,
                )
                if not saved:
                    saved_rows = cursor.execute(
                        "SELECT DISTINCT evidence_hash FROM ops.readback_candidate "
                        "WHERE handoff_id = ? AND commit_ref = ?",
                        prior_id,
                        candidate.get("commitRef"),
                    ).fetchall()
                    saved = tuple(str(item[0]) for item in saved_rows)
                prior_candidates = _candidate_records(cursor, prior_id)
                matched = next(
                    (
                        item
                        for item in prior_candidates
                        if item.get("commitRef") == candidate.get("commitRef")
                    ),
                    candidate,
                )
                _record_late_conflict(
                    cursor,
                    writer,
                    handoff_id=prior_id,
                    decision_id=decision_id,
                    case_id=case_id,
                    correlation_id=str(raw_correlation_id),
                    version=prior_version,
                    sequence=decision[1],
                    proposal=prior_proposal,
                    candidate=matched,
                    evidence_hashes=saved,
                    now=now,
                )
                saved_late.append(dict(matched))
            cursor.execute(
                "UPDATE ops.handoff SET next_poll_at = NULL WHERE handoff_id = ?",
                handoff_id,
            )
            connection.commit()
            supersede(
                connection,
                decision_id=decision_id,
                reason="supersession",
                writer=writer,
                clock=ManualClock(now),
                cancellations=cancellations,
            )
            _supersede_observed_dependants(connection, writer, cancellations, saved_late, now)
            processed += 1
            continue
        evidence_hashes = _persist_candidates(
            cursor,
            writer,
            handoff_id=handoff_id,
            decision_id=decision_id,
            case_id=case_id,
            correlation_id=str(raw_correlation_id),
            version=version,
            sequence=decision[1],
            unit=str(raw_unit),
            objects=set(object_ids),
            candidates=[
                CommittedChange.model_validate(candidate) for candidate in current_candidates
            ],
            proposal=proposal,
            config=config,
            now=now,
        )
        stored_candidates = _candidate_records(cursor, handoff_id)
        classification_result = classify(
            handoff,
            [*stored_candidates, *current_candidates],
            earlier_handoffs=earlier_handoffs,
            superseded_at=superseded_time,
            deadline_passed=now >= deadline_time,
        )
        if classification_result is None:
            _reschedule(connection, handoff_id, now, deadline_time, readback_config)
            continue
        if not evidence_hashes:
            previous = cursor.execute(
                "SELECT TOP (1) reconciliation_id FROM ops.reconciliation "
                "WHERE handoff_id = ? ORDER BY recorded_at DESC",
                handoff_id,
            ).fetchone()
            if previous is not None and not confirmation_retry:
                _reschedule(connection, handoff_id, now, deadline_time, readback_config)
                continue
        if classification_result == ReconciliationOutcome.OUTCOME_UNKNOWN and (
            decision[2] != version or decision[0] != "HandedOff"
        ):
            cursor.execute(
                "UPDATE ops.handoff SET next_poll_at = NULL WHERE handoff_id = ?",
                handoff_id,
            )
            connection.commit()
            continue
        evidence_hash_rows = cursor.execute(
            "SELECT DISTINCT evidence_hash FROM ops.readback_candidate WHERE handoff_id = ?",
            handoff_id,
        ).fetchall()
        evidence_refs = tuple(str(item[0]) for item in evidence_hash_rows)
        _classify_one(
            connection,
            writer,
            cancellations,
            handoff_id=handoff_id,
            decision_id=decision_id,
            case_id=case_id,
            correlation_id=str(raw_correlation_id),
            version=version,
            handoff={**handoff, "evidenceHash": str(handoff_hash)},
            candidates=stored_candidates,
            outcome=classification_result,
            now=now,
            readback_deadline=deadline_time,
            evidence_hashes=evidence_refs,
            expected_sequence=decision[1],
        )
        if classification_result != ReconciliationOutcome.OUTCOME_UNKNOWN:
            _supersede_observed_dependants(
                connection, writer, cancellations, stored_candidates, now
            )
        processed += 1
    return processed


def _reschedule(
    connection: Connection,
    handoff_id: str,
    now: datetime,
    deadline: datetime,
    config: dict[str, Any],
) -> None:
    next_poll = min(now + timedelta(seconds=config["pollingIntervalSeconds"]), deadline)
    with closing(connection.cursor()) as cursor:  # type: ignore[type-var]
        cursor.execute(
            "UPDATE ops.handoff SET next_poll_at = ? WHERE handoff_id = ?",
            utc_timestamp(next_poll),
            handoff_id,
        )
    connection.commit()
