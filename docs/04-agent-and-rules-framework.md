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
- R3 is switched on per decision type. With R3 switched off, the workflow requests no action and the action executor sends none.

## 4.3 Anatomy of a bounded agent

![Anatomy of a bounded agent: the model proposes tool calls, the workflow executes them through the tool gateway, and the rules service evaluates the candidates and ranks the feasible options](images/bounded-agent-anatomy.svg)

An agent is a step in a workflow, not a free-running process. The step has a goal, a closed tool manifest, a model role, an output schema and budgets. Within these bounds, the model decides which tools and sources to consult, in which order, which candidates to nominate and how to explain them. These input-dependent choices are the agentic part; everything around them is ordinary, testable code.

## 4.4 The standard workflow

```mermaid
sequenceDiagram
    accTitle: Standard workflow of a run with a bounded agent
    accDescr: The workflow asks the decision service to open a run. The decision service records run.started and returns the run ID and a signed run token. The workflow reads context through the tool gateway. In each agent round within the budgets, the model proposes tool calls, and the workflow executes each call with the run token through the tool gateway, which checks manifest, schema, scope, budget and data class, calls the tool, records tool.called with the result hash and returns the result to the model as data. The model nominates candidates, which the rules service evaluates. On a defined trigger, an optional second round returns new or changed candidates, which the rules service evaluates as well. The rules service ranks the feasible options, the model explains the ranking with citations, and the workflow validates schema, citations, numbers and origin labels before it submits a proposal version, recorded as proposal.versioned.
    autonumber
    participant WF as Workflow
    participant M as Model endpoint
    participant TG as Tool gateway
    participant T as Tools
    participant R as Rules service
    participant DS as Decision service
    participant L as Decision log
    WF->>DS: Open a run for the case
    DS->>L: run.started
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
        M-->>WF: New or changed candidates
        WF->>R: Evaluate them
        R-->>WF: Rule results
    end
    WF->>R: Rank feasible options by the objective
    R-->>WF: Ranking
    WF->>M: Explain the ranking
    M-->>WF: Rationale with citations
    WF->>WF: Validate schema, citations, numbers, origin labels
    WF->>DS: Proposal version
    DS->>L: proposal.versioned
```

| Step | Owner | Rule |
| --- | --- | --- |
| Open the run | Workflow and decision service | A validated event opens or updates a case. The workflow asks the decision service to open a run; the decision service creates the run record (workflow and agent with their versions, access scope, budgets), records the label of the input that triggered the case and issues a signed run token. |
| Gather context | Workflow | Deterministic reads through the tool gateway; no model involved. The values read form the input snapshot of the run, with their source versions. |
| Agent rounds | Agent, within budgets | The model proposes tool calls; the workflow executes them through the tool gateway and returns results as data. A second round runs only on triggers defined in the agent specification. |
| Nominate | Agent | Structured output: candidate options and the sources they rely on. The values of a nominated option come from tool results, never from model output: the standard workflow takes them from the candidate provider of the workflow definition, and a nominated option that the provider does not list is an invalid output. The agent may nominate a candidate it expects to fail, so that the comparison shows why it was rejected. An agent specification can require a complete nomination: every candidate of the candidate provider is then nominated, also those the agent expects to fail, and a nomination that leaves one out is an invalid output, which gets the one repair with the missing candidates named. |
| Evaluate | Rules service | Every candidate is evaluated by the authoritative rule sets, regardless of any pre-check during the rounds. |
| Rank | Rules service, requested by the workflow | The rules service ranks feasible options by the objective of the use-case owner. |
| Act within limits | Workflow and action executor | The workflow requests the non-binding action that its workflow definition names for the first-ranked option, only if R3 is switched on for the decision type and the limits rule set of the decision type passes for that option; the action executor enforces the limits at dispatch ([protocol](05-decision-and-action-protocol.md#55-non-binding-actions)). |
| Explain | Agent | Rationale and texts cite option IDs and source IDs; values are referenced, not restated as free numbers. The model receives the ranked options with the names of their values and their rule results, and the retrieved sources with their field names and their texts that hold no number, so that no number passes through its explanation. |
| Validate | Workflow | Output schema, citations, numbers from tools, origin labels. One bounded repair attempt for an invalid output. |
| Submit | Workflow | A proposal version goes to the decision service, which numbers it, sets its label and content hash, and accepts one version per run, only from the most recent run of the decision and only from a run with a recorded input label ([access scope](#413-access-scope)). |

### Outcomes of a run

| Outcome | Code | Condition | Continuation |
| --- | --- | --- | --- |
| Proposal | `proposal` | At least one feasible option and a valid output | Queued to the accountable approver |
| Proposal, search incomplete | `proposal-incomplete` | A budget stopped the search after at least one feasible option was validated | Queued, marked as incomplete; the approver may request a new search |
| No supported option | `no-supported-option` | No feasible option after the permitted rounds, including no candidate at all (the proposal version then lists no options), or a budget stop without a validated feasible option | Escalated to the escalation owner of the decision type; non-binding actions are cancelled |
| Stopped | The code of the cause, for example `workflow-version-changed`, `output-invalid` or `source-unavailable` | Invalid input, a source that cannot be read, a failed validation of the values of the workflow itself, or a checkpoint of another workflow version (`workflow-version-changed`) | Visible failure with an outcome code in the run trace; no proposal; non-binding actions of the run are cancelled |

When the agent step is switched off or fails (an output still invalid after one repair, failed citations, a refusal, a truncated output, a rejected request or an unavailable model endpoint), the run does not stop. Where the decision type enables the rules-only fallback, the rules-only flow replaces the agent step in the same run (`run.fallback`): the rules evaluate and rank the candidates of the candidate provider, and the fixed text template explains them. When only the explanation fails or cannot run, after the nominated options were evaluated, ranked and, where configured, acted on, the template explains the options already ranked. Without the fallback, the run submits a proposal version without options, which is escalated as having no supported option. The run trace records the outcome code of the agent step in every case. An exhausted budget is not a failure of the agent step: it ends the search ([budgets and stop conditions](#412-budgets-and-stop-conditions)).

An unknown fact (for example a missing document or an unavailable source) stays unknown. It never counts as a pass.

## 4.5 Agent specification

Every agent is declared in configuration. The specification is versioned and released like code.

| Field | Meaning |
| --- | --- |
| Identifier and version | Stable name; a new version for every change of the specification, such as its prompt, tools, budgets or output schema |
| Purpose | One sentence: what the agent finds, nominates or drafts |
| Decision right | R0, R1, R2 or R3 (R3 applies to the workflow, never to the agent's tools) |
| Zone and model role | Where it runs and which model role it uses |
| Prompt template | Versioned instructions; no real data, no sensitive examples, no expected results |
| Tool manifest | The closed list of tools; derived from the decision right and validated against it at release |
| Output schema | JSON schema of the structured outputs: the nomination and the explanation |
| Budgets | Tool calls, rounds, wall-clock time and tokens per run; model calls, tokens and time per message for cloud intake; optional cost limit |
| Second-round triggers | The conditions that permit another round |
| Nomination coverage | `selective` (default: the agent chooses which candidates to nominate) or `complete` (every candidate of the candidate provider, also those the agent expects to fail; a nomination that leaves one out gets the one repair) |
| Access scope rule | How the scope of a run is determined ([section 4.13](#413-access-scope)) |
| Evaluation set | The cases that qualify the agent ([evaluation](14-evaluation-and-governance.md)) |

An intake agent of the cloud zone has decision right R0, no tools and the access scope `message`; its budgets limit, per message, the model calls (`rounds`: the extraction and at most one repair), the tokens and the time ([intake in the cloud zone](#intake-in-the-cloud-zone)).

```yaml
# Illustrative specification of the hello-world agent of the reference implementation
agent: hello-explorer
version: 5
purpose: Find candidate options for a hello request and explain their trade-offs.
decisionRight: R1
zone: local
modelRole: reasoning
prompt: hello-explorer-v4
outputSchema: hello-options-v1
nominationCoverage: complete
tools:
  - get_reference_record     # read
  - search_guidance          # retrieval
  - estimate_effort          # calculation
budgets:
  toolCalls: 8
  rounds: 2
  wallClockSeconds: 1200     # a 7B model on the CPU of a hosted runner
  tokens: 30000
secondRoundTriggers: [no_feasible_option]
accessScope: decision
evaluationSet: hello-v1
```

## 4.6 Tools and the tool gateway

### Tool design rules

- **Typed and strict.** Each tool has a JSON schema for its arguments with `additionalProperties: false`. Free-form paths, URLs, query languages, methods or identities are not arguments; a retrieval tool takes a bounded search text.
- **Categorised.** Each tool declares its category: read, retrieval, calculation, rule pre-check or drafting. The release pipeline checks the categories against the decision right of every agent that uses the tool.
- **Scoped to the run.** The tool gateway takes the access scope from the verified run token. The model cannot widen it through arguments.
- **No writes to systems of record.** Agents read. Drafting tools (R2) write only into the solution's draft store: draft records in the operational store, linked to their evidence, which become controlled records only when a person approves and releases them in the target system.
- **Results carry provenance.** Every record in a result carries its source system, source ID, source version and retrieval time, so that citations can be checked, and its data class and access restrictions, which form the label of the result.
- **Results are data.** Results return to the model as delimited data, never as instructions.
- **Content-free errors.** A failed or refused call returns an outcome code (for example `source-unavailable`, `source-refused`, `budget-exhausted`), never the text of an exception.
- **Bounded.** Every call has a timeout and a size limit.

### Responsibilities of the tool gateway

| Check | Behaviour |
| --- | --- |
| Callers | With a run token: the workflow host for context reads, the candidate provider, agent tool calls and rule evaluation, and the evaluation runner for its runs. Under their own identity: the workflow host for the validation tool of its workflow definition, limited to the objects that the candidate references; the decision service for re-checks ([trust model of the run](#trust-model-of-the-run)); and, in the cloud zone, the intake workflow for rule checks ([intake in the cloud zone](#intake-in-the-cloud-zone)) |
| Manifest | A call that the model proposed must name a tool in the manifest of the agent and version that the run token names; the workflow host marks such calls when it forwards them. A call of the workflow itself, in a run with or without an agent, must name a context tool or the candidate provider of the workflow definition that the run token names |
| Arguments | Validated against the tool schema before any call |
| Access scope | Taken from the run token for the calls of a run and from the proposal version for a re-check, never from the request, and applied by the tool implementation, for example as a filter before retrieval. A validation call has no access scope: it checks the objects that the candidate references and returns only the validation result, never record content |
| Rule evaluation | Within a run, the rule sets and the ranking objective of the workflow definition that the run token names; for a re-check, the rule set versions recorded in the proposal version; never from the request. A ranking evaluates the options again and never ranks results that the caller supplies |
| Budget | Tool calls and time are counted against the run's budget: in a run with an agent, every tool call counts, including the reads of the workflow, and wall-clock time runs from the opening of the run; an exhausted budget refuses further calls. Rounds and model tokens are counted by the workflow host, because model calls do not pass through the gateway; model endpoints enforce quotas per caller as a backstop |
| Data class | A result may reach a model only if its data class is permitted for the model endpoint of the zone |
| Record | Each call is logged: run, agent, tool, arguments hash, result hash, sources with their data class and access attributes, duration and outcome code; the result content is stored as evidence, and the label of the result is recorded for the run ([access scope](#413-access-scope)) |

The workflow host holds no credentials for systems of record. Tools that read systems of record call the connector host, which holds the read credentials ([logical architecture](03-logical-architecture.md#35-deployment-units)).

### Trust model of the run

The workflow host processes untrusted content and model output, so the policy that the tool gateway enforces must not come from it:

- The decision service opens every run in the local zone. It creates the run record (case, decision type, workflow and agent with their versions, access scope, budgets) and records the label of the input that triggered the case, in tables that the workflow host cannot write, and it issues a signed, short-lived **run token** bound to the run ID, the workflow and agent versions and the scope.
- The workflow host presents the run token with every tool call of a run. The tool gateway verifies the signature and expiry and takes manifest, scope and budgets from the token and the run record, never from the request.
- A run token cannot be widened or reused for another run; a refused token is recorded as `tool.refused` and raises a security event.
- A run that resumes after its token has expired receives a new token for the same run. Budget use stays with the run, so a new token never restores a budget.
- A re-check uses no run token: the decision service calls the connector host and the tool gateway under its own identity. They permit it only reads and rule evaluation for the inputs, cited sources and rule sets recorded in the proposal version, within the access scope of the run that produced it, and do not count these calls against the run's budgets.
- A validation call uses no run token either: the tool gateway permits the workflow host only the validation tool of its workflow definition, for the objects that the candidate references, and returns only the validation result, never record content.
- Each environment signs run tokens with its own key, so that a token of an evaluation environment is refused in production.

### Intake in the cloud zone

Cloud intake screens one partner message at a time and extracts a candidate event from it. It is not a run: it has no case, no tools and no access scope beyond its message, so it needs no run token. Its controls:

- The cloud workflow host enforces limits on model calls, tokens and time per message from the specification of the intake agent; the quotas of the cloud model deployment are the backstop.
- Rule checks on released reference data go to the cloud tool gateway, which takes the partner partition from the stored message, never from the request.
- The sender and the time of a candidate event come from the partner partition and the receipt of the stored message, never from model output.
- Intake records stay in the cloud zone, in the cloud ledger and the exchange store; they reach the decision log through the zone exchange only where an intake report type is configured ([records in the cloud zone](06-decision-log-and-observability.md#records-in-the-cloud-zone)).

By default, agents in the cloud zone have no tools; cloud intake only screens and extracts. An adopter who adds tools for a cloud agent also adds run tokens in the cloud zone, issued outside the workflow host ([trust model of the run](#trust-model-of-the-run)); the reference architecture does not include them.

### Retrieval tools and the index

Retrieval tools search an index of approved sources in the local zone (vector and full-text search in SQL Server).

| Concern | Rule |
| --- | --- |
| Sources | Only approved, current versions of documents from their authoritative systems; drafts and unapproved content are never indexed |
| Indexing | An indexing job in the `tool-gateway` unit reads source changes through `connector-host`, splits documents into segments, computes embeddings with the embedding model of the local zone and stores each segment with source ID, version and access attributes. When the embedding model changes, the index is re-embedded before the new model serves queries |
| Withdrawal | A superseded or withdrawn source is removed from the index within one indexing cycle and supersedes every open proposal version that cites it ([protocol](05-decision-and-action-protocol.md#52-decision-lifecycle)) |
| Search | The access filter of the run is applied before the search; exact vector search is combined with a keyword search, which uses full-text search where the instance provides it; results carry source ID and version for citations |
| Evidence | Cited excerpts are stored as evidence content as they were shown, so that decisions stay verifiable after the source changes |

## 4.7 Rule sets

Rule sets compute feasibility. They are deterministic, versioned, owned by a named business function and tested with golden cases.

### Capability contract

Every deterministic capability, whether a rule set or a calculation, has a contract with five elements:

| Element | Content |
| --- | --- |
| Inputs | The facts it needs, each with its source and version, and the **accepted sources** of each fact (for example only the system of record, or also a partner report); a fact from another source counts as missing |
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

The framework provides parameterised building blocks for checks that recur across use cases. A rule set composes them with its own parameters and adds rules of its own behind the same interface where no block fits. Each block returns the result model above, names the facts it used and returns `not_assessed` when an input is missing, stale or contradictory. An input is stale when it is older than the maximum age that the rule set declares for its source; an input of such a source without an observation time counts as missing, and inputs of sources without a declared maximum age are not checked for age.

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

The use-case owner defines the order in which feasible options are preferred, as an ordered list of criteria (for example: no unacknowledged warning; then the smallest delay; then the lowest cost). The last criterion is a stable tie-breaker, for example the option ID, so that equal options always keep the same order. The rules service applies it. The agent explains the ranking but cannot change the order. Conditions or mitigations that the agent suggests are shown as AI-generated suggestions; they become part of an option only through a new evaluation.

## 4.8 Calculation adapters

Calculation adapters connect domain engines, for example the scheduling engine of a planning system or a costing service.

- The adapter works on a **scenario copy** in the domain engine. The approved plan or record is never modified.
- Results carry the version of the base data they were calculated on.
- If the engine fails or the base version changes during a run, no option is shown as feasible on that calculation; the result is `not_assessed`.

## 4.9 The rules-only flow

For every workflow, the rules-only flow is built first. It is the same workflow with the agent step replaced by the candidates of the candidate provider that the workflow definition names ([workflow definition](11-extending-the-framework.md#workflow-definition)):

| Agent function | Rules-only replacement |
| --- | --- |
| Interpreting free-text messages | A template parser for structured or well-known formats; anything else goes to a person |
| Choosing which candidates to examine | Every candidate from the candidate provider, a fixed catalogue or query, is submitted to the rules |
| Retrieval of guidance | Not used, or a fixed lookup by key |
| Explanation | A fixed text template that names the rule results |

The rules-only flow serves three purposes:

- **Comparator.** The evaluation runs both flows on the same cases ([evaluation](14-evaluation-and-governance.md)).
- **Fallback.** When the agent step is switched off or fails ([outcomes of a run](#outcomes-of-a-run)), the rules-only flow replaces it in the same run where the decision type enables the fallback (`run.fallback`); otherwise the run submits a proposal version without options, which the decision service escalates to the escalation owner as having no supported option.
- **Core.** The agent uses the same rule sets, calculations and ranking.

## 4.10 Model access

- Code refers to **model roles** such as `extraction`, `reasoning`, `drafting` and `embedding`. Configuration maps each role, per zone, to an endpoint, a deployment or model name, an authentication mode, limits and an optional sampling temperature (a change of it passes the [release gate](14-evaluation-and-governance.md#145-release-gate) like any other setting behind a model role).
- All endpoints are **OpenAI-compatible**. Chat Completions with tool calling and structured output is the common denominator. Features that store state on the provider side (stored responses, threads, files, server-side vector stores) are not used.
- Agent roles require a model with reliable tool calling and structured output in the languages of the use case; the evaluation confirms it per model.
- Each model role has a **client profile**: the operation it uses (chat completions with tool calling and structured output, or embeddings), the JSON Schema subset that its endpoints accept for structured output and tool arguments, whether tool calls are requested one at a time, and which optional request parameters its endpoints accept, such as the name of the output limit parameter and the number of embedding dimensions. The profile limits what is sent to an endpoint, not what a contract may say. Keywords that shape the output (types, properties, required members, additional properties, items, enumerations, definitions and references, `anyOf`) must be in the subset, and a schema that needs one outside it is refused. Validation keywords outside the subset, such as string lengths, patterns, formats, numeric bounds and array or object sizes, and annotations are left out of the request; the output and the tool arguments are validated against the full contract. The release pipeline loads every agent specification with the profiles of every environment of its zone, and a new model or endpoint passes the profile tests before the evaluation.
- A refusal by the model, an output cut off at its length limit and a request that the endpoint rejects end the step like an invalid output, with the outcome codes `model-refused`, `output-truncated` and `model-rejected`.
- Requests have timeouts, bounded by the remaining wall-clock budget of the run. A request is repeated only if it was certainly not sent (no connection, no token); automatic retries of client libraries are switched off. A throttled request waits once for the time the endpoint names. Timeouts after sending are not repeated, and their token use counts at the request's maximum, so that the budget stays predictable.
- Token usage of every call is recorded, and the cost per case is derived from configured list prices.
- A **model register** lists each model with source, licence, version and how it is pinned, serving profiles, deployments, evaluation results, retirement date and planned replacement ([governance](14-evaluation-and-governance.md#147-governance)).

## 4.11 Untrusted content

Partner messages, documents, free-text fields of systems of record and model output are untrusted. Controls apply in layers:

| Control | Where | Effect |
| --- | --- | --- |
| Screening | Cloud zone, before any model reads a partner message | Detected injection attempts and unexpected content are held for a person |
| Delimiting | Every prompt | Untrusted content is passed as an escaped data element, never as instructions |
| No tools for models in the cloud zone | Cloud zone | The extraction model has no tools and sees only the message ([intake in the cloud zone](#intake-in-the-cloud-zone)) |
| Schema validation of model output | Every step | Invalid output stops the step |
| Validation against a system of record | Local zone | A candidate becomes an event only after its references and its sender are checked against the authoritative source: the referenced objects exist, the sender may report on them, and the message is not older than what was already applied. The facts it reports, for example a new date, stay reports of the sender: they can open or update a case, rules use them only where the rule set accepts that source, and they never change a system of record |
| Numbers from tools | Every proposal | Model text is never the source of a value shown to a person |
| Display as text | Client applications | Model and partner text is rendered as text, never as markup |

Screening and delimiting reduce the risk; neither establishes trust or stops every injection. The architectural controls apply whatever the model does and whatever the screening reports.

## 4.12 Budgets and stop conditions

| Budget | Typical use |
| --- | --- |
| Tool calls per run | Limits exploration and cost |
| Rounds per run | Agent rounds of exploration and nomination: one by default, a second only on defined triggers. The explanation is not a round |
| Wall-clock time per run | Keeps the machine path within its response-time target; waiting for people or actions does not count |
| Tokens per run | Bounds model cost and latency |
| Cost per case (optional) | Derived from tokens and list prices |

A budget is exhausted when the run needs more of it than is left: a tool call when every tool call of the run is used, a model request when no tokens or no time are left, and a new round when every round is used. A model request without tools needs no tool call, and the exploration ends while the calls that the workflow still needs, such as the call of the candidate provider, are left. A model response whose tool calls only repeat calls of the same round with the same arguments ends the exploration of that round, because it adds no information; a repeated call next to new calls is answered without calling the tool again and uses no tool call. The first exhausted budget stops further model requests and tool calls. The run then presents the options already validated, marked as incomplete, or ends as "no supported option". If no model call is left for the explanation, the workflow uses the fixed text template of the rules-only flow.

## 4.13 Access scope

- The decision service sets the scope when it opens the run ([trust model of the run](#trust-model-of-the-run)); the workflow host cannot change it.
- A run started by a person uses that person's rights, as validated by the Decision API.
- A run started by an event has no requesting person. Its scope is the set of attributes that every eligible approver of the decision type holds for the case's organisational unit: the unit, and the clearance and access restrictions that the approver mapping of the decision type requires ([decision type configuration](05-decision-and-action-protocol.md#58-decision-type-configuration)), and never wider. Evidence that such a run can cite is therefore visible to every eligible approver.
- Retrieval applies the access filter before the search, not after it.
- Generated content carries a **label**: the highest data class and all access restrictions of every input of the run that produced it, that is the input that triggered its case, its input snapshot and every tool result, including retrieved segments, cited or not. When it registers the proposal version, the decision service computes the label from the input labels recorded for the run: the label of the input that triggered the case, which the receiving unit records with the inbox entry and which the decision service records when it opens a run, and the label of every tool result, which the tool gateway records; a run without any recorded label is refused at submission (`refused:unlabelled-run`). Only an inbox entry that the boundary gateway or the evaluation runner received can trigger a case: the database records the receiving unit of each entry from its login, so that the workflow host, which writes the entries of signal intake, cannot name an entry of its own as the trigger. The workflow host and the model cannot set or lower it. Values from tool results keep the class and restrictions of their own sources. Content that a later run reuses (a repair, a cached result, a summary) passes its label on as an input of that run.
- Labels are never lowered automatically. A recorded downgrade by an authorised person under the data owner's rules is an extension that an adopter may add; the reference architecture has none.
- When a person opens generated content, the Decision API checks that person's current rights against its label and against each cited source, and withholds what the person may not see. A decision whose label or evidence the approver may not see is routed to a cleared approver.

## 4.14 Structured output, citations and labels

- Every agent output follows its JSON schema and is validated against the full schema before any further step, also where the endpoint enforces only a subset of it ([model access](#410-model-access)).
- Every statement that relies on a source cites the source ID and version. A deterministic check confirms that each cited source was retrieved in the same run, in the version cited; the re-check before the hand-off confirms that it is still current ([decision lifecycle](05-decision-and-action-protocol.md#52-decision-lifecycle)). A proposal without valid citations is blocked.
- Client applications label each element of a proposal by its origin: **AI-generated** (model text), **calculated** (deterministic services) or **person** (approvals, reasons, commits).
- No hidden reasoning of the model is requested or stored.

## 4.15 Realisation with Microsoft Agent Framework

The reference implementation will use Microsoft Agent Framework (Python), self-hosted in the `workflow-host` container in both zones.

| Framework concern | Realisation |
| --- | --- |
| Workflow | An Agent Framework workflow: executors connected by edges, with typed messages between the steps |
| Checkpoints | Checkpoint storage in the operational store, so that a restarted replica resumes a run instead of repeating a step; a checkpoint is resumed only by the workflow version that wrote it |
| Agent step | An executor of the workflow; its model requests go through the OpenAI Python library against the OpenAI-compatible endpoint of the zone's model role, created by the client factory of the `models` package, so that retries, timeouts and throttling follow section 4.10 |
| Tools | Declared to the model from the manifest. Their implementations in the agent runtime are thin clients of the tool gateway that carry the run token and no other credentials. The workflow drives the tool loop, so that budgets, rounds and stop conditions are enforced in one place |
| Human decisions | Outside the workflow: the workflow ends with the proposal. The decision service performs the re-check, requests action cancellations and runs the read-back itself |
| Telemetry | Framework and service telemetry through OpenTelemetry, filtered by the content-free logging policy ([decision log and observability](06-decision-log-and-observability.md)) |

## 4.16 Hello-world agents

The reference implementation will contain no use-case logic. Two hello-world agents will demonstrate the framework end to end:

| Agent | Zone | Right | Purpose |
| --- | --- | --- | --- |
| `hello-intake` | Cloud | R0 | Extracts a candidate event from a sample partner message; has no tools |
| `hello-explorer` | Local | R1 | Reads a sample reference record, searches a sample guidance index, nominates every candidate option, including those it expects to fail (complete nomination), and explains the ranking |

They use a sample rule set (`hello-limits`), a sample connector backed by a table, and a sample message type. Their scope and tests are described in the [implementation plan](15-implementation-plan.md).

---

Reviewed and curated with the help of AI.
