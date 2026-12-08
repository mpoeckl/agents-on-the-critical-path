"""Re-check approved proposal inputs before hand-off under sections 4.6 and 5.2."""

from collections.abc import Mapping, Sequence
from contextlib import ExitStack, closing
from datetime import datetime, timedelta
from typing import Any

from critical_path.connectors import ConnectorClient, Query, SourceRecord
from critical_path.core.clock import ManualClock, utc_timestamp
from critical_path.core.errors import ContentFreeError
from critical_path.core.ids import IdPrefix, new_id
from critical_path.decision_log import evidence
from critical_path.decision_log._database import Connection, Cursor
from critical_path.decision_log.records import AuditRecord
from critical_path.decision_log.writer import AuditWriter
from critical_path.decisions import events, runs
from critical_path.decisions.approvals import _requirements_met
from critical_path.decisions.interfaces import ActionCancellations, RuleEvaluator
from critical_path.decisions.transitions import DecisionState, LockedDecision, transition_command
from critical_path.security.scope import AccessScope, can_see


def _proposal(cursor: Cursor, decision_id: str) -> tuple[dict[str, Any], str, int, int]:
    row = cursor.execute(
        "SELECT d.case_id, d.current_version, d.state_sequence, p.evidence_hash "
        "FROM ops.decision AS d JOIN ops.proposal_version AS p "
        "ON p.decision_id = d.decision_id AND p.version = d.current_version "
        "WHERE d.decision_id = ?",
        decision_id,
    ).fetchone()
    if row is None:
        raise ContentFreeError("not-found")
    if not isinstance(row[1], int) or not isinstance(row[2], int):
        raise ContentFreeError("refused:database-error")
    item = evidence.get(cursor, str(row[3]))
    if item is None or not isinstance(item.content, dict):
        raise ContentFreeError("refused:database-error")
    return item.content, str(row[0]), int(row[1]), int(row[2])


def _sources(
    proposal: dict[str, Any], records: Sequence[SourceRecord]
) -> tuple[dict[str, SourceRecord], str | None]:
    by_id = {record.source_id: record for record in records}
    if len(by_id) != len(records):
        return by_id, "source-ambiguous"
    snapshot = proposal.get("inputSnapshot")
    citations = proposal.get("citations")
    if not isinstance(snapshot, dict) or not isinstance(citations, list):
        return by_id, "source-changed"
    for base in snapshot.get("baseVersions", []):
        object_id = base.get("object") if isinstance(base, dict) else None
        if not isinstance(object_id, str):
            return by_id, "source-changed"
        record = by_id.get(object_id)
        if record is None or record.source_version != base.get("version"):
            return by_id, "source-changed"
    for citation in citations:
        source_id = citation.get("source") if isinstance(citation, dict) else None
        if not isinstance(source_id, str):
            return by_id, "source-changed"
        record = by_id.get(source_id)
        if record is None or record.source_version != citation.get("version"):
            return by_id, "source-changed"
    return by_id, None


def _approver_scopes(
    cursor: Cursor, decision_id: str, version: int, option_id: str, now: datetime
) -> list[AccessScope]:
    rows = cursor.execute(
        "SELECT access_scope FROM ops.approval WHERE decision_id = ? AND version = ? "
        "AND selected_option = ? AND replaced_at IS NULL AND valid_until > ?",
        decision_id,
        version,
        option_id,
        utc_timestamp(now),
    ).fetchall()
    try:
        return [runs._decode_scope(row[0]) for row in rows]
    except (ContentFreeError, IndexError, TypeError):
        raise ContentFreeError("refused:database-error") from None


def _acknowledgements(
    cursor: Cursor, decision_id: str, version: int, option_id: str, now: datetime
) -> list[str]:
    rows = cursor.execute(
        "SELECT evidence_hash FROM ops.approval WHERE decision_id = ? AND version = ? "
        "AND selected_option = ? AND replaced_at IS NULL AND valid_until > ?",
        decision_id,
        version,
        option_id,
        utc_timestamp(now),
    ).fetchall()
    result: set[str] = set()
    for row in rows:
        item = evidence.get(cursor, str(row[0]))
        if item is None or not isinstance(item.content, dict):
            raise ContentFreeError("refused:database-error")
        request = item.content.get("request")
        values = request.get("acknowledgements") if isinstance(request, dict) else None
        if not isinstance(values, list) or not all(isinstance(value, str) for value in values):
            raise ContentFreeError("refused:database-error")
        result.update(values)
    return sorted(result)


def _make_handoff(
    proposal: dict[str, Any],
    config: dict[str, Any],
    *,
    handoff_id: str,
    unit: str,
    option_id: str,
    issued_at: datetime,
    acknowledgements: list[str],
) -> dict[str, Any]:
    option = next(
        (value for value in proposal["options"] if value.get("optionId") == option_id), None
    )
    if not isinstance(option, dict) or option.get("feasible") is not True:
        raise ContentFreeError("state-conflict")
    values = option.get("values")
    if not isinstance(values, list):
        raise ContentFreeError("refused:database-error")
    base_versions = proposal["inputSnapshot"]["baseVersions"]
    if not isinstance(base_versions, list) or not base_versions:
        raise ContentFreeError("refused:database-error")
    change = []
    for base in base_versions:
        if not isinstance(base, dict) or not isinstance(base.get("object"), str):
            raise ContentFreeError("refused:database-error")
        for template in config["handoffTemplate"]:
            value = next(
                (
                    item
                    for item in values
                    if isinstance(item, dict) and item.get("name") == template["optionValue"]
                ),
                None,
            )
            if (
                not isinstance(value, dict)
                or value.get("origin") not in {"calculated", "person"}
                or "value" not in value
                or not isinstance(value.get("source"), str)
                or not value["source"]
            ):
                raise ContentFreeError("recheck-failed")
            entry = {
                "object": base["object"],
                "field": template["field"],
                "value": value["value"],
                "source": value["source"],
            }
            if "unit" in template:
                entry["unit"] = template["unit"]
            change.append(entry)
    record: dict[str, Any] = {
        "handoffId": handoff_id,
        "decisionId": proposal["decisionId"],
        "version": proposal["version"],
        "contentHash": proposal["contentHash"],
        "optionId": option_id,
        "recipient": {"role": config["committerRole"], "scope": unit},
        "change": change,
        "baseVersions": proposal["inputSnapshot"]["baseVersions"],
        "conditions": sorted(
            {
                result["reason"]
                for result in option["ruleResults"]
                if result.get("result") == "warning"
            }
        ),
        "acknowledgements": acknowledgements,
        "referenceField": handoff_id,
        "validUntil": utc_timestamp(
            issued_at + timedelta(seconds=config["handoffValiditySeconds"])
        ),
    }
    return record


def _record_recheck(
    cursor: Cursor,
    writer: AuditWriter,
    *,
    decision_id: str,
    case_id: str,
    correlation_id: str,
    version: int,
    sequence: int,
    versions: dict[str, Any],
    outcome: str,
) -> None:
    events.record(
        cursor,
        writer,
        AuditRecord(
            chain_id=decision_id,
            event_type="decision.rechecked",
            zone="local",
            correlation_id=correlation_id,
            case_id=case_id,
            decision_id=decision_id,
            version=version,
            actor={"type": "workload", "ref": "decision-service"},
            from_state=DecisionState.APPROVED.value,
            to_state=DecisionState.APPROVED.value,
            versions=versions,
            evidence=(),
            outcome=outcome,
        ),
        unit="decision-service",
        state_sequence=sequence,
    )


def _approved_guard(_cursor: Cursor, locked: LockedDecision) -> None:
    if locked.state != DecisionState.APPROVED:
        raise ContentFreeError("state-conflict")


def _commit_unavailable(
    connection: Connection,
    writer: AuditWriter,
    *,
    decision_id: str,
    case_id: str,
    version: int,
    sequence: int,
    versions: dict[str, Any],
    outcome: str,
) -> None:
    cursors = ExitStack()
    cursor = cursors.enter_context(closing(connection.cursor()))  # type: ignore[type-var]
    try:
        case = cursor.execute(
            "SELECT correlation_id FROM ops.[case] WITH (UPDLOCK, HOLDLOCK) WHERE case_id = ?",
            case_id,
        ).fetchone()
        decision = cursor.execute(
            "SELECT state, current_version, state_sequence FROM ops.decision "
            "WITH (UPDLOCK, HOLDLOCK) WHERE decision_id = ?",
            decision_id,
        ).fetchone()
        if (
            case is None
            or decision is None
            or decision[0] != "Approved"
            or decision[1] != version
            or decision[2] != sequence
        ):
            raise ContentFreeError("state-conflict")
        _record_recheck(
            cursor,
            writer,
            decision_id=decision_id,
            case_id=case_id,
            correlation_id=str(case[0]),
            version=version,
            sequence=sequence,
            versions=versions,
            outcome=outcome,
        )
        connection.commit()
    except Exception:
        connection.rollback()
        raise
    finally:
        cursors.close()


def recheck_and_hand_off(
    connection: Connection,
    writer: AuditWriter,
    decision_id: str,
    *,
    decision_types: Mapping[tuple[str, int], dict[str, Any]],
    connectors: ConnectorClient,
    rules: RuleEvaluator,
    cancellations: ActionCancellations,
    now: datetime,
) -> dict[str, Any] | None:
    """Re-check current inputs outside locks, then issue a bound hand-off, sections 4.6 and 5.2."""
    if not isinstance(now, datetime) or now.tzinfo is None or now.utcoffset() is None:
        raise ContentFreeError("refused:invalid-arguments")
    cursors = ExitStack()
    cursor = cursors.enter_context(closing(connection.cursor()))  # type: ignore[type-var]
    try:
        proposal, case_id, version, sequence = _proposal(cursor, decision_id)
        row = cursor.execute(
            "SELECT d.state, c.organisational_unit, c.correlation_id, r.access_scope, "
            "p.status FROM ops.decision AS d JOIN ops.[case] AS c ON c.case_id = d.case_id "
            "JOIN ops.proposal_version AS p ON p.decision_id = d.decision_id "
            "AND p.version = d.current_version JOIN ops.run AS r ON r.run_id = p.run_id "
            "WHERE d.decision_id = ?",
            decision_id,
        ).fetchone()
        if row is None:
            raise ContentFreeError("not-found")
        if row[0] != "Approved" or row[4] != "current":
            raise ContentFreeError("state-conflict")
        unit = str(row[1])
        scope = runs._decode_scope(row[3])
        config_ref = proposal["versions"]["decisionType"]
        config_name, separator, raw_config_version = config_ref.rpartition("@")
        if not separator or not raw_config_version.isdigit():
            raise ContentFreeError("refused:database-error")
        config = decision_types.get((config_name, int(raw_config_version)))
        if config is None:
            raise ContentFreeError("refused:database-error")
        option_id = _requirements_met(cursor, decision_id, version, now)
        if option_id is None:
            raise ContentFreeError("expired")
        approval_scopes = _approver_scopes(cursor, decision_id, version, option_id, now)
        acknowledgements = _acknowledgements(cursor, decision_id, version, option_id, now)
        snapshot = proposal.get("inputSnapshot")
        citations = proposal.get("citations")
        if not isinstance(snapshot, dict) or not isinstance(citations, list):
            raise ContentFreeError("refused:database-error")
        query_ids = {
            entry["object"]
            for entry in snapshot.get("baseVersions", [])
            if isinstance(entry, dict) and isinstance(entry.get("object"), str)
        }
        query_ids.update(
            entry["source"]
            for entry in citations
            if isinstance(entry, dict) and isinstance(entry.get("source"), str)
        )
        recheck_failure = "source-changed" if not query_ids else None
        connection.rollback()
    except Exception:
        connection.rollback()
        raise
    finally:
        cursors.close()
    records: list[SourceRecord] = []
    if recheck_failure is None:
        try:
            records = connectors.read(Query(object_ids=tuple(sorted(query_ids))), scope)
        except ContentFreeError as error:
            if error.code == "source-unavailable":
                _commit_unavailable(
                    connection,
                    writer,
                    decision_id=decision_id,
                    case_id=case_id,
                    version=version,
                    sequence=sequence,
                    versions=proposal["versions"],
                    outcome="source-unavailable",
                )
                return None
            recheck_failure = "source-refused"
    source_records, source_failure = _sources(proposal, records)
    if recheck_failure is None:
        recheck_failure = source_failure
    if recheck_failure is None and (
        not approval_scopes
        or any(
            not can_see(approval_scope, source_records[citation["source"]].label)
            for approval_scope in approval_scopes
            for citation in citations
        )
    ):
        recheck_failure = "source-not-visible"
    if recheck_failure is None:
        try:
            current_proposal = {
                **proposal,
                "currentData": [
                    record.model_dump(mode="json", by_alias=True) for record in records
                ],
            }
            evaluated = rules.evaluate(current_proposal, list(proposal["options"]), scope)
        except ContentFreeError as error:
            if error.code in {"source-unavailable", "rules-unavailable"}:
                _commit_unavailable(
                    connection,
                    writer,
                    decision_id=decision_id,
                    case_id=case_id,
                    version=version,
                    sequence=sequence,
                    versions=proposal["versions"],
                    outcome="rules-unavailable",
                )
                return None
            recheck_failure = "rules-failed"
        else:
            selected = next(
                (
                    option
                    for option in evaluated
                    if isinstance(option, dict) and option.get("optionId") == option_id
                ),
                None,
            )
            if (
                len(evaluated) != len(proposal["options"])
                or not isinstance(selected, dict)
                or selected.get("feasible") is not True
            ):
                recheck_failure = "rules-failed"
    if recheck_failure is None:
        try:
            _make_handoff(
                proposal,
                config,
                handoff_id=new_id(IdPrefix.HANDOFF),
                unit=unit,
                option_id=option_id,
                issued_at=now,
                acknowledgements=acknowledgements,
            )
        except ContentFreeError as error:
            if error.code == "recheck-failed":
                recheck_failure = "approved-value-missing"
            else:
                raise

    cursors = ExitStack()
    cursor = cursors.enter_context(closing(connection.cursor()))  # type: ignore[type-var]
    try:
        case = cursor.execute(
            "SELECT correlation_id FROM ops.[case] WITH (UPDLOCK, HOLDLOCK) WHERE case_id = ?",
            case_id,
        ).fetchone()
        locked = cursor.execute(
            "SELECT state, state_sequence, current_version, content_hash FROM ops.decision "
            "WITH (UPDLOCK, HOLDLOCK) WHERE decision_id = ? AND case_id = ?",
            decision_id,
            case_id,
        ).fetchone()
        if (
            case is None
            or locked is None
            or locked[0] != "Approved"
            or locked[1] != sequence
            or locked[2] != version
            or locked[3] != proposal["contentHash"]
        ):
            raise ContentFreeError("state-conflict")
        current_option = _requirements_met(cursor, decision_id, version, now)
        if current_option != option_id:
            raise ContentFreeError("expired")
        _record_recheck(
            cursor,
            writer,
            decision_id=decision_id,
            case_id=case_id,
            correlation_id=str(case[0]),
            version=version,
            sequence=sequence,
            versions=proposal["versions"],
            outcome="failed" if recheck_failure else "passed",
        )
        actor = {"type": "workload", "ref": "decision-service"}
        if recheck_failure is not None:
            transition_command(
                cursor,
                writer,
                ManualClock(now),
                cancellations,
                case_id=case_id,
                decision_id=decision_id,
                target=DecisionState.PROPOSED,
                event_type="proposal.superseded",
                outcome="supersession",
                guard=_approved_guard,
                actor=actor,
                expected_sequence=sequence,
                expected_version=version,
            )
            cursor.execute(
                "UPDATE ops.proposal_version SET status = 'superseded', superseded_at = ? "
                "WHERE decision_id = ? AND version = ? AND status = 'current'",
                utc_timestamp(now),
                decision_id,
                version,
            )
            runs.request_run(
                cursor, ManualClock(now), case_id, "supersession", decision_id=decision_id
            )
            connection.commit()
            return None

        handoff_id = new_id(IdPrefix.HANDOFF)
        handoff_record = _make_handoff(
            proposal,
            config,
            handoff_id=handoff_id,
            unit=unit,
            option_id=option_id,
            issued_at=now,
            acknowledgements=acknowledgements,
        )
        retention = config["retention"]
        retention_days = retention.get("kinds", {}).get("handoff-record", retention["days"])
        handoff_hash = evidence.put(
            cursor,
            content=handoff_record,
            kind="handoff-record",
            data_class=proposal["label"]["dataClass"],
            access_attributes={
                "unit": unit,
                "restrictions": proposal["label"]["restrictions"],
            },
            case_id=case_id,
            decision_type=config["id"],
            retention_rule=retention["rule"],
            retain_until=now + timedelta(days=retention_days),
        )
        readback = config["readBack"]
        valid_until = now + timedelta(seconds=config["handoffValiditySeconds"])
        deadline = now + timedelta(seconds=readback["deadlineSeconds"])
        next_poll = min(now + timedelta(seconds=readback["pollingIntervalSeconds"]), deadline)
        cursor.execute(
            "INSERT INTO ops.handoff (handoff_id, decision_id, version, content_hash, option_id, "
            "evidence_hash, issued_at, valid_until, readback_deadline, next_poll_at, "
            "invalidated_at, invalidation_reason) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, NULL, NULL)",
            handoff_id,
            decision_id,
            version,
            proposal["contentHash"],
            option_id,
            handoff_hash,
            utc_timestamp(now),
            utc_timestamp(valid_until),
            utc_timestamp(deadline),
            utc_timestamp(next_poll),
        )
        handoff_record["validUntil"] = utc_timestamp(valid_until)
        sequence = transition_command(
            cursor,
            writer,
            ManualClock(now),
            cancellations,
            case_id=case_id,
            decision_id=decision_id,
            target=DecisionState.HANDED_OFF,
            event_type="handoff.issued",
            outcome="issued",
            guard=_approved_guard,
            actor=actor,
            expected_sequence=sequence,
            expected_version=version,
            selected_option=option_id,
            handoff_id=handoff_id,
            evidence_hashes=(handoff_hash,),
        )
        connection.commit()
        return handoff_record
    except Exception:
        connection.rollback()
        raise
    finally:
        cursors.close()
