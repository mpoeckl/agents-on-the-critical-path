"""Grounded explanation tests under sections 4.4, 4.11, 4.12 and 4.14."""

import json
from copy import deepcopy
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from critical_path.agents.agent_step import AgentStepFailed, explore, second_round
from critical_path.agents.explanation import (
    _explanation_data,
    check_rationales,
    explain_with_agent,
    retrieved_sources,
    validate_agent_options,
)
from critical_path.agents.specifications import Budgets
from critical_path.core.canonical import content_hash
from critical_path.core.clock import utc_timestamp
from critical_path.core.errors import ContentFreeError

from tests.model_double import (
    Content,
    Refusal,
    ScriptedModel,
    Status,
    Stopped,
    ToolCalls,
    Truncated,
)
from tests.unit.agents.test_agent_step import (
    DEFINITION,
    SPECIFICATION,
    Switch,
    Tools,
    _nomination,
    _ports,
    _record,
    _state,
)


class Excerpts:
    def __init__(self) -> None:
        self.items: list[tuple[object, dict[str, Any]]] = []

    def store(self, content: object, label: dict[str, Any]) -> str:
        self.items.append((content, label))
        return content_hash({"content": content, "label": label})


def _ranked_state(
    model: ScriptedModel,
    *,
    specification: Any = SPECIFICATION,
) -> tuple[dict[str, Any], Any]:
    model.queue(
        Content("exploration complete"),
        Content(_nomination("option-a", "source-case")),
    )
    ports = _ports(model)
    state = _state()
    explore(state, DEFINITION, specification, ports, data={})
    for index, option in enumerate(state["options"], start=1):
        option.update(
            feasible=True,
            rank=index,
            ruleResults=[
                {
                    "ruleSet": "hello-limits@1.2.0",
                    "rule": "within-limit",
                    "result": "pass",
                }
            ],
        )
    state["rankingObjective"] = "lowest:effortHours"
    state["ruleSets"] = ["hello-limits@1.2.0"]
    return state, ports


def _answer(
    *rationales: tuple[str, str, list[str]],
) -> str:
    return json.dumps(
        {
            "kind": "explanation",
            "rationales": [
                {"optionId": option_id, "text": text, "citations": citations}
                for option_id, text, citations in rationales
            ],
        }
    )


def test_valid_explanation_stores_cited_records_and_combined_label() -> None:
    model = ScriptedModel()
    state, ports = _ranked_state(model)
    second_option = deepcopy(state["options"][0])
    second_option.update(optionId="option-b", rank=2)
    state["options"].append(second_option)
    state["retrieved"].append(
        {
            **_record("source-case"),
            "dataClass": "DC3",
            "restrictions": ["team-a"],
            "fields": {"guidance": "review"},
        }
    )
    model.queue(
        Content(
            _answer(
                ("option-a", "Ranked using {{value:effortHours}} for option-a.", ["source-case"]),
                ("option-b", "Ranked using {{value:effortHours}} for option-b.", ["source-case"]),
            )
        )
    )
    excerpts = Excerpts()

    hashes = explain_with_agent(state, DEFINITION, SPECIFICATION, ports, excerpts=excerpts)

    assert len(hashes) == 1
    assert state["options"][0]["rationale"] == {
        "text": "Ranked using {{value:effortHours}} for option-a.",
        "origin": "ai",
        "citations": ["source-case"],
    }
    assert len(excerpts.items) == 1
    content, label = excerpts.items[0]
    assert content == {
        "source": "source-case",
        "version": "1",
        "records": [
            _record("source-case"),
            {
                **_record("source-case"),
                "dataClass": "DC3",
                "restrictions": ["team-a"],
                "fields": {"guidance": "review"},
            },
        ],
    }
    assert label == {"dataClass": "DC3", "restrictions": ["team-a"]}
    assert state["citations"] == [
        {
            "source": "source-case",
            "version": "1",
            "hash": content_hash({"content": content, "label": label}),
        }
    ]
    assert ports.switch.calls == 3
    request = model.requests[-1]
    assert "tools" not in request
    assert request["response_format"]["json_schema"]["name"] == "explanation"
    schema = request["response_format"]["json_schema"]["schema"]
    rationales = schema["properties"]["rationales"]
    assert rationales["minItems"] == rationales["maxItems"] == 2
    assert rationales["items"]["properties"]["optionId"]["enum"] == ["option-a", "option-b"]
    assert set(rationales["items"]["properties"]["citations"]["items"]["enum"]) == {
        "source-case",
        "candidate-source-a",
        "candidate-source-b",
    }
    explanation_data = json.loads(request["messages"][1]["content"][6:-7])
    assert explanation_data["rankingObjective"] == "lowest:effortHours"
    assert explanation_data["options"] == [
        {
            "optionId": "option-a",
            "feasible": True,
            "ranked": True,
            "valueNames": ["effortHours"],
            "ruleResults": [
                {
                    "ruleSet": "hello-limits@1.2.0",
                    "rule": "within-limit",
                    "result": "pass",
                }
            ],
        },
        {
            "optionId": "option-b",
            "feasible": True,
            "ranked": True,
            "valueNames": ["effortHours"],
            "ruleResults": [
                {
                    "ruleSet": "hello-limits@1.2.0",
                    "rule": "within-limit",
                    "result": "pass",
                }
            ],
        },
    ]


def test_explanation_data_orders_options_and_summarises_citable_sources() -> None:
    model = ScriptedModel()
    state, _ = _ranked_state(model)
    option = state["options"][0]
    state["options"] = [
        {**deepcopy(option), "optionId": "option-3", "rank": None, "feasible": False},
        {**deepcopy(option), "optionId": "option-2", "rank": 2},
        {**deepcopy(option), "optionId": "option-4", "rank": None, "feasible": False},
        {
            **deepcopy(option),
            "optionId": "option-1",
            "rank": 1,
            "values": [*option["values"], {"name": "cost", "value": 123}],
        },
    ]
    state["retrieved"] = [
        {
            **_record("source-17"),
            "fields": {
                "quantity": 42,
                "timestamp": "2026-01-01",
                "title": "Guidance",
                "text": "first value",
                "unsafe": "value 9",
            },
        },
        {
            **_record("source-17"),
            "fields": {"text": "second value", "unsafe": "safe", "extra": "information"},
        },
        {**_record("source-18"), "fields": {"description": "more guidance"}},
        _record("source-19"),
        {**_record("source-19"), "sourceVersion": "2"},
    ]

    data = _explanation_data(state)

    assert [option["optionId"] for option in data["options"]] == [
        "option-1",
        "option-2",
        "option-3",
        "option-4",
    ]
    assert [option["ranked"] for option in data["options"]] == [True, True, False, False]
    assert [option["valueNames"] for option in data["options"]] == [
        ["effortHours", "cost"],
        ["effortHours"],
        ["effortHours"],
        ["effortHours"],
    ]
    assert data["sources"] == [
        {
            "sourceId": "source-17",
            "source": "sample-record",
            "fieldNames": ["extra", "quantity", "text", "timestamp", "title", "unsafe"],
            "texts": {"extra": "information", "text": "first value", "title": "Guidance"},
        },
        {
            "sourceId": "source-18",
            "source": "sample-record",
            "fieldNames": ["description"],
            "texts": {"description": "more guidance"},
        },
    ]
    without_identifiers = deepcopy(data)
    for option in without_identifiers["options"]:
        option.pop("optionId")
        for result in option["ruleResults"]:
            result.pop("ruleSet")
    for source in without_identifiers["sources"]:
        source.pop("sourceId")
    assert not any(character.isdigit() for character in json.dumps(without_identifiers))


def test_free_number_is_repaired_once_and_second_invalid_is_recorded() -> None:
    model = ScriptedModel()
    state, ports = _ranked_state(model)
    model.queue(
        Content(_answer(("option-a", "Cost is 6.", []))),
        Content(_answer(("option-a", "The 6-hour option.", []))),
    )
    with pytest.raises(AgentStepFailed, match="output-invalid"):
        explain_with_agent(state, DEFINITION, SPECIFICATION, ports, excerpts=Excerpts())

    assert len(model.requests) == 4
    repair = json.loads(model.requests[-1]["messages"][-1]["content"].split("<data>", 1)[1][:-7])
    assert repair == {
        "failedChecks": [{"code": "number-in-text", "optionId": "option-a"}],
        "outcome": "output-invalid",
        "output": _answer(("option-a", "Cost is 6.", [])),
    }
    assert ports.records.events == [("output.invalid", "output-invalid")]


def test_unknown_citation_is_repaired_then_recorded_as_citation_failure() -> None:
    model = ScriptedModel()
    state, ports = _ranked_state(model)
    model.queue(
        Content(_answer(("option-a", "Uses the source.", ["not-retrieved"]))),
        Content(_answer(("option-a", "Still uses the source.", ["not-retrieved"]))),
    )

    with pytest.raises(AgentStepFailed, match="citations-failed"):
        explain_with_agent(state, DEFINITION, SPECIFICATION, ports, excerpts=Excerpts())

    assert ports.records.events == [("citations.failed", "citations-failed")]


def test_retrieved_source_with_multiple_versions_cannot_be_cited() -> None:
    model = ScriptedModel()
    state, _ = _ranked_state(model)
    state["retrieved"].append({**_record("source-case"), "sourceVersion": "2"})
    assert retrieved_sources(state)["source-case"]["versions"] == ["1", "2"]

    result = check_rationales(
        _answer(("option-a", "Uses the source.", ["source-case"])),
        state,
        SPECIFICATION,
    )

    assert result == "citations-failed"


def test_identifiers_are_removed_longest_first_before_digit_check() -> None:
    model = ScriptedModel()
    state, _ = _ranked_state(model)
    state["retrieved"].append(_record("source-option-a"))
    state["options"][0]["ruleResults"] = [
        {
            "ruleSet": "hello-limits@1.2.0",
            "rule": "limit-7",
            "result": "pass",
        }
    ]

    valid = check_rationales(
        _answer(
            (
                "option-a",
                "hello-limits@1.2.0 and source-option-a support the ranking.",
                ["source-option-a"],
            )
        ),
        state,
        SPECIFICATION,
    )
    invalid = check_rationales(
        _answer(
            (
                "option-a",
                "hello-limits@1.2.0 and source-option-a support 6.",
                ["source-option-a"],
            )
        ),
        state,
        SPECIFICATION,
    )

    assert isinstance(valid, list)
    assert invalid == "output-invalid"


@pytest.mark.parametrize(
    "answer",
    [
        _answer(("option-a", "Uses {{value:unknownValue}}.", [])),
        _answer(("option-a", "A valid explanation.", []), ("option-b", "Missing option.", [])),
    ],
)
def test_unknown_value_or_unexpected_option_is_invalid(answer: str) -> None:
    model = ScriptedModel()
    state, _ = _ranked_state(model)
    assert check_rationales(answer, state, SPECIFICATION) == "output-invalid"


def test_missing_rationale_is_invalid() -> None:
    model = ScriptedModel()
    state, _ = _ranked_state(model)
    state["options"].append(
        {
            **deepcopy(state["options"][0]),
            "optionId": "option-b",
        }
    )

    assert (
        check_rationales(_answer(("option-a", "Valid.", [])), state, SPECIFICATION)
        == "output-invalid"
    )


@pytest.mark.parametrize("stop", ["budgetStop", "tokens", "time"])
def test_budget_stop_uses_template_without_call_and_records_once(stop: str) -> None:
    model = ScriptedModel()
    state, ports = _ranked_state(model)
    specification = SPECIFICATION
    if stop == "budgetStop":
        state["budgetStop"] = "budget-exhausted"
        ports.records.record("budget.exhausted", "budget-exhausted")
    elif stop == "tokens":
        state["budgetUse"]["tokens"] = SPECIFICATION.budgets.tokens
    else:
        specification = replace(
            SPECIFICATION,
            budgets=Budgets(
                SPECIFICATION.budgets.tool_calls,
                SPECIFICATION.budgets.rounds,
                1,
                SPECIFICATION.budgets.tokens,
            ),
        )
        state["runStartedAt"] = utc_timestamp(datetime.now(UTC) - timedelta(seconds=2))
    request_count = len(model.requests)
    excerpts = Excerpts()

    assert explain_with_agent(state, DEFINITION, specification, ports, excerpts=excerpts) == []

    assert len(model.requests) == request_count
    assert state["searchComplete"] is False
    assert state["options"][0]["rationale"]["origin"] == "calculated"
    assert ports.records.events == [("budget.exhausted", "budget-exhausted")]


def test_gateway_budget_stop_is_not_recorded_again_by_template() -> None:
    model = ScriptedModel()
    model.queue(ToolCalls([("search_guidance", {"text": "guidance", "limit": 1})]))
    tools = Tools()
    tools.error = "budget-exhausted"
    ports = _ports(model, tools=tools)
    state = _state()

    with pytest.raises(AgentStepFailed, match="budget-exhausted"):
        explore(state, DEFINITION, SPECIFICATION, ports, data={})

    assert state["budgetStop"] == "budget-exhausted"
    assert ports.records.events == []
    state["options"] = [{"optionId": "option-a", "ruleResults": []}]

    assert explain_with_agent(state, DEFINITION, SPECIFICATION, ports, excerpts=Excerpts()) == []

    assert state["options"][0]["rationale"]["origin"] == "calculated"
    assert ports.records.events == []


def test_explanation_token_overrun_uses_template_without_repair() -> None:
    model = ScriptedModel()
    state, ports = _ranked_state(model)
    specification = replace(SPECIFICATION, budgets=Budgets(8, 2, 240, 40))
    model.queue(Content(_answer(("option-a", "A supported option.", []))))

    assert explain_with_agent(state, DEFINITION, specification, ports, excerpts=Excerpts()) == []

    assert state["searchComplete"] is False
    assert state["options"][0]["rationale"]["origin"] == "calculated"
    assert ports.records.events == [("budget.exhausted", "budget-exhausted")]
    assert len(model.requests) == 3


def test_explanation_after_both_rounds_uses_no_additional_round() -> None:
    model = ScriptedModel()
    specification = replace(SPECIFICATION, budgets=Budgets(2, 2, 240, 30000))
    model.queue(
        Content("exploration complete"),
        Content(_nomination("option-a")),
        Content(_nomination("option-b")),
        Content(
            _answer(
                ("option-a", "First rank uses {{value:effortHours}}.", []),
                ("option-b", "Second rank uses {{value:effortHours}}.", []),
            )
        ),
    )
    ports = _ports(model)
    state = _state()
    explore(state, DEFINITION, specification, ports, data={})
    state["options"][0]["feasible"] = False
    state["options"][0]["ruleResults"] = [{"reason": "not-feasible"}]
    second_round(state, DEFINITION, specification, ports)
    for index, option in enumerate(state["options"], start=1):
        option.update(feasible=True, rank=index, ruleResults=[])
    state["rankingObjective"] = "lowest:effortHours"
    state["ruleSets"] = ["hello-limits@1.2.0"]

    explain_with_agent(state, DEFINITION, specification, ports, excerpts=Excerpts())

    assert state["budgetUse"]["rounds"] == 2
    assert len(model.requests) == 4
    assert ports.tools.workflow == [("list_hello_options", {"objectIds": ["case-1"]})]


@pytest.mark.parametrize(
    ("answer", "code"),
    [
        (Refusal(), "model-refused"),
        (Truncated(), "output-truncated"),
        (Status(400), "model-rejected"),
        (Stopped(), "model-unavailable"),
    ],
)
def test_explanation_model_errors_keep_their_codes(answer: object, code: str) -> None:
    model = ScriptedModel()
    state, ports = _ranked_state(model)
    model.queue(answer)  # type: ignore[arg-type]

    with pytest.raises(AgentStepFailed, match=code):
        explain_with_agent(state, DEFINITION, SPECIFICATION, ports, excerpts=Excerpts())


def test_switch_off_stops_before_explanation_model_request() -> None:
    model = ScriptedModel()
    state, ports = _ranked_state(model)
    ports = replace(ports, switch=Switch([False]))

    with pytest.raises(AgentStepFailed, match="agent-step-off"):
        explain_with_agent(state, DEFINITION, SPECIFICATION, ports, excerpts=Excerpts())

    assert len(model.requests) == 2


def test_no_options_makes_no_model_call() -> None:
    model = ScriptedModel()
    state, ports = _ranked_state(model)
    state["options"] = []
    request_count = len(model.requests)

    assert explain_with_agent(state, DEFINITION, SPECIFICATION, ports, excerpts=Excerpts()) == []
    assert len(model.requests) == request_count


def test_validate_agent_options_accepts_ai_and_template_rationales() -> None:
    model = ScriptedModel()
    state, ports = _ranked_state(model)
    model.queue(Content(_answer(("option-a", "Uses {{value:effortHours}}.", ["source-case"]))))
    explain_with_agent(state, DEFINITION, SPECIFICATION, ports, excerpts=Excerpts())
    validate_agent_options(state, DEFINITION)

    state["options"][0]["rationale"] = {
        "text": "Calculated explanation",
        "origin": "calculated",
        "citations": [],
    }
    state["citations"] = []
    validate_agent_options(state, DEFINITION)


def test_validate_agent_options_rejects_unregistered_citation_or_version() -> None:
    model = ScriptedModel()
    state, ports = _ranked_state(model)
    model.queue(Content(_answer(("option-a", "Uses source.", ["source-case"]))))
    explain_with_agent(state, DEFINITION, SPECIFICATION, ports, excerpts=Excerpts())

    state["options"][0]["rationale"]["citations"] = ["not-cited"]
    with pytest.raises(ContentFreeError, match="output-invalid"):
        validate_agent_options(state, DEFINITION)

    state["options"][0]["rationale"]["citations"] = ["source-case"]
    state["citations"][0]["version"] = "2"
    with pytest.raises(ContentFreeError, match="output-invalid"):
        validate_agent_options(state, DEFINITION)
