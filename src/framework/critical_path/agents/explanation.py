"""Ground agent explanations in retrieved records under sections 4.4, 4.12 and 4.14."""

import json
import re
from datetime import UTC, datetime, timedelta
from typing import Any, Protocol, cast

from jsonschema import Draft202012Validator, ValidationError  # type: ignore[import-untyped]

from critical_path.agents.agent_step import (
    AgentStepFailed,
    AgentStepPorts,
    _budget_use,
    _call_model,
    _mark_budget_stop,
)
from critical_path.agents.definitions import WorkflowDefinition
from critical_path.agents.narrowing import narrow_schema
from critical_path.agents.prompts import assemble, failed_checks_outcome, repair_message
from critical_path.agents.specifications import AgentSpecification
from critical_path.agents.workflow import Ports, _validate_options, explain
from critical_path.core.canonical import is_digest
from critical_path.core.clock import parse_utc_timestamp
from critical_path.core.errors import ContentFreeError
from critical_path.security.labels import DataClass, Label, combine

_VALUE_REFERENCE = re.compile(r"\{\{value:([^{}]+)\}\}")


class ExcerptPort(Protocol):
    """Store cited excerpts with their combined input labels under section 6.5."""

    def store(self, content: object, label: dict[str, Any]) -> str: ...


def retrieved_sources(state: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """Group records by source and preserve retrieved version order under section 4.14."""
    sources: dict[str, dict[str, Any]] = {}
    retrieved = state.get("retrieved", [])
    if not isinstance(retrieved, list):
        return sources
    for record in retrieved:
        if (
            not isinstance(record, dict)
            or not isinstance(record.get("sourceId"), str)
            or not isinstance(record.get("sourceVersion"), str)
        ):
            continue
        source_id = record["sourceId"]
        source = sources.setdefault(source_id, {"versions": [], "records": []})
        if record["sourceVersion"] not in source["versions"]:
            source["versions"].append(record["sourceVersion"])
        source["records"].append(record)
    return sources


def check_rationales(
    content: object,
    state: dict[str, Any],
    specification: AgentSpecification,
) -> list[dict[str, Any]] | str:
    """Validate explanation structure, values and citations under sections 4.11 and 4.14."""
    checks = rationale_checks(content, state, specification)
    if checks:
        return failed_checks_outcome(checks)
    return cast(list[dict[str, Any]], json.loads(cast(str, content))["rationales"])


def rationale_checks(
    content: object,
    state: dict[str, Any],
    specification: AgentSpecification,
) -> list[dict[str, str]]:
    """Report the failed explanation checks under sections 4.4, 4.11 and 4.14."""
    if not isinstance(content, str):
        return [{"code": "schema"}]
    try:
        answer = json.loads(content)
        Draft202012Validator(specification.output_schemas["explanation"]).validate(answer)
    except (json.JSONDecodeError, TypeError, ValidationError):
        return [{"code": "schema"}]
    options = state.get("options")
    if not isinstance(options, list):
        return [{"code": "schema"}]
    option_ids: list[str] = []
    option_values: dict[str, set[str]] = {}
    for option in options:
        if not isinstance(option, dict) or not isinstance(option.get("optionId"), str):
            return [{"code": "schema"}]
        option_id = option["optionId"]
        values = option.get("values")
        if not isinstance(values, list):
            return [{"code": "schema"}]
        names = {
            value["name"]
            for value in values
            if isinstance(value, dict) and isinstance(value.get("name"), str)
        }
        if len(names) != len(values):
            return [{"code": "schema"}]
        option_ids.append(option_id)
        option_values[option_id] = names
    if len(set(option_ids)) != len(option_ids):
        return [{"code": "schema"}]
    rationales = answer["rationales"]
    rationale_ids = [item["optionId"] for item in rationales]
    if len(rationale_ids) != len(option_ids) or set(rationale_ids) != set(option_ids):
        return [{"code": "rationale-set"}]
    sources = retrieved_sources(state)
    identifiers = {*option_ids, *sources}
    for option in options:
        for rule_result in option["ruleResults"]:
            if not isinstance(rule_result, dict):
                continue
            for key in ("ruleSet", "rule"):
                value = rule_result.get(key)
                if isinstance(value, str):
                    identifiers.add(value)
    identifiers_by_length = sorted(
        identifiers, key=lambda identifier: (-len(identifier), identifier)
    )
    checks = []
    for rationale in rationales:
        option_id = rationale["optionId"]
        text = rationale["text"]
        if any(
            value_name not in option_values[option_id]
            for value_name in _VALUE_REFERENCE.findall(text)
        ):
            checks.append({"code": "unknown-value", "optionId": option_id})
        text_without_references = _VALUE_REFERENCE.sub("", text)
        for identifier in identifiers_by_length:
            text_without_references = text_without_references.replace(identifier, "")
        if re.search(r"\d", text_without_references):
            checks.append({"code": "number-in-text", "optionId": option_id})
    for rationale in rationales:
        for source_id in rationale["citations"]:
            source = sources.get(source_id)
            if source is None or len(source["versions"]) != 1:
                check = {"code": "citation-not-retrieved", "optionId": rationale["optionId"]}
                if check not in checks:
                    checks.append(check)
    return checks


def _needs_template(
    state: dict[str, Any],
    specification: AgentSpecification,
    ports: AgentStepPorts,
) -> bool:
    if state.get("budgetStop") == "budget-exhausted":
        _mark_budget_stop(state, ports)
        return True
    use = _budget_use(state)
    if use["tokens"] >= specification.budgets.tokens:
        _mark_budget_stop(state, ports)
        return True
    try:
        start = parse_utc_timestamp(state["runStartedAt"])
    except (KeyError, TypeError, ValueError):
        raise AgentStepFailed("output-invalid") from None
    remaining = (
        start + timedelta(seconds=specification.budgets.wall_clock_seconds) - datetime.now(UTC)
    ).total_seconds()
    if remaining <= 0:
        _mark_budget_stop(state, ports)
        return True
    return False


def _apply_template(
    state: dict[str, Any], definition: WorkflowDefinition, ports: AgentStepPorts
) -> None:
    explain(state, definition, cast(Ports, None))
    state["citations"] = []
    state["searchComplete"] = False
    _mark_budget_stop(state, ports)


def _explanation_data(state: dict[str, Any]) -> dict[str, Any]:
    options: list[dict[str, Any]] = []
    for option in sorted(
        state["options"],
        key=lambda item: (item.get("rank") is None, item.get("rank") or 0),
    ):
        options.append(
            {
                "optionId": option["optionId"],
                "feasible": option.get("feasible"),
                "ranked": option.get("rank") is not None,
                "valueNames": [value["name"] for value in option.get("values", [])],
                "ruleResults": [
                    {
                        key: value[key]
                        for key in ("ruleSet", "rule", "result", "reason")
                        if key in value
                    }
                    for value in option.get("ruleResults", [])
                ],
            }
        )
    sources = []
    for source_id, source in retrieved_sources(state).items():
        if len(source["versions"]) != 1:
            continue
        fields: dict[str, Any] = {}
        for record in source["records"]:
            record_fields = record.get("fields")
            if isinstance(record_fields, dict):
                for name, value in record_fields.items():
                    if name not in fields:
                        fields[name] = value
        sources.append(
            {
                "sourceId": source_id,
                "source": source["records"][0].get("source"),
                "fieldNames": sorted(fields),
                "texts": {
                    name: value
                    for name, value in fields.items()
                    if isinstance(value, str) and not re.search(r"\d", value)
                },
            }
        )
    return {
        "rankingObjective": state.get("rankingObjective"),
        "options": options,
        "sources": sources,
    }


def _store_cited_excerpts(
    rationales: list[dict[str, Any]],
    state: dict[str, Any],
    excerpts: ExcerptPort,
) -> list[dict[str, str]]:
    sources = retrieved_sources(state)
    cited_source_ids = sorted(
        {source_id for rationale in rationales for source_id in rationale["citations"]}
    )
    citations: list[dict[str, str]] = []
    for source_id in cited_source_ids:
        source = sources[source_id]
        version = source["versions"][0]
        records = source["records"]
        try:
            labels = [
                Label(DataClass[record["dataClass"]], frozenset(record["restrictions"]))
                for record in records
            ]
            combined = combine(labels)
        except (KeyError, TypeError, ValueError):
            raise AgentStepFailed("output-invalid") from None
        label = {
            "dataClass": combined.data_class.name,
            "restrictions": sorted(combined.restrictions),
        }
        content = {"source": source_id, "version": version, "records": records}
        try:
            evidence_hash = excerpts.store(content, label)
        except ContentFreeError as error:
            raise AgentStepFailed(error.code) from None
        if not is_digest(evidence_hash):
            raise AgentStepFailed("output-invalid")
        citations.append({"source": source_id, "version": version, "hash": evidence_hash})
    return citations


def explain_with_agent(
    state: dict[str, Any],
    definition: WorkflowDefinition,
    specification: AgentSpecification,
    ports: AgentStepPorts,
    *,
    excerpts: ExcerptPort,
) -> list[str]:
    """Explain the fixed rules ranking with a bounded repair under sections 4.4 and 4.12."""
    if not state.get("options"):
        return []
    if _needs_template(state, specification, ports):
        _apply_template(state, definition, ports)
        return []
    messages = assemble(specification.prompt_text, _explanation_data(state))
    interaction_hashes: list[str] = []
    for attempt in range(2):
        try:
            response = _call_model(
                state,
                definition,
                specification,
                ports,
                messages,
                tools=None,
                response_schema=narrow_schema(
                    specification.output_schemas["explanation"],
                    source_ids=[
                        source_id
                        for source_id, source in retrieved_sources(state).items()
                        if len(source["versions"]) == 1
                    ],
                    option_ids=[option["optionId"] for option in state["options"]],
                ),
                schema_name="explanation",
                opens_round=False,
            )
        except AgentStepFailed:
            if state.get("budgetStop") == "budget-exhausted":
                _apply_template(state, definition, ports)
                return interaction_hashes
            raise
        interaction_hashes.append(response["interactionHash"])
        checks = rationale_checks(response.get("content"), state, specification)
        if not checks:
            rationales_or_failure = cast(
                list[dict[str, Any]], json.loads(response["content"])["rationales"]
            )
            citations = _store_cited_excerpts(rationales_or_failure, state, excerpts)
            state["citations"] = citations
            rationale_by_id = {
                rationale["optionId"]: rationale for rationale in rationales_or_failure
            }
            for option in state["options"]:
                rationale = rationale_by_id[option["optionId"]]
                option["rationale"] = {
                    "text": rationale["text"],
                    "origin": "ai",
                    "citations": rationale["citations"],
                }
            return interaction_hashes
        failure = failed_checks_outcome(checks)
        if attempt == 1:
            event = "citations.failed" if failure == "citations-failed" else "output.invalid"
            ports.records.record(event, failure)
            raise AgentStepFailed(failure)
        messages.append(repair_message(response.get("content"), checks))
        if _needs_template(state, specification, ports):
            _apply_template(state, definition, ports)
            return interaction_hashes
    raise AgentStepFailed("output-invalid")


def validate_agent_options(state: dict[str, Any], definition: WorkflowDefinition) -> None:
    """Validate agent rationales and proposal citations under sections 4.4 and 4.14."""
    try:
        _validate_options(state, definition, rationale=False)
    except ContentFreeError:
        raise
    sources = retrieved_sources(state)
    citations = state.get("citations")
    if not isinstance(citations, list):
        raise ContentFreeError("output-invalid")
    citation_sources: set[str] = set()
    for citation in citations:
        if (
            not isinstance(citation, dict)
            or set(citation) != {"source", "version", "hash"}
            or not isinstance(citation.get("source"), str)
            or not isinstance(citation.get("version"), str)
            or not is_digest(citation.get("hash"))
        ):
            raise ContentFreeError("output-invalid")
        source_id = citation["source"]
        source = sources.get(source_id)
        if source is None or source["versions"] != [citation["version"]]:
            raise ContentFreeError("output-invalid")
        citation_sources.add(source_id)
    for option in state["options"]:
        rationale = option.get("rationale")
        if (
            not isinstance(rationale, dict)
            or set(rationale) != {"text", "origin", "citations"}
            or not isinstance(rationale.get("text"), str)
            or not rationale["text"]
            or not isinstance(rationale.get("citations"), list)
        ):
            raise ContentFreeError("output-invalid")
        rationale_sources = rationale["citations"]
        if rationale["origin"] == "ai":
            if any(
                not isinstance(source_id, str) or source_id not in citation_sources
                for source_id in rationale_sources
            ):
                raise ContentFreeError("output-invalid")
        elif rationale["origin"] == "calculated":
            if rationale_sources:
                raise ContentFreeError("output-invalid")
        else:
            raise ContentFreeError("output-invalid")
