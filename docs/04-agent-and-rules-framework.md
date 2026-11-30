# 4. Agent and rules framework

This document describes how deterministic rules and bounded agents work together. It is the core mechanism of the reference architecture and applies to every use case built on it: the framework provides the workflow, the tool gateway, the rule-set contract, the budgets and the validation steps; a use case adds configuration, tools, rule sets and prompts.

## 4.1 Division of labour

| Concern | Workflow code | Deterministic services | Agent (model) | People |
| --- | --- | --- | --- | --- |
| Order of the steps, checkpoints, retries | Owns it | | | |
| Reading sources | Calls tools for context | Tools return values with source versions | Chooses which tools to call and with which arguments | |
| Numbers: dates, quantities, limits, costs | | Compute them | Never; explains them | |
| Feasibility and rule results | | Compute them | Never; may pre-check | |
| Ranking of feasible options | Requests it | Computes it with the objective of the use-case owner | Explains it; cannot change it | Use-case owner defines the objective |
| Interpreting free text, choosing candidates, drafting | | | Does it | |
| Non-binding actions (R3) | Requests them after the rules check | Limits rule set; action executor performs them | Never | Set the limits |
| Approval and commit | Routes | | Never | Decide and commit |

## 4.2 Decision rights

Each decision type, and each agent working for it, has a maximum decision right. The right determines which tool categories an agent may receive. It is enforced through identities and tool manifests, not through prompts.

| Right | Name | What the solution may do | Agent tool categories | Stays with people |
| --- | --- | --- | --- | --- |
| R0 | Inform | Read, search, summarise, alert, show status | Read, retrieval | Every decision and action |
| R1 | Recommend | Propose options with evidence, trade-offs and the approvals each option requires; draft the texts that present them | Read, retrieval, calculation, rule pre-check | The choice between options; every action |
| R2 | Draft for approval | Prepare a document or a change that becomes a controlled record once a person approves and releases it | As R1, plus drafting into a controlled template | Review, approval and release |
| R3 | Act within limits | Take non-binding, reversible actions within limits set by the use-case owner, through the action executor | As R1; actions are never agent tools, the workflow requests them | Setting the limits; any binding commitment |
| R4 | Commit after approval | Write an approved change into a system of record | Not available | Not granted: people commit |

- A right is raised only by a governance decision, after the risk assessment of the function. The reference architecture never goes beyond R3.
- R3 is switched on per decision type. With R3 switched off, the workflow never requests an action.

## 4.3 Anatomy of a bounded agent

![Anatomy of a bounded agent](images/bounded-agent-anatomy.svg)

An agent is a step in a workflow, not a free-running process. The step has a goal, a closed tool manifest, a model role, an output schema and budgets. Within these bounds, the model decides which tools and sources to consult, in which order, which candidates to nominate and how to explain them. These input-dependent choices are the agentic part; everything around them is ordinary, testable code.

## 4.4 The standard workflow

```mermaid
sequenceDiagram
    autonumber
    participant WF as Workflow
    participant M as Model endpoint
    participant TG as Tool gateway
    participant T as Tools
    participant R as Rules service
    participant DS as Decision service
    participant L as Decision log
    WF->>DS: Open a run for the case
    DS->>L: run.started with input snapshot hash
    DS-->>WF: Run ID and signed run token
    WF->>TG: Context reads (deterministic)
    TG->>T: Read
    T-->>TG: Values with source versions
    TG-->>WF: Context
    loop Agent round, within budgets
        WF->>M: Instructions, context as delimited data, tool declarations
        M-->>WF: Proposed tool calls
        WF->>TG: Execute call with the run token
        TG->>TG: Manifest, schema, scope, budget, data class
        TG->>T: Call
        T-->>TG: Result with sources
        TG->>L: tool.called with result hash
        TG-->>WF: Result
        WF->>M: Result as data
    end
    M-->>WF: Nominated candidates (structured output)
    WF->>R: Evaluate candidates
    R-->>WF: Rule results per candidate
    opt Defined trigger, for example no feasible option
        WF->>M: Second round with the rule results
    end
    WF->>R: Rank feasible options by the objective
    R-->>WF: Ranking
    WF->>M: Explain the ranking
    M-->>WF: Rationale with citations
    WF->>WF: Validate schema, citations, numbers, labels
    WF->>DS: Proposal version with content hash
    DS->>L: proposal.versioned
```

| Step | Owner | Rule |
| --- | --- | --- |
| Open the run | Workflow and decision service | A validated event opens or updates a case. The workflow asks the decision service to open a run; the decision service creates the run record (agent and version, access scope, budgets) and issues a signed run token. The run records an input snapshot with the source versions used. |
| Gather context | Workflow | Deterministic reads through the tool gateway; no model involved. |
| Agent rounds | Agent, within budgets | The model proposes tool calls; the workflow executes them through the tool gateway and returns results as data. A second round runs only on triggers defined in the agent specification. |
| Nominate | Agent | Structured output: candidate options and the sources they rely on. The agent may nominate a candidate it expects to fail, so that the comparison shows why it was rejected. |
| Evaluate | Rules service | Every candidate is evaluated by the authoritative rule sets, regardless of any pre-check during the rounds. |
| Rank | Rules service, requested by the workflow | The rules service ranks feasible options by the objective of the use-case owner. |
| Act within limits | Workflow and action executor | Only if R3 is switched on for the decision type and the limits rule set passes ([protocol](05-decision-and-action-protocol.md#55-non-binding-actions)). |
| Explain | Agent | Rationale and texts cite option IDs and source IDs; values are referenced, not restated as free numbers. |
| Validate | Workflow | Output schema, citations, numbers from tools, labels. One bounded repair attempt for an invalid output. |
| Submit | Workflow | A proposal version with a content hash goes to the decision service. |

### Outcomes of a run

| Outcome | Condition | Continuation |
| --- | --- | --- |
| Proposal | At least one feasible option and a valid output | Queued to the accountable approver |
| Proposal, search incomplete | A budget stopped the search after at least one feasible option was validated | Queued, marked as incomplete; the approver may request a new search |
| No supported option | No feasible option after the permitted rounds, or a budget stop without a validated feasible option | Escalated to the escalation owner of the decision type; non-binding actions are cancelled |
| Stopped | Invalid input, failed validation, an output still invalid after one repair, or failed citations | Visible failure with an outcome code in the run trace; no proposal |

An unknown fact (for example a missing document or an unavailable source) stays unknown. It never counts as a pass.

## 4.5 Agent specification

Every agent is declared in configuration. The specification is versioned and released like code.

| Field | Meaning |
| --- | --- |
| Identifier and version | Stable name; a new version for every change of prompt, tools, budgets or output schema |
| Purpose | One sentence: what the agent finds, nominates or drafts |
| Decision right | R0, R1, R2 or R3 (R3 applies to the workflow, never to the agent's tools) |
| Zone and model role | Where it runs and which model role it uses |
| Prompt template | Versioned instructions; no real data, no sensitive examples, no expected results |
| Tool manifest | The closed list of tools; derived from the decision right and validated against it at release |
| Output schema | JSON schema of the structured output |
| Budgets | Tool calls, rounds, wall-clock time and tokens per run; optional cost limit |
| Second-round triggers | The conditions that permit another round |
| Access scope rule | How the scope of a run is determined ([section 4.13](#413-access-scope)) |
| Evaluation set | The cases that qualify the agent ([evaluation](14-evaluation-and-governance.md)) |

```yaml
# Illustrative specification of the hello-world agent of the reference implementation
agent: hello-explorer
version: 1
purpose: Find candidate options for a hello request and explain their trade-offs.
decision_right: R1
zone: local
model_role: reasoning
prompt: hello-explorer-v1
output_schema: hello-options-v1
tools:
  - get_reference_record     # read
  - search_guidance          # retrieval
  - estimate_effort          # calculation
budgets:
  tool_calls: 8
  rounds: 2
  wall_clock_seconds: 45
  tokens: 30000
second_round_triggers: [no_feasible_option]
access_scope: decision
evaluation_set: hello-v1
```

## 4.6 Tools and the tool gateway

### Tool design rules

- **Typed and strict.** Each tool has a JSON schema for its arguments with `additionalProperties: false`. Free-form paths, URLs, queries, methods or identities are not arguments.
- **Categorised.** Each tool declares its category: read, retrieval, calculation, rule pre-check or drafting. The release pipeline checks the categories against the decision right of every agent that uses the tool.
- **Scoped to the run.** The tool gateway takes the access scope from the verified run token. The model cannot widen it through arguments.
- **No writes to systems of record.** Agents read. Drafting tools (R2) write only into the solution's draft store: draft records in the operational store, linked to their evidence, which become controlled records only when a person approves and releases them in the target system.
- **Results carry provenance.** Every record in a result carries its source system, source ID, source version and retrieval time, so that citations can be checked.
- **Results are data.** Results return to the model as delimited data, never as instructions.
- **Content-free errors.** A failed or refused call returns an outcome code (for example `source-unavailable`, `source-refused`, `budget-exhausted`), never the text of an exception.
- **Bounded.** Every call has a timeout and a size limit.

### Responsibilities of the tool gateway

| Check | Behaviour |
| --- | --- |
| Callers | The workflow host for agent tool calls; the decision service (re-check) and the evaluation runner for reads and rule evaluation. Every call presents a run token |
| Manifest | The tool must be in the manifest of the agent and version that the run token names |
| Arguments | Validated against the tool schema before any call |
| Access scope | Taken from the run token and applied by the tool implementation, for example as a filter before retrieval |
| Budget | Tool calls and time are counted against the run's budget; an exhausted budget refuses further calls. Rounds and model tokens are counted by the workflow host, because model calls do not pass through the gateway; model endpoints enforce quotas per caller as a backstop |
| Data class | A result may reach a model only if its data class is permitted for the model endpoint of the zone |
| Record | Each call is logged: run, agent, tool, arguments hash, result hash, sources, duration and outcome code; the result content is stored as evidence |

The workflow host holds no credentials for systems of record. Tools that read systems of record call the connector host, which holds the read credentials ([logical architecture](03-logical-architecture.md#35-deployment-units)).

### Trust model of the run

The workflow host processes untrusted content and model output, so the policy that the tool gateway enforces must not come from it:

- The decision service opens every run. It creates the run record (case, decision type, agent and version, access scope, budgets) in tables that the workflow host cannot write, and it issues a signed, short-lived **run token** bound to the run ID, the agent version and the scope.
- The workflow host presents the run token with every tool call. The tool gateway verifies the signature and expiry and takes manifest, scope and budgets from the token and the run record, never from the request.
- A run token cannot be widened or reused for another run; a refused token is recorded as `tool.refused` and raises a security event.

### Retrieval tools and the index

Retrieval tools search an index of approved sources in the local zone (vector and full-text search in SQL Server).

| Concern | Rule |
| --- | --- |
| Sources | Only approved, current versions of documents from their authoritative systems; drafts and unapproved content are never indexed |
| Indexing | An indexing job in the `tool-gateway` unit reads source changes through `connector-host`, splits documents into segments, computes embeddings with the embedding model of the local zone and stores each segment with source ID, version and access attributes |
| Withdrawal | A superseded or withdrawn source is removed from the index within one indexing cycle and supersedes every open proposal version that cites it ([protocol](05-decision-and-action-protocol.md#52-decision-lifecycle)) |
| Search | The access filter of the run is applied before the search; exact vector search is combined with full-text search; results carry source ID and version for citations |
| Evidence | Cited excerpts are stored as evidence content as they were shown, so that decisions stay verifiable after the source changes |

## 4.7 Rule sets

Rule sets compute feasibility. They are deterministic, versioned, owned by a named business function and tested with golden cases.

### Capability contract

Every deterministic capability, whether a rule set or a calculation, has a contract with five elements:

| Element | Content |
| --- | --- |
| Inputs | The facts it needs, each with its source and version |
| Method and owner | The rule or calculation method, and the business function that owns it |
| Output | The result and its unit |
| Behaviour when not assessable | What is returned if an input is missing, stale or contradictory |
| Tests | Golden cases that fix the expected results, including the not-assessable cases |

### Result model

Each rule returns one of four results for an option:

| Result | Meaning | Effect on feasibility |
| --- | --- | --- |
| `pass` | The rule is satisfied | None |
| `warning` | Satisfied with a condition that a person must acknowledge | Feasible; the acknowledgement becomes part of the approval |
| `fail` | The rule is violated | Not feasible; the reason is shown |
| `not_assessed` | The rule cannot be evaluated | Not feasible for mandatory rules; shown as not assessed, never as passed |

```json
{
  "ruleSet": "hello-limits",
  "ruleSetVersion": "1.2.0",
  "option": "OPT-2",
  "results": [
    {
      "rule": "within-limit",
      "result": "warning",
      "reason": "near-limit",
      "facts": [
        { "name": "value", "value": 104, "source": "sample-record", "sourceId": "R-17", "sourceVersion": "7" }
      ]
    }
  ],
  "feasible": true,
  "acknowledgementsRequired": ["near-limit"]
}
```

### Rule set specification

| Field | Meaning |
| --- | --- |
| Identifier and version | Semantic version; the version is recorded with every evaluation |
| Owner | Business function that approves changes |
| Implementation | Code module with a fixed interface, composed from the generic building blocks where they fit; simple parameterised rules may use a decision table |
| Parameters | Thresholds and limits, held in configuration and released with the rule set |
| Inputs and outputs | Facts with sources; results per rule and option |
| Not-assessable behaviour | Per input: missing, stale, contradictory |
| Golden tests | Expected results for representative and boundary cases |
| Classification | Whether the rule set supports a safety-relevant function; if so, it runs in its own deployment unit and follows the operator's qualification process |

### Generic building blocks

The framework provides parameterised building blocks for checks that recur across use cases. A rule set composes them with its own parameters and adds rules of its own behind the same interface where no block fits. Each block returns the result model above, names the facts it used and returns `not_assessed` when an input is missing, stale or contradictory.

| Building block | Checks | Parameters | Typical results |
| --- | --- | --- | --- |
| Threshold | A value against a lower limit, an upper limit or both | Limits, optional warning band, unit | `fail` outside the limits; `warning` inside the warning band |
| Date window | A date against a validity period or a deadline | Start and end, or the reference dates; tolerance | `fail` outside the window; `warning` within the tolerance |
| Date order | One date before another, with a minimum gap | Minimum gap; optional working calendar | `fail` if the order or the gap is violated |
| Required evidence | Evidence items of the required kinds are present and valid on the relevant date | Required kinds, validity rule | `fail` if an item is missing or not valid |
| Allowed values | A value or code against an allowed list or a deny list | Reference to the list and its version | `fail` for a value outside the allowed list or on the deny list |
| Input freshness | The age of each input against a maximum age per source | Maximum age per source | `not_assessed` if an input is older than allowed |

Building blocks are versioned with the framework; their parameters are versioned with the rule set that uses them. Each block has its own golden tests, and a rule set adds golden cases for its parameters. The sample rule set `hello-limits` combines the threshold and input freshness blocks.

### Ranking objective

The use-case owner defines the order in which feasible options are preferred, as an ordered list of criteria (for example: no unacknowledged warning; then the smallest delay; then the lowest cost). The rules service applies it. The agent explains the ranking and may add conditions or mitigations, but cannot change the order.

## 4.8 Calculation adapters

Calculation adapters connect domain engines, for example the scheduling engine of a planning system or a costing service.

- The adapter works on a **scenario copy** in the domain engine. The approved plan or record is never modified.
- Results carry the version of the base data they were calculated on.
- If the engine fails or the base version changes during a run, no option is shown as feasible on that calculation; the result is `not_assessed`.

## 4.9 The rules-only flow

For every workflow, the rules-only flow is built first. It is the same workflow with the agent step replaced by deterministic candidate generation:

| Agent function | Rules-only replacement |
| --- | --- |
| Interpreting free-text messages | A template parser for structured or well-known formats; anything else goes to a person |
| Choosing which candidates to examine | Every candidate from a fixed catalogue or query is submitted to the rules |
| Retrieval of guidance | Not used, or a fixed lookup by key |
| Explanation | A fixed text template that names the rule results |

The rules-only flow serves three purposes:

- **Comparator.** The evaluation runs both flows on the same cases ([evaluation](14-evaluation-and-governance.md)).
- **Fallback.** When a model endpoint is unavailable or a run is stopped, the workflow can fall back to the rules-only flow for that decision type, if the use-case owner enables it.
- **Core.** The agent uses the same rule sets, calculations and ranking.

## 4.10 Model access

- Code refers to **model roles** such as `extraction`, `reasoning`, `drafting` and `embedding`. Configuration maps each role, per zone, to an endpoint, a deployment or model name, an authentication mode and limits.
- All endpoints are **OpenAI-compatible**. Chat Completions with tool calling and structured output is the common denominator. Features that store state on the provider side (stored responses, threads, files, server-side vector stores) are not used.
- Agent roles require a model with reliable tool calling and structured output in the languages of the use case; the evaluation confirms it per model.
- Requests have timeouts. A request is repeated only if it was certainly not sent (no connection, no token). A throttled request waits once for the time the endpoint names. Timeouts after sending are not repeated, so that the budget stays predictable.
- Token usage of every call is recorded, and the cost per case is derived from configured list prices.
- A **model register** lists each model with source, licence, version, deployment, evaluation results, retirement date and planned replacement.

## 4.11 Untrusted content

Partner messages, documents, free-text fields of systems of record and model output are untrusted. Controls apply in layers:

| Control | Where | Effect |
| --- | --- | --- |
| Screening | Cloud zone, before any model reads a partner message | Detected injection attempts and unexpected content are held for a person |
| Delimiting | Every prompt | Untrusted content is passed as an escaped data element, never as instructions |
| No tools for intake models | Cloud zone | The extraction model has no tools and sees only the message |
| Schema validation of model output | Every step | Invalid output stops the step |
| Validation against a system of record | Local zone | A candidate becomes an event only after its facts match the authoritative source |
| Numbers from tools | Every proposal | Model text is never the source of a value shown to a person |
| Display as text | Client applications | Model and partner text is rendered as text, never as markup |

Screening reduces the risk; it does not establish trust. The architectural controls apply whatever the screening reports.

## 4.12 Budgets and stop conditions

| Budget | Typical use |
| --- | --- |
| Tool calls per run | Limits exploration and cost |
| Rounds per run | One round by default; a second round only on defined triggers |
| Wall-clock time per run | Keeps the machine path within its response-time target; waiting for people or actions does not count |
| Tokens per run | Bounds model cost and latency |
| Cost per case (optional) | Derived from tokens and list prices |

The first exhausted budget stops further model requests and tool calls. The run then presents the options already validated, marked as incomplete, or ends as "no supported option".

## 4.13 Access scope

- The decision service sets the scope when it opens the run ([trust model of the run](#trust-model-of-the-run)); the workflow host cannot change it.
- A run started by a person uses that person's rights, as validated by the Decision API.
- A run started by an event has no requesting person. Its scope is the set of attributes that every eligible approver of the decision type holds for the case's organisational unit (for example the unit and the clearance level that the approver role requires), and never wider. Evidence that such a run can cite is therefore visible to every eligible approver.
- Retrieval applies the access filter before the search, not after it.
- Generated content inherits the highest data class and the access restrictions of the sources it cites. When a person opens it, the Decision API checks that person's current rights against each cited source and withholds what the person may not see. A decision whose evidence the approver may not see is routed to a cleared approver.

## 4.14 Structured output, citations and labels

- Every agent output follows its JSON schema and is validated before any further step.
- Every statement that relies on a source cites the source ID and version. A deterministic check confirms that each cited source was retrieved in the same run and is still current. A proposal without valid citations is blocked.
- Client applications label each element of a proposal by its origin: **AI-generated** (model text), **calculated** (deterministic services) or **person** (approvals, reasons, commits).
- No hidden reasoning of the model is requested or stored.

## 4.15 Realisation with Microsoft Agent Framework

The reference implementation will use Microsoft Agent Framework (Python), self-hosted in the `workflow-host` container in both zones.

| Framework concern | Realisation |
| --- | --- |
| Workflow | An Agent Framework workflow: executors connected by edges, with typed messages between the steps |
| Checkpoints | Checkpoint storage in the operational store, so that a restarted replica resumes a run instead of repeating a step |
| Agent step | The framework's chat client against the OpenAI-compatible endpoint of the zone's model role |
| Tools | Declared to the model from the manifest. Their implementations in the agent runtime are thin clients of the tool gateway that carry the run token and no other credentials. The workflow drives the tool loop, so that budgets, rounds and stop conditions are enforced in one place |
| Human decisions | Outside the workflow: the workflow ends with the proposal. The decision service performs the re-check, requests action cancellations and runs the read-back itself |
| Telemetry | Framework and service telemetry through OpenTelemetry, filtered by the content-free logging policy ([decision log and observability](06-decision-log-and-observability.md)) |

## 4.16 Hello-world agents

The reference implementation will contain no use-case logic. Two hello-world agents will demonstrate the framework end to end:

| Agent | Zone | Right | Purpose |
| --- | --- | --- | --- |
| `hello-intake` | Cloud | R0 | Extracts a candidate event from a sample partner message; has no tools |
| `hello-explorer` | Local | R1 | Reads a sample reference record, searches a sample guidance index, nominates two options, explains the ranking |

They use a sample rule set (`hello-limits`), a sample connector backed by a table, and a sample message type. Their scope and tests are described in the [implementation plan](15-implementation-plan.md).

---

Reviewed and curated with the help of AI.
