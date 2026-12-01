"""Rule evaluation and ranking routes under sections 4.7 and 10.7."""

from datetime import UTC, datetime, timedelta
from typing import Annotated, Any

from critical_path.core.errors import ContentFreeError
from critical_path.decision_log import evidence
from critical_path.rules.model import Fact, OptionEvaluation, RuleOutcome, select
from critical_path.rules.ranking import rank
from critical_path.rules.releases import latest
from critical_path.security.labels import DataClass, Label, combine
from critical_path.security.run_tokens import verify
from critical_path.security.service_tokens import ServiceIdentity
from critical_path.service import require_service
from fastapi import APIRouter, Depends, Header, Request
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, JsonValue, model_validator

from tool_gateway.invocations import _audit, _connection, _read_run, _refuse, _Run

router = APIRouter(prefix="/rules")


class _Value(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(min_length=1)
    value: JsonValue
    unit: str | None = None
    origin: str = Field(min_length=1)
    source: str = Field(min_length=1)
    source_version: str = Field(alias="sourceVersion", min_length=1)
    retrieved_at: AwareDatetime | None = Field(default=None, alias="retrievedAt")


class _Option(BaseModel):
    model_config = ConfigDict(extra="forbid")
    option_id: str = Field(alias="optionId", min_length=1)
    values: list[_Value]


class _Record(BaseModel):
    model_config = ConfigDict(extra="forbid")
    source: str = Field(min_length=1)
    source_id: str = Field(alias="sourceId", min_length=1)
    source_version: str = Field(alias="sourceVersion", min_length=1)
    retrieved_at: AwareDatetime = Field(alias="retrievedAt")
    fields: dict[str, JsonValue]
    data_class: str | None = Field(default=None, alias="dataClass")
    restrictions: list[str] | None = None


class _EvaluationRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    options: list[_Option]
    records: list[_Record]
    rule_sets: list[str] | None = Field(default=None, alias="ruleSets")

    @model_validator(mode="after")
    def unique_options(self) -> "_EvaluationRequest":
        """Require distinct option identifiers for section 4.7 ranking."""
        if len({option.option_id for option in self.options}) != len(self.options):
            raise ValueError("Duplicate option")
        return self


def _facts(body: _EvaluationRequest) -> list[Fact]:
    facts = [
        Fact(
            value.name,
            value.value,
            value.source,
            source_version=value.source_version,
            observed_at=value.retrieved_at,
            option_id=option.option_id,
        )
        for option in body.options
        for value in option.values
    ]
    for record in body.records:
        facts.extend(
            Fact(
                name,
                value,
                record.source,
                record.source_id,
                record.source_version,
                record.retrieved_at,
            )
            for name, value in record.fields.items()
        )
    return facts


def _record_evaluation(
    request: Request,
    connection: Any,
    run: _Run,
    body: _EvaluationRequest,
    rule_sets: tuple[str, ...],
    evaluations: list[OptionEvaluation],
    result: dict[str, Any],
) -> None:
    """Append run-bound rule detail atomically under sections 4.6 and 6.5."""
    cursor = connection.cursor()
    cursor.execute(
        "SELECT run_id FROM ops.run WITH (UPDLOCK, HOLDLOCK) WHERE run_id = ?",
        run.claims.run_id,
    )
    if (
        cursor.execute(
            "SELECT run_id FROM ops.run_outcome WHERE run_id = ?", run.claims.run_id
        ).fetchone()
        is not None
    ):
        connection.rollback()
        _refuse(connection, run, "refused:run-ended", "refused:run-ended")

    try:
        labels = [
            Label(
                DataClass[record.data_class] if record.data_class is not None else DataClass.DC1,
                frozenset(record.restrictions or ()),
            )
            for record in body.records
        ]
    except (KeyError, TypeError, ValueError):
        raise ContentFreeError("validation") from None
    label = combine(labels) if labels else Label(DataClass.DC1, frozenset())
    label = Label(label.data_class, label.restrictions | {run.unit})
    try:
        type_id, separator, version = run.claims.decision_type.partition("@")
        if not separator:
            raise ValueError
        retention = request.app.state.decision_types[(type_id, int(version))]["retention"]
        days = retention.get("kinds", {}).get("rule-evaluation", retention["days"])
    except (KeyError, ValueError, TypeError):
        raise ContentFreeError("not-ready") from None
    evidence_hash = evidence.put(
        cursor,
        content={
            "evaluations": [evaluation.to_contract() for evaluation in evaluations],
            "ranking": result.get("ranking"),
            "rankingObjective": result.get("rankingObjective"),
        },
        kind="rule-evaluation",
        data_class=label.data_class.name,
        access_attributes={"unit": run.unit, "restrictions": sorted(label.restrictions)},
        case_id=run.claims.case_id,
        decision_type=type_id,
        retention_rule=retention["rule"],
        retain_until=datetime.now(UTC) + timedelta(days=days),
    )
    _audit(
        cursor,
        "rules.evaluated",
        "evaluated",
        run,
        (evidence_hash,),
        rule_sets,
    )
    connection.commit()


def _evaluate(
    request: Request,
    body: _EvaluationRequest,
    identity: ServiceIdentity,
    token: str | None,
    *,
    ranking: bool,
) -> dict[str, Any]:
    if not request.app.state.configuration_valid:
        raise ContentFreeError("not-ready")
    releases = request.app.state.rule_sets
    implementations = request.app.state.implementations
    definition = None
    run: _Run | None = None
    connection = None
    if token is not None:
        if identity.unit not in {"workflow-host", "evaluation-runner"}:
            raise ContentFreeError("forbidden")
        if "rule_sets" in body.model_fields_set:
            raise ContentFreeError("validation")
        keys = request.app.state.run_keys
        if keys is None:
            raise ContentFreeError("authentication-failed")
        claims = verify(token, keys)
        definition = next(
            (
                item
                for item in request.app.state.workflows.values()
                if f"{item.workflow}@{item.version}" == claims.workflow
            ),
            None,
        )
        if definition is None or claims.decision_type not in {
            definition.decision_type,
            *(
                f"{identifier}@{version}"
                for identifier, version in request.app.state.decision_types
                if identifier == definition.decision_type
            ),
        }:
            raise ContentFreeError("authentication-failed")
        chosen = [latest(releases, identifier) for identifier in definition.rule_sets]
        connection = _connection(request)
        try:
            run = _read_run(connection, claims)
            if run is None:
                connection.rollback()
                _refuse(connection, None, "authentication-failed", "authentication-failed")
        except Exception:
            connection.close()
            raise
    else:
        if identity.unit != "decision-service":
            raise ContentFreeError("forbidden")
        if ranking or not body.rule_sets or len(set(body.rule_sets)) != len(body.rule_sets):
            raise ContentFreeError("validation")
        chosen = []
        for reference in body.rule_sets:
            identifier, separator, version = reference.partition("@")
            release = releases.get((identifier, version)) if separator else None
            if release is None:
                raise ContentFreeError("validation")
            chosen.append(release)

    try:
        try:
            facts = _facts(body)
        except ContentFreeError:
            raise ContentFreeError("validation") from None
        now = datetime.now(UTC)
        option_ids = [option.option_id for option in body.options]
        per_release = [
            implementations[(release.identifier, release.version)].evaluate(
                option_ids, facts, release.parameters, now
            )
            for release in chosen
        ]
        combined = [
            OptionEvaluation(
                "",
                "",
                option_id,
                tuple(result for group in per_release for result in group[i].results),
            )
            for i, option_id in enumerate(option_ids)
        ]
        result: dict[str, Any] = {
            "ruleSets": [f"{release.identifier}@{release.version}" for release in chosen],
            "evaluations": [
                {
                    "optionId": evaluation.option_id,
                    "feasible": evaluation.feasible,
                    "ruleResults": [
                        item for group in per_release for item in group[i].rule_results()
                    ],
                    "acknowledgementsRequired": evaluation.acknowledgements_required,
                }
                for i, evaluation in enumerate(combined)
            ],
        }
        if ranking and definition is not None:
            values: dict[str, dict[str, object]] = {}
            for option in body.options:
                values[option.option_id] = {}
                for criterion in definition.ranking_objective:
                    if ":" not in criterion:
                        continue
                    name = criterion.split(":", 1)[1]
                    sources = [
                        fact.source
                        for fact in facts
                        if fact.name == name and fact.option_id == option.option_id
                    ]
                    fact = select(facts, name, accepted_sources=sources, option_id=option.option_id)
                    if isinstance(fact, Fact):
                        values[option.option_id][name] = fact.value
            ranks = rank(combined, values, definition.ranking_objective)
            ranking_result = []
            for evaluation in combined:
                entry: dict[str, Any] = {
                    "optionId": evaluation.option_id,
                    "rank": ranks[evaluation.option_id],
                }
                if not evaluation.feasible:
                    entry["reason"] = next(
                        item.reason
                        for item in evaluation.results
                        if item.result == RuleOutcome.FAIL
                        or (item.result == RuleOutcome.NOT_ASSESSED and item.mandatory)
                    )
                ranking_result.append(entry)
            result["ranking"] = ranking_result
            result["rankingObjective"] = ",".join(definition.ranking_objective)
        if run is not None and connection is not None:
            _record_evaluation(
                request,
                connection,
                run,
                body,
                tuple(f"{release.identifier}@{release.version}" for release in chosen),
                [evaluation for group in per_release for evaluation in group],
                result,
            )
        return result
    finally:
        if connection is not None:
            connection.close()


@router.post("/evaluations")
def evaluations(
    body: _EvaluationRequest,
    request: Request,
    identity: Annotated[ServiceIdentity, Depends(require_service("rules.evaluate"))],
    run_token: Annotated[str | None, Header(alias="Run-Token")] = None,
) -> dict[str, Any]:
    """Evaluate rules from trusted run or proposal bindings under section 10.7."""
    return _evaluate(request, body, identity, run_token, ranking=False)


@router.post("/rankings")
def rankings(
    body: _EvaluationRequest,
    request: Request,
    identity: Annotated[ServiceIdentity, Depends(require_service("rules.rank"))],
    run_token: Annotated[str | None, Header(alias="Run-Token")] = None,
) -> dict[str, Any]:
    """Evaluate and rank options using the run's objective under section 4.7."""
    return _evaluate(request, body, identity, run_token, ranking=True)
