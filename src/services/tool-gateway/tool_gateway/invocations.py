"""Run-bound tool invocation under sections 4.6, 4.13 and 10.7."""

import json
import time
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as FutureTimeout
from contextlib import ExitStack, closing
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from threading import BoundedSemaphore
from typing import Annotated, Any, NoReturn

import mssql_python
from critical_path.connectors import ConnectorClient
from critical_path.core.canonical import canonical_json, content_hash
from critical_path.core.clock import SystemClock
from critical_path.core.errors import ContentFreeError
from critical_path.core.ids import IdPrefix, new_id
from critical_path.decision_log import evidence
from critical_path.decision_log.records import AuditRecord
from critical_path.decision_log.writer import AuditWriter
from critical_path.decisions.runs import _decode_scope
from critical_path.security.labels import DataClass, Label, combine
from critical_path.security.run_tokens import RunTokenClaims, verify
from critical_path.security.service_tokens import ServiceIdentity
from critical_path.service import require_service
from fastapi import APIRouter, Body, Depends, Header, Request
from jsonschema import Draft202012Validator  # type: ignore[import-untyped]

router = APIRouter(prefix="/tools")
_WRITER = AuditWriter(SystemClock())
_EXECUTION_SLOTS = BoundedSemaphore(16)
_DATA_CLASS_REFUSAL = "refused:data-class"


@dataclass(frozen=True)
class _Run:
    claims: RunTokenClaims
    decision_id: str | None
    unit: str
    correlation_id: str
    tool_call_budget: int | None
    wall_clock_seconds: int | None
    started_at: datetime | None
    ended: bool


def _connection(request: Request) -> Any:
    factory = getattr(request.app.state, "connection_factory", None)
    try:
        if factory is not None:
            return factory()
        connection_string = getattr(request.app.state, "database_connection_string", None)
        if connection_string:
            return mssql_python.connect(connection_string)
    except Exception:
        raise ContentFreeError("not-ready") from None
    raise ContentFreeError("not-ready")


def _audit(
    cursor: Any,
    event: str,
    outcome: str,
    run: _Run | None,
    hashes: tuple[str, ...] = (),
    rule_sets: tuple[str, ...] | None = None,
) -> None:
    claims = run.claims if run else None
    versions: dict[str, Any] = (
        {"decisionType": claims.decision_type, "workflow": claims.workflow} if claims else {}
    )
    if claims and claims.agent is not None:
        versions["agent"] = claims.agent
    if rule_sets is not None:
        versions["ruleSets"] = list(rule_sets)
    _WRITER.append(
        cursor,
        AuditRecord(
            chain_id=(run.decision_id or claims.case_id) if run and claims else "unit:tool-gateway",
            event_type=event,
            zone="local",
            correlation_id=run.correlation_id if run else new_id(IdPrefix.CORRELATION),
            case_id=claims.case_id if claims else None,
            run_id=claims.run_id if claims else None,
            decision_id=run.decision_id if run else None,
            actor={"type": "workload", "ref": "tool-gateway"},
            versions=versions,
            evidence=hashes,
            outcome=outcome,
        ),
    )


def _record_separately(connection: Any, event: str, outcome: str, run: _Run | None) -> None:
    try:
        with closing(connection.cursor()) as cursor:
            _audit(cursor, event, outcome, run)
        connection.commit()
    except Exception:
        connection.rollback()
        raise


def _refuse(connection: Any, run: _Run | None, outcome: str, response: str) -> NoReturn:
    _record_separately(connection, "tool.refused", outcome, run)
    raise ContentFreeError(response)


def _read_run(connection: Any, claims: RunTokenClaims) -> _Run | None:
    with closing(connection.cursor()) as cursor:
        row = cursor.execute(
            "SELECT r.case_id, r.decision_type, r.workflow, r.agent, r.access_scope, "
            "r.decision_id, c.organisational_unit, c.correlation_id, r.budgets, r.started_at, "
            "CASE WHEN o.run_id IS NULL THEN 0 ELSE 1 END "
            "FROM ops.run AS r JOIN ops.[case] AS c ON c.case_id = r.case_id "
            "LEFT JOIN ops.run_outcome AS o ON o.run_id = r.run_id WHERE r.run_id = ?",
            claims.run_id,
        ).fetchone()
    if row is None:
        return None
    try:
        matches = (
            row[0] == claims.case_id
            and row[1] == claims.decision_type
            and row[2] == claims.workflow
            and row[3] == claims.agent
            and _decode_scope(row[4]) == claims.access_scope
        )
    except ContentFreeError:
        matches = False
    if not matches:
        return None
    tool_call_budget = None
    wall_clock_seconds = None
    started_at = row[9]
    if claims.agent is not None:
        try:
            budgets = json.loads(row[8]) if isinstance(row[8], str) else row[8]
            tool_call_budget = budgets["toolCalls"]
            wall_clock_seconds = budgets["wallClockSeconds"]
            if (
                not isinstance(budgets, dict)
                or type(tool_call_budget) is not int
                or tool_call_budget < 1
                or type(wall_clock_seconds) is not int
                or wall_clock_seconds < 1
                or not isinstance(started_at, datetime)
                or started_at.tzinfo is None
                or started_at.utcoffset() is None
            ):
                return None
        except (KeyError, TypeError, ValueError):
            return None
    run = _Run(
        claims,
        str(row[5]) if row[5] is not None else None,
        str(row[6]),
        str(row[7]),
        tool_call_budget,
        wall_clock_seconds,
        started_at,
        bool(row[10]),
    )
    return run


def _consume_agent_budget(connection: Any, run: _Run) -> None:
    """Commit each agent-run tool use before manifest checks under section 4.6."""
    if run.claims.agent is None:
        return
    if run.tool_call_budget is None or run.wall_clock_seconds is None or run.started_at is None:
        _refuse(connection, run, "refused:configuration", "not-ready")
    now = datetime.now(UTC)
    cursor_stack = ExitStack()
    try:
        cursor = cursor_stack.enter_context(closing(connection.cursor()))
        row = cursor.execute(
            "SELECT tool_calls, exhausted_at FROM ops.run_budget_use WITH (UPDLOCK, HOLDLOCK) "
            "WHERE run_id = ?",
            run.claims.run_id,
        ).fetchone()
        exhausted = row is not None and row[1] is not None
        if row is None:
            cursor.execute(
                "INSERT INTO ops.run_budget_use (run_id, tool_calls, exhausted_at, updated_at) "
                "VALUES (?, 1, NULL, ?)",
                run.claims.run_id,
                now,
            )
            exhausted = False
        elif not exhausted and row[0] < run.tool_call_budget:
            cursor.execute(
                "UPDATE ops.run_budget_use SET tool_calls = tool_calls + 1, updated_at = ? "
                "WHERE run_id = ? AND tool_calls < ?",
                now,
                run.claims.run_id,
                run.tool_call_budget,
            )
        else:
            exhausted = True
        exhausted = exhausted or (now - run.started_at >= timedelta(seconds=run.wall_clock_seconds))
        if exhausted:
            cursor.execute(
                "UPDATE ops.run_budget_use SET exhausted_at = ?, updated_at = ? "
                "WHERE run_id = ? AND exhausted_at IS NULL",
                now,
                now,
                run.claims.run_id,
            )
            if cursor.rowcount == 1:
                _audit(cursor, "budget.exhausted", "budget-exhausted", run)
            connection.commit()
        else:
            connection.commit()
    except Exception:
        connection.rollback()
        raise ContentFreeError("refused:database-error") from None
    finally:
        cursor_stack.close()
    if exhausted:
        _refuse(connection, run, "budget-exhausted", "budget-exhausted")


def _labels(records: list[dict[str, Any]]) -> list[Label]:
    try:
        return [
            Label(DataClass[record["dataClass"]], frozenset(record["restrictions"]))
            for record in records
        ]
    except (KeyError, TypeError, ValueError):
        raise ContentFreeError("source-unavailable") from None


def _execute(tool: Any, arguments: dict[str, Any], claims: RunTokenClaims, connector: Any) -> Any:
    if isinstance(connector, ConnectorClient):
        connector = connector.with_limits(
            max_response_bytes=tool.max_result_bytes,
            deadline=time.monotonic() + tool.timeout_seconds,
        )
    slots = _EXECUTION_SLOTS
    if not slots.acquire(blocking=False):
        raise ContentFreeError("source-unavailable")
    try:
        executor = ThreadPoolExecutor(max_workers=1)
        try:
            future = executor.submit(tool.execute, arguments, claims.access_scope, connector)
        except Exception:
            executor.shutdown(wait=False, cancel_futures=True)
            raise
    except Exception:
        slots.release()
        raise
    future.add_done_callback(lambda _: slots.release())
    try:
        return future.result(timeout=tool.timeout_seconds)
    except FutureTimeout:
        future.cancel()
        raise ContentFreeError("source-unavailable") from None
    finally:
        executor.shutdown(wait=False, cancel_futures=True)


@router.post("/{tool}")
def invoke(
    tool: str,
    request: Request,
    identity: Annotated[ServiceIdentity, Depends(require_service("tools.invoke"))],
    body: Annotated[Any, Body()] = None,
    run_token: Annotated[str | None, Header(alias="Run-Token")] = None,
) -> dict[str, Any]:
    """Invoke an authorised workflow tool and atomically record its labels, section 4.6."""
    if not request.app.state.configuration_valid:
        raise ContentFreeError("not-ready")
    connection = _connection(request)
    try:
        if identity.unit not in {"workflow-host", "evaluation-runner"}:
            _refuse(connection, None, "forbidden", "forbidden")
        try:
            keys = request.app.state.run_keys
            if not run_token or keys is None:
                raise ContentFreeError("authentication-failed")
            claims = verify(run_token, keys)
        except ContentFreeError:
            _refuse(connection, None, "authentication-failed", "authentication-failed")
        run = _read_run(connection, claims)
        if run is None:
            connection.rollback()
            _refuse(connection, None, "authentication-failed", "authentication-failed")
        if run.ended:
            connection.rollback()
            _refuse(connection, run, "refused:run-ended", "refused:run-ended")
        _consume_agent_budget(connection, run)
        if (
            not isinstance(body, dict)
            or set(body) - {"arguments", "origin"}
            or ("origin" in body and body["origin"] != "agent")
            or "arguments" not in body
            or not isinstance(body["arguments"], dict)
        ):
            connection.rollback()
            _refuse(connection, run, "refused:invalid-arguments", "validation")
        definition = next(
            (
                item
                for item in request.app.state.workflows.values()
                if f"{item.workflow}@{item.version}" == claims.workflow
            ),
            None,
        )
        specification = None
        if claims.agent is not None:
            agent_name, separator, raw_version = claims.agent.partition("@")
            if separator and raw_version.isdecimal():
                specification = request.app.state.agents.get((agent_name, int(raw_version)))
        agent_call = body.get("origin") == "agent"
        manifest_allowed = (
            specification is not None and tool in specification.tools
            if agent_call
            else definition is not None
            and tool in (*definition.context_tools, definition.candidate_provider)
        )
        if (
            definition is None
            or claims.decision_type.split("@", 1)[0] != definition.decision_type
            or (
                claims.agent is not None
                and (definition.agent != claims.agent or specification is None)
            )
            or not manifest_allowed
            or tool not in request.app.state.tools
        ):
            connection.rollback()
            _refuse(connection, run, "refused:manifest", "forbidden")
        try:
            type_id, separator, version = claims.decision_type.partition("@")
            if not separator:
                raise ValueError
            config = request.app.state.decision_types[(type_id, int(version))]
            retention = config["retention"]
            days = retention.get("kinds", {}).get("tool-result", retention["days"])
        except (KeyError, ValueError, TypeError):
            connection.rollback()
            _refuse(connection, run, "refused:configuration", "not-ready")
        selected = request.app.state.tools[tool]
        arguments = body["arguments"]
        if not Draft202012Validator(selected.argument_schema).is_valid(arguments):
            connection.rollback()
            _refuse(connection, run, "refused:invalid-arguments", "validation")
        if selected.argument_model_role is not None:
            role = request.app.state.model_roles.get(selected.argument_model_role)
            if role is None:
                connection.rollback()
                _refuse(connection, run, "refused:configuration", "not-ready")
            try:
                with closing(connection.cursor()) as cursor:
                    rows = cursor.execute(
                        "SELECT data_class FROM ops.run_input_label WHERE run_id = ?", claims.run_id
                    ).fetchall()
                classes = {str(row[0]) for row in rows}
            except Exception:
                connection.rollback()
                raise ContentFreeError("refused:database-error") from None
            if not classes <= role.data_classes:
                connection.rollback()
                _refuse(connection, run, _DATA_CLASS_REFUSAL, _DATA_CLASS_REFUSAL)
        started = time.monotonic()
        try:
            result = _execute(selected, arguments, claims, request.app.state.connector_client)
            records = result.records
            sources = result.sources
            if claims.agent is not None and isinstance(arguments.get("objectIds"), list):
                source_ids = {source.get("sourceId") for source in sources}
                if set(arguments["objectIds"]) - source_ids:
                    raise ContentFreeError("source-refused")
            if not records and not sources:
                raise ContentFreeError("not-found")
            labels = _labels(records)
            for source_label in _labels(sources):
                if source_label not in labels:
                    labels.append(source_label)
            if not labels or len(canonical_json({"records": records, "sources": sources})) > (
                selected.max_result_bytes
            ):
                raise ContentFreeError("source-unavailable")
        except ContentFreeError as error:
            connection.rollback()
            if error.code in {"validation", "invalid-arguments", "refused:invalid-arguments"}:
                _refuse(connection, run, "refused:invalid-arguments", "validation")
            code = (
                error.code
                if error.code in {"not-found", "source-unavailable", "source-refused"}
                else "source-unavailable"
            )
            if (
                code == "not-found"
                and claims.agent is not None
                and isinstance(arguments.get("objectIds"), list)
            ):
                code = "source-refused"
            _record_separately(connection, "tool.called", code, run)
            raise ContentFreeError(code) from None
        except Exception:
            connection.rollback()
            _record_separately(connection, "tool.called", "source-unavailable", run)
            raise ContentFreeError("source-unavailable") from None
        if claims.agent is not None:
            if specification is None:
                connection.rollback()
                _refuse(connection, run, "refused:configuration", "not-ready")
            role = request.app.state.model_roles.get(specification.model_role)
            if role is None:
                connection.rollback()
                _refuse(connection, run, "refused:configuration", "not-ready")
            if any(label.data_class.name not in role.data_classes for label in labels):
                connection.rollback()
                _refuse(connection, run, _DATA_CLASS_REFUSAL, _DATA_CLASS_REFUSAL)
        duration = round((time.monotonic() - started) * 1000)
        label = combine(labels)
        cursor_stack = ExitStack()
        try:
            cursor = cursor_stack.enter_context(closing(connection.cursor()))
            for record_label in labels:
                try:
                    cursor.execute(
                        "INSERT INTO ops.run_input_label (run_id, data_class, restrictions) "
                        "VALUES (?, ?, ?)",
                        claims.run_id,
                        record_label.data_class.name,
                        canonical_json(sorted(record_label.restrictions)).decode("utf-8"),
                    )
                except Exception as error:
                    if "run already submitted" in str(error).lower():
                        raise ContentFreeError("refused:run-submitted") from None
                    raise
            # The label trigger holds the run lock until commit, serialising this check
            # with insertion of a run outcome and with proposal submission.
            if (
                cursor.execute(
                    "SELECT run_id FROM ops.run_outcome WHERE run_id = ?", claims.run_id
                ).fetchone()
                is not None
            ):
                raise ContentFreeError("refused:run-ended")
            result_hash = evidence.put(
                cursor,
                content={
                    "tool": tool,
                    "argumentsHash": content_hash(arguments),
                    "records": records,
                    "resultHash": content_hash(records),
                    "sources": sources,
                    "durationMs": duration,
                },
                kind="tool-result",
                data_class=label.data_class.name,
                access_attributes={"unit": run.unit, "restrictions": sorted(label.restrictions)},
                case_id=claims.case_id,
                decision_type=type_id,
                retention_rule=retention["rule"],
                retain_until=datetime.now(UTC) + timedelta(days=days),
            )
            _audit(cursor, "tool.called", "called", run, (result_hash,))
            connection.commit()
        except ContentFreeError as error:
            connection.rollback()
            if error.code in {"refused:run-submitted", "refused:run-ended"}:
                _refuse(connection, run, error.code, error.code)
            raise
        except Exception:
            connection.rollback()
            raise ContentFreeError("refused:database-error") from None
        finally:
            cursor_stack.close()
        return {"tool": tool, "records": records, "resultHash": result_hash}
    finally:
        connection.close()
