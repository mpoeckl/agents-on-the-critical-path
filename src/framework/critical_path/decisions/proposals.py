"""Proposal submission, version binding and routing under sections 4.13 and 5.2."""

from __future__ import annotations

import json
from collections.abc import Mapping
from contextlib import ExitStack, closing
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from jsonschema import Draft202012Validator  # type: ignore[import-untyped]
from opentelemetry import _logs
from opentelemetry._logs import SeverityNumber
from referencing import Registry, Resource

from critical_path.core.canonical import canonical_json, content_hash, proposal_content_hash
from critical_path.core.clock import Clock, utc_timestamp
from critical_path.core.errors import ContentFreeError
from critical_path.core.ids import IdPrefix, new_id
from critical_path.decision_log import evidence
from critical_path.decision_log._database import Connection, Cursor
from critical_path.decision_log.records import AuditRecord
from critical_path.decision_log.writer import AuditWriter
from critical_path.decisions import cases, events, releases, supersession, switches
from critical_path.decisions.interfaces import ActionCancellations
from critical_path.decisions.notifications import NotificationSettings, request_notification
from critical_path.security.labels import DataClass, Label, combine

_OWNED = {"decisionId", "runId", "version", "label", "contentHash"}
_API_ONLY = {"status", "handoff", "reconciliations"}


def requirements(
    proposal: Mapping[str, Any], decision_type: Mapping[str, Any], unit: str
) -> tuple[list[dict[str, str]], list[dict[str, str]]]:
    """Resolve approvals and distinct consents per feasible option under section 5.8."""
    mapping = decision_type["approverMapping"]
    approvals: list[dict[str, str]] = []
    consents: list[dict[str, str]] = []
    for option in proposal["options"]:
        if not option.get("feasible", False):
            continue
        option_id = option["optionId"]
        approvals.append({"optionId": option_id, "role": mapping["role"], "scope": unit})
        reasons = {result.get("reason") for result in option["ruleResults"]}
        roles = {item["role"] for item in mapping["consents"] if item["ruleReason"] in reasons}
        consents.extend(
            {"optionId": option_id, "role": role, "scope": unit} for role in sorted(roles)
        )
    return approvals, consents


def _validate(proposal: dict[str, Any], contracts_dir: Path) -> None:
    resources = []
    try:
        for path in contracts_dir.rglob("*.schema.json"):
            schema = json.loads(path.read_text(encoding="utf-8"))
            resources.append((schema["$id"], Resource.from_contents(schema)))
        schema = json.loads(
            (contracts_dir / "decision" / "proposal-version.schema.json").read_text(
                encoding="utf-8"
            )
        )
        validator = Draft202012Validator(schema, registry=Registry().with_resources(resources))
        if not validator.is_valid(proposal):
            raise ContentFreeError("validation")
        if any(item.get("withheld") for item in proposal["citations"]) or any(
            option.get("withheld")
            or option.get("rationale", {}).get("withheld")
            or any(value.get("withheld") for value in option.get("values", []))
            for option in proposal["options"]
        ):
            raise ContentFreeError("validation")
    except ContentFreeError:
        raise
    except Exception:
        raise ContentFreeError("validation") from None


def _config(reference: object, types: Mapping[tuple[str, int], dict[str, Any]]) -> dict[str, Any]:
    if not isinstance(reference, str):
        raise ContentFreeError("validation")
    name, separator, version = reference.rpartition("@")
    if not separator or not version.isascii() or not version.isdigit():
        raise ContentFreeError("validation")
    decision_type = types.get((name, int(version)))
    if decision_type is None or reference != f"{name}@{decision_type['version']}":
        raise ContentFreeError("validation")
    return decision_type


def _label(cursor: Cursor, run_id: str) -> dict[str, Any] | None:
    rows = cursor.execute(
        "SELECT data_class, restrictions FROM ops.run_input_label WHERE run_id = ?", run_id
    ).fetchall()
    if not rows:
        return None
    try:
        labels = []
        for row in rows:
            restrictions = json.loads(str(row[1]))
            if not isinstance(restrictions, list):
                raise ValueError
            labels.append(Label(DataClass[str(row[0])], frozenset(restrictions)))
        result = combine(labels)
    except (ValueError, KeyError, TypeError):
        raise ContentFreeError("refused:database-error") from None
    return {"dataClass": result.data_class.name, "restrictions": sorted(result.restrictions)}


def _json(value: object) -> str:
    return canonical_json(value).decode("utf-8")


def _validate_agent_versions(
    agent: object,
    versions: Mapping[str, Any],
    agents: Mapping[tuple[str, int], object] | None,
) -> None:
    if agent is None:
        if "prompt" in versions or "model" in versions:
            raise ContentFreeError("validation")
        return
    if agents is None:
        raise ContentFreeError("validation")
    agent_name, separator, agent_version = str(agent).rpartition("@")
    if not separator or not agent_version.isdecimal():
        raise ContentFreeError("validation")
    specification = agents.get((agent_name, int(agent_version)))
    if (
        specification is None
        or str(agent) != f"{agent_name}@{int(agent_version)}"
        or getattr(specification, "prompt", None) != versions.get("prompt")
    ):
        raise ContentFreeError("validation")


def submit(
    connection: Connection,
    *,
    run_id: str,
    submission: Mapping[str, Any],
    decision_types: Mapping[tuple[str, int], dict[str, Any]],
    contracts_dir: Path,
    writer: AuditWriter,
    clock: Clock,
    cancellations: ActionCancellations,
    agents: Mapping[tuple[str, int], object] | None = None,
    notifications: NotificationSettings | None = None,
) -> dict[str, Any]:
    """Submit one version per latest run atomically under sections 4.4 and 5.2."""
    refusal_signals: list[str] = []
    cursors = ExitStack()
    try:
        result = _submit(
            cursors.enter_context(closing(connection.cursor())),  # type: ignore[type-var]
            run_id,
            submission,
            decision_types,
            contracts_dir,
            writer,
            clock,
            cancellations,
            agents,
            notifications,
            refusal_signals,
        )
        connection.commit()
    except Exception:
        connection.rollback()
        raise
    finally:
        cursors.close()
    for correlation_id in refusal_signals:
        _logs.get_logger("critical_path").emit(
            severity_number=SeverityNumber.WARN,
            body="cp.event",
            attributes={"cp.event_type": "release.refused", "cp.correlation_id": correlation_id},
        )
    return result


def _submit(
    cursor: Cursor,
    run_id: str,
    submission: Mapping[str, Any],
    decision_types: Mapping[tuple[str, int], dict[str, Any]],
    contracts_dir: Path,
    writer: AuditWriter,
    clock: Clock,
    cancellations: ActionCancellations,
    agents: Mapping[tuple[str, int], object] | None = None,
    notifications: NotificationSettings | None = None,
    refusal_signals: list[str] | None = None,
) -> dict[str, Any]:
    run = cursor.execute(
        "SELECT case_id, decision_type, decision_id, workflow, agent "
        "FROM ops.run WITH (READCOMMITTED) WHERE run_id = ?",
        run_id,
    ).fetchone()
    if run is None:
        raise ContentFreeError("not-found")
    raw_case_id, run_type, decision_id, workflow, agent = run
    case_id = str(raw_case_id)
    case = cursor.execute(
        "SELECT decision_type, organisational_unit, correlation_id, state "
        "FROM ops.[case] WITH (UPDLOCK, HOLDLOCK) WHERE case_id = ?",
        case_id,
    ).fetchone()
    if case is None:
        raise ContentFreeError("not-found")
    case_type, unit, raw_correlation_id, case_state = case
    correlation_id = str(raw_correlation_id)
    body = {key: value for key, value in submission.items() if key not in _OWNED | _API_ONLY}
    submission_hash = content_hash(body)
    existing = cursor.execute(
        "SELECT decision_id, evidence_hash, submission_hash "
        "FROM ops.proposal_version WHERE run_id = ?",
        run_id,
    ).fetchone()
    if existing is not None:
        decision_id = existing[0]
    decision = None
    if decision_id is not None:
        decision = cursor.execute(
            "SELECT state, state_sequence, current_version, deadline, most_recent_run_id "
            "FROM ops.decision WITH (UPDLOCK, HOLDLOCK) WHERE decision_id = ? AND case_id = ?",
            decision_id,
            case_id,
        ).fetchone()
        if decision is None:
            raise ContentFreeError("not-found")
        if decision[4] != run_id:
            raise ContentFreeError("state-conflict")
    if existing is not None and existing[2] != submission_hash:
        raise ContentFreeError("state-conflict")
    if existing is None and case_state == "Closed":
        raise ContentFreeError("state-conflict")
    try:
        versions = body["versions"]
        config = _config(versions["decisionType"], decision_types)
        if (
            versions["decisionType"] != run_type
            or str(case_type).rpartition("@")[0] != config["id"]
            or versions["workflow"] != workflow
            or versions.get("agent") != agent
        ):
            raise ContentFreeError("validation")
    except (KeyError, TypeError):
        raise ContentFreeError("validation") from None
    current_config = max(
        (value for (type_id, _), value in decision_types.items() if type_id == config["id"]),
        key=lambda value: value["version"],
    )
    if switches.get(cursor, current_config, lock=True).suspended:
        raise ContentFreeError("refused:suspended")
    if existing is not None:
        _validate_agent_versions(agent, versions, agents)
        stored = evidence.get(cursor, str(existing[1]))
        if stored is None or not isinstance(stored.content, dict):
            raise ContentFreeError("not-found")
        return stored.content

    superseded_by_release = releases.superseded_by_release(cursor, versions)
    locked_run = cursor.execute(
        "SELECT run_id FROM ops.run WITH (UPDLOCK, HOLDLOCK) WHERE run_id = ?", run_id
    ).fetchone()
    if locked_run is None:
        raise ContentFreeError("not-found")
    label = _label(cursor, run_id)
    if label is None:
        raise ContentFreeError("refused:unlabelled-run")
    _validate_agent_versions(agent, versions, agents)

    now = clock.now()
    if decision_id is None:
        decision_id = new_id(IdPrefix.DECISION)
        version, sequence = 1, 1
        deadline = now + timedelta(seconds=config["deadlineSeconds"])
        cursor.execute(
            "INSERT INTO ops.decision (decision_id, case_id, decision_type, state, state_sequence, "
            "current_version, content_hash, deadline, most_recent_run_id, created_at, updated_at) "
            "VALUES (?, ?, ?, 'Proposed', ?, NULL, NULL, ?, ?, ?, ?)",
            decision_id,
            case_id,
            versions["decisionType"],
            sequence,
            utc_timestamp(deadline),
            run_id,
            utc_timestamp(now),
            utc_timestamp(now),
        )
    else:
        if decision is None:
            raise ContentFreeError("refused:database-error")
        state, raw_sequence, current_version, raw_deadline, _ = decision
        if state != "Proposed":
            raise ContentFreeError("state-conflict")
        if not isinstance(raw_sequence, int) or not (
            current_version is None or isinstance(current_version, int)
        ):
            raise ContentFreeError("refused:database-error")
        sequence = raw_sequence
        if isinstance(raw_deadline, str):
            deadline = datetime.fromisoformat(raw_deadline.replace("Z", "+00:00"))
        elif isinstance(raw_deadline, datetime):
            deadline = raw_deadline
        else:
            raise ContentFreeError("refused:database-error")
        if deadline.tzinfo is None:
            deadline = deadline.replace(tzinfo=UTC)
        if now >= deadline:
            raise ContentFreeError("expired")
        version = (current_version or 0) + 1

    decision_id = str(decision_id)
    proposal = {
        **body,
        "decisionId": decision_id,
        "runId": run_id,
        "version": version,
        "label": label,
    }
    proposal["contentHash"] = proposal_content_hash(proposal)
    _validate(proposal, contracts_dir)
    approvals, consents = requirements(proposal, config, str(unit))
    retention = config["retention"]
    days = retention.get("kinds", {}).get("decision-record", retention["days"])
    evidence_hash = evidence.put(
        cursor,
        content=proposal,
        kind="decision-record",
        data_class=label["dataClass"],
        access_attributes={"unit": unit, "restrictions": label["restrictions"]},
        case_id=case_id,
        decision_type=config["id"],
        retention_rule=retention["rule"],
        retain_until=now + timedelta(days=days),
    )
    cursor.execute(
        "INSERT INTO ops.proposal_version (decision_id, version, run_id, content_hash, "
        "evidence_hash, label, required_approvals, required_consents, status, submission_hash, "
        "created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'current', ?, ?)",
        decision_id,
        version,
        run_id,
        proposal["contentHash"],
        evidence_hash,
        _json(label),
        _json(approvals),
        _json(consents),
        submission_hash,
        utc_timestamp(now),
    )
    for item in proposal["inputSnapshot"]["baseVersions"]:
        cursor.execute(
            "INSERT INTO ops.proposal_dependency (decision_id, version, kind, reference, "
            "source_version) VALUES (?, ?, 'object', ?, ?)",
            decision_id,
            version,
            item["object"],
            item["version"],
        )
    for item in proposal["citations"]:
        cursor.execute(
            "INSERT INTO ops.proposal_dependency (decision_id, version, kind, reference, "
            "source_version) VALUES (?, ?, 'source', ?, ?)",
            decision_id,
            version,
            item["source"],
            item["version"],
        )
    cursor.execute(
        "UPDATE ops.run SET input_snapshot_hash = ? WHERE run_id = ?",
        proposal["inputSnapshot"]["hash"],
        run_id,
    )
    cursor.execute(
        "UPDATE ops.decision SET current_version = ?, content_hash = ?, decision_type = ?, "
        "updated_at = ? WHERE decision_id = ?",
        version,
        proposal["contentHash"],
        versions["decisionType"],
        utc_timestamp(now),
        decision_id,
    )
    actor = {"type": "workload", "ref": "decision-service"}
    common = dict(
        chain_id=decision_id,
        zone="local",
        correlation_id=correlation_id,
        case_id=case_id,
        run_id=run_id,
        decision_id=decision_id,
        version=version,
        actor=actor,
        versions=versions,
        evidence=(evidence_hash,),
    )
    events.record(
        cursor,
        writer,
        AuditRecord(
            event_type="proposal.versioned", to_state="Proposed", outcome="versioned", **common
        ),
        unit="decision-service",
        state_sequence=sequence,
    )
    if superseded_by_release:
        supersession.supersede_with_cursor(
            cursor,
            decision_id=decision_id,
            reason="supersession",
            writer=writer,
            clock=clock,
            cancellations=cancellations,
        )
        return proposal
    feasible = bool(approvals)
    next_state = "AwaitingDecision" if feasible else "Escalated"
    sequence = int(sequence) + 1
    cursor.execute(
        "UPDATE ops.decision SET state = ?, state_sequence = ?, updated_at = ? "
        "WHERE decision_id = ?",
        next_state,
        sequence,
        utc_timestamp(now),
        decision_id,
    )
    events.record(
        cursor,
        writer,
        AuditRecord(
            event_type="decision.queued" if feasible else "decision.escalated",
            from_state="Proposed",
            to_state=next_state,
            outcome="queued" if feasible else "no-supported-option",
            **common,
        ),
        unit="decision-service",
        state_sequence=sequence,
    )
    if feasible and notifications is not None:
        message_id = request_notification(
            cursor,
            writer,
            settings=notifications,
            decision_id=decision_id,
            decision_type=config,
            deadline=deadline,
            correlation_id=correlation_id,
            now=now,
        )
        if message_id is None and refusal_signals is not None:
            refusal_signals.append(correlation_id)
    if not feasible:
        cancellations.cancel_decision(cursor, decision_id, reason="no-supported-option")
        cases.settle(cursor, writer, clock, case_id, "Escalated", "no-supported-option", actor)
    return proposal
