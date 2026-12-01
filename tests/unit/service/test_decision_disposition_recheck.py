"""Accepted disposition re-check and replay tests under sections 5.4 and 10.1."""

import asyncio
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from critical_path.connectors import SourceRecord
from critical_path.core.errors import ContentFreeError, RecordedRefusal
from critical_path.core.idempotency import StoredResponse
from critical_path.security.labels import DataClass, Label
from critical_path.security.scope import AccessScope
from critical_path.security.user_tokens import UserIdentity
from decision_service import app, routes


def test_gateway_wiring_and_shutdown(monkeypatch: pytest.MonkeyPatch) -> None:
    client = Mock()
    gateway = Mock(return_value=client)
    evaluator = Mock()
    monkeypatch.setenv("TOOL_GATEWAY_URL", "https://gateway")
    monkeypatch.setenv("TOOL_GATEWAY_TOKEN_FILE", "projected-token")
    monkeypatch.setenv("TOOL_GATEWAY_CA_FILE", "gateway-ca")
    monkeypatch.delenv("DATABASE_CONNECTION_STRING", raising=False)
    monkeypatch.setattr(app, "ToolGatewayClient", gateway)
    monkeypatch.setattr(app, "GatewayRuleEvaluator", evaluator)
    application = app.create()

    async def run_lifespan() -> None:
        async with app._service_lifespan(application):
            assert application.state.rule_evaluator is evaluator.return_value

    asyncio.run(run_lifespan())
    gateway.assert_called_once_with("https://gateway", "projected-token", ca_path="gateway-ca")
    evaluator.assert_called_once_with(client)
    client.close.assert_called_once()


def test_gateway_not_configured_with_partial_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TOOL_GATEWAY_URL", "https://gateway")
    monkeypatch.delenv("TOOL_GATEWAY_TOKEN_FILE", raising=False)
    application = app.create()
    assert application.state.tool_gateway_client is None
    assert application.state.rule_evaluator is None


class _Connection:
    def __init__(self) -> None:
        self.locked = False
        self.ever_locked = False
        self.sequence = 4
        self.snapshot = ("reconciliation", "candidate", "reason")
        self.commits = 0

    def cursor(self) -> "_Connection":
        return self

    def execute(self, query: str, *args: object) -> "_Connection":
        if query.startswith("SELECT case_id FROM ops.decision"):
            self.row = ("case",)
        elif query.startswith("SELECT case_id FROM ops.[case]"):
            self.locked = True
            self.ever_locked = True
            self.row = ("case",)
        elif query.startswith("SELECT state_sequence"):
            self.row = (self.sequence, 1, "hash")
        elif query.startswith("SELECT TOP (1) r.reconciliation_id"):
            self.row = self.snapshot
        else:
            raise AssertionError(query)
        return self

    def fetchone(self) -> tuple[object, ...]:
        return self.row

    def rollback(self) -> None:
        self.locked = False

    def commit(self) -> None:
        self.commits += 1
        self.locked = False

    def close(self) -> None:
        pass


def _identity() -> UserIdentity:
    return UserIdentity(
        "person", frozenset({"Approver"}), {}, datetime.now(UTC) + timedelta(minutes=5)
    )


def _run_command(request: object) -> object:
    return routes._reconciliation_command(
        request,  # type: ignore[arg-type]
        "decision",
        {"handoffId": "handoff", "outcome": "accepted"},
        _identity(),
        "idempotency-key",
        '"1:hash:4"',
        operation="dispositions",
    )


def test_accepted_replay_does_not_require_clients(monkeypatch: pytest.MonkeyPatch) -> None:
    connection = _Connection()
    request = SimpleNamespace(
        app=SimpleNamespace(state=SimpleNamespace(connector_client=None, rule_evaluator=None))
    )
    monkeypatch.setattr(routes, "_connection", lambda _: connection)
    monkeypatch.setattr(
        routes, "_read_replay", lambda *args: StoredResponse(200, '"1:hash:5"', {"state": "Closed"})
    )
    response = _run_command(request)
    assert response.status_code == 200
    assert response.headers["etag"] == '"1:hash:5"'


def test_missing_dependency_is_not_ready_even_for_invalid_candidate(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    connection = _Connection()
    request = SimpleNamespace(
        app=SimpleNamespace(
            state=SimpleNamespace(
                connector_client=None, rule_evaluator=None, contracts_dir="contracts"
            )
        )
    )
    monkeypatch.setattr(routes, "_connection", lambda _: connection)
    monkeypatch.setattr(routes, "_read_replay", lambda *args: None)
    monkeypatch.setattr(routes.reconciliation_commands, "_validate_request", lambda *args: {})
    monkeypatch.setattr(
        routes, "_prepare_disposition", lambda *args: (connection.snapshot, None, set())
    )
    monkeypatch.setattr(routes, "claim", lambda *args: None)
    monkeypatch.setattr(routes, "_types", lambda _: {})
    with pytest.raises(ContentFreeError) as error:
        _run_command(request)
    assert error.value.code == "not-ready"


def test_candidate_becoming_valid_after_prefetch_fails_closed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    connection = _Connection()
    request = SimpleNamespace(
        app=SimpleNamespace(
            state=SimpleNamespace(
                connector_client=Mock(), rule_evaluator=Mock(), contracts_dir="contracts"
            )
        )
    )
    monkeypatch.setattr(routes, "_connection", lambda _: connection)
    monkeypatch.setattr(routes, "_read_replay", lambda *args: None)
    monkeypatch.setattr(routes.reconciliation_commands, "_validate_request", lambda *args: {})
    monkeypatch.setattr(
        routes, "_prepare_disposition", lambda *args: (connection.snapshot, None, set())
    )
    monkeypatch.setattr(routes, "_disposition_snapshot", lambda *args: connection.snapshot)
    monkeypatch.setattr(routes, "claim", lambda *args: None)
    monkeypatch.setattr(routes, "_types", lambda _: {})

    def command(cursor: object, writer: object, decision_id: str, **kwargs: object) -> None:
        scope = AccessScope(frozenset({"unit"}), DataClass.DC1, frozenset())
        kwargs["rules"].evaluate({}, [], scope)  # type: ignore[union-attr]

    monkeypatch.setattr(routes.reconciliation_commands, "dispose_with_cursor", command)
    with pytest.raises(ContentFreeError, match="state-conflict"):
        _run_command(request)
    assert connection.commits == 0


@pytest.mark.parametrize(
    "change", ["none", "sequence", "reconciliation", "unavailable", "unauthorised", "replay"]
)
def test_accepted_recheck_outside_locks_and_revalidates(
    monkeypatch: pytest.MonkeyPatch, change: str
) -> None:
    connection = _Connection()
    scope = AccessScope(frozenset({"unit"}), DataClass.DC1, frozenset())
    proposal = {
        "inputSnapshot": {"baseVersions": [{"object": "object", "version": "old"}]},
        "citations": [{"source": "object", "version": "old"}],
        "versions": {"ruleSets": ["hello-limits@1.2.0"]},
    }
    option = {"optionId": "option", "values": [{"name": "effort", "value": 2}]}
    record = SourceRecord(
        source_system="sample-record",
        source_id="object",
        source_version="new",
        retrieved_at=datetime.now(UTC),
        fields={"effort": 2},
        label=Label(DataClass.DC1, frozenset()),
        organisational_unit="unit",
    )

    def read(query: object, read_scope: AccessScope) -> list[SourceRecord]:
        assert not connection.locked
        assert not connection.ever_locked
        assert query.object_ids == ("object",)  # type: ignore[attr-defined]
        assert read_scope == scope
        if change == "sequence":
            connection.sequence += 1
        elif change == "reconciliation":
            connection.snapshot = ("new-reconciliation", "candidate", "reason")
        elif change in {"unavailable", "unauthorised", "replay"}:
            raise ContentFreeError("source-unavailable")
        return [record]

    def evaluate(current: dict, options: list, read_scope: AccessScope) -> list[dict]:
        assert not connection.locked
        assert current["currentData"][0]["source_version"] == "new"
        assert options == [option]
        assert read_scope == scope
        return [{**option, "feasible": True}]

    connector = SimpleNamespace(read=Mock(side_effect=read))
    evaluator = SimpleNamespace(evaluate=Mock(side_effect=evaluate))
    state = SimpleNamespace(
        connector_client=connector, rule_evaluator=evaluator, contracts_dir="contracts"
    )
    request = SimpleNamespace(app=SimpleNamespace(state=state))
    monkeypatch.setattr(routes, "_connection", lambda _: connection)
    monkeypatch.setattr(routes, "_read_replay", lambda *args: None)
    monkeypatch.setattr(routes.reconciliation_commands, "_validate_request", lambda *args: {})
    monkeypatch.setattr(
        routes,
        "_prepare_disposition",
        lambda *args: (
            connection.snapshot,
            routes._EvaluationInput(proposal, [option], scope),
            {"object"},
        ),
    )
    monkeypatch.setattr(routes, "_disposition_snapshot", lambda *args: connection.snapshot)
    monkeypatch.setattr(routes, "_types", lambda _: {})
    monkeypatch.setattr(
        routes,
        "claim",
        lambda *args: (
            StoredResponse(200, '"replayed"', {"state": "Closed"}) if change == "replay" else None
        ),
    )
    monkeypatch.setattr(routes, "release", Mock())
    monkeypatch.setattr(routes, "store_response", Mock())
    monkeypatch.setattr(
        routes, "_decision_document", lambda *args: ({"state": "Closed"}, '"ok"', "case")
    )

    def command(cursor: object, writer: object, decision_id: str, **kwargs: object) -> None:
        assert connection.locked
        if change == "unauthorised":
            raise RecordedRefusal("not-eligible")
        result = kwargs["rules"].evaluate(proposal, [option], scope)  # type: ignore[union-attr]
        assert result[0]["feasible"] is True

    monkeypatch.setattr(routes.reconciliation_commands, "dispose_with_cursor", command)
    if change == "none":
        assert _run_command(request).status_code == 200
        assert connection.commits == 1
    elif change == "replay":
        assert _run_command(request).headers["etag"] == '"replayed"'
        assert connection.commits == 0
    elif change == "unauthorised":
        with pytest.raises(RecordedRefusal):
            _run_command(request)
        assert connection.commits == 1
    else:
        with pytest.raises(ContentFreeError) as error:
            _run_command(request)
        assert error.value.code == (
            "source-unavailable" if change == "unavailable" else "state-conflict"
        )
        assert connection.commits == 0


@pytest.mark.parametrize("mode", ["missing", "duplicate", "wrong-unit", "restricted"])
def test_current_data_requires_one_visible_record_per_object(mode: str) -> None:
    scope = AccessScope(frozenset({"unit"}), DataClass.DC1, frozenset())
    pending = routes._EvaluationInput({}, [{"optionId": "option"}], scope)
    record = SourceRecord(
        source_system="sample-record",
        source_id="object",
        source_version="new",
        retrieved_at=datetime.now(UTC),
        fields={},
        label=Label(DataClass.DC2 if mode == "restricted" else DataClass.DC1, frozenset()),
        organisational_unit="other" if mode == "wrong-unit" else "unit",
    )
    records = [] if mode == "missing" else [record, record] if mode == "duplicate" else [record]
    connector = SimpleNamespace(read=Mock(return_value=records))
    evaluator = SimpleNamespace(evaluate=Mock())
    with pytest.raises(ContentFreeError, match="rules-failed"):
        routes._evaluate_current_data(pending, connector, evaluator, {"object"})
    evaluator.evaluate.assert_not_called()
