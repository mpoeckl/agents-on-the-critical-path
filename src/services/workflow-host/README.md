# workflow-host

Runs deterministic workflows with checkpoints and hosts the bounded agents.

| Item | Value |
| --- | --- |
| Zone | Local and cloud |
| May call | Local: tool gateway with a run token for rules and tools, or under its own identity for candidate validation; local model endpoints; its own workflow-case, checkpoint, inbox, outbox and action-request tables; opening and updating cases with their triggers; run registration of `decision-service`; `connector-host` change feeds; released references. Cloud: Prompt Shields; its cloud model deployment; cloud `tool-gateway` for rule checks; exchange store. It appends only its assigned decision-log or cloud-ledger event types. |
| Must not call | Systems of record; action interfaces; exchange queues |
| Guidance | [Agent and rules framework](../../../docs/04-agent-and-rules-framework.md) |

## Responsibilities

- Registers each supported case in `ops.workflow_case` and runs the active, released standard workflow for that case; holds no use-case code ([workflow definition](../../../docs/11-extending-the-framework.md#workflow-definition)).
- Loads released agent specifications, tool manifests and declarations, and model roles and profiles. Creates one chat client per role used by agents in active workflow definitions, and supplies these to new runs and resumed runs. Rules-only definitions do not create a chat client.
- Opens each run through `decision-service`, binds tool and rule calls to its run token, stores the labelled input snapshot as evidence, submits the proposal and records the outcome and trace.
- For an agent-enabled workflow, gathers context, runs bounded tool exploration and nomination, evaluates candidates with rules, optionally runs a second round on a configured trigger, ranks options and validates the agent's explanation and citations. Candidate values come from the provider, not the model.
- Checks the agent-step switch before each model call. Budget exhaustion ends the search: validated feasible options are presented as incomplete, or the run has no supported option. An agent failure or disabled step uses the rules-only fallback when enabled for the decision type; otherwise the proposal has no options and is escalated. A fallback after an explanation failure uses the fixed template for the ranked options.
- At the end of each agent run, records token use and estimated cost by model role and decision type, without a case identifier.
- Stores model requests and responses as labelled evidence and records content-free `model.called` events referencing that evidence; records `model.changed` when the endpoint returns a different model. Agent outcomes and budget stops are recorded in the run trace and decision log.
- For a configured non-binding action, requests it for the first-ranked option only when the limits rules pass and R3 is allowed and switched on. The workflow definition specifies the action type, its parameters mapped from option values, and its validity in seconds. The act trace records `requested`, `r3-off`, `actions-disabled`, `no-ranked-option` or `limits-not-passed` without the action identifier. The action executor performs the request; stopped runs cancel their actions in the outcome transaction.
- Polls open run requests for registered, non-closed cases so supersession, correction and person-request runs use current configuration releases.
- Uses SQL checkpoints for workflow-host runs and holds a run-scoped application lock while a run executes. Independently resumes abandoned checkpointed runs under the active workflow version, or stops them with `workflow-version-changed`.
- Takes candidate events from the inbox as untrusted input and validates their references and sender through the tool gateway before opening a run.
- Records stale reports without applying them. A newer validated report opens a case with its labelled inbox trigger or updates the existing case for the same workflow and subjects, without starting another run.
- Commits the case effect, watermark, audit records and inbox status together; retries failed validation and dead-letters after five attempts. The `intake` switch pauses candidate processing for its decision type.
- Receives each labelled connector change in the inbox and stores the feed position in the same transaction. Reports changes without a hand-off reference to `decision-service` for supersession; leaves hand-off commits to read-back. Signal intake is independent of the candidate intake switch.
- Screens and extracts partner messages in the cloud zone.

The token budget is checked before each model call and bounds its output, but a call can exceed the remaining budget by its input tokens. After a restart, a resumed run repeats the step in progress without the tokens used in that step before the restart; durable token reservations are out of scope.

## Settings and run command

`DATABASE_CONNECTION_STRING` configures the operational store. `CONFIG_DIRECTORY` selects the configuration root and defaults to `config`; `CONTRACTS_DIRECTORY` selects the contracts and defaults to `contracts`. Readiness requires valid decision types, rule sets, workflow definitions, agent specifications, tool manifests and declarations, and local model roles and profiles. Workflow and agent references and active agents' tool schemas must resolve against this configuration.

`MODEL_ENVIRONMENT` selects the local model role configuration and defaults to `inner-loop`, loading `models/local-<environment>.yaml` from the configuration root. `MODEL_TOKEN_FILE` supplies the audience-bound projected service account token path for active roles using `service-account-token` authentication. A missing token path for such a role makes configuration invalid. Model clients are closed on shutdown.

`DECISION_SERVICE_URL` and `DECISION_SERVICE_TOKEN_FILE` configure run registration. `TOOL_GATEWAY_URL` and `TOOL_GATEWAY_TOKEN_FILE` configure validation, run-bound tools and rules. Each client also accepts an optional `DECISION_SERVICE_CA_FILE` or `TOOL_GATEWAY_CA_FILE`. The workers start only when the database and both clients are configured. `RUN_REQUESTS_INTERVAL_SECONDS` sets the run-request polling interval and defaults to `10`. `INTAKE_INTERVAL_SECONDS` sets the candidate intake interval and defaults to `2`; each pass processes at most 20 entries.

`RESUME_INTERVAL_SECONDS` sets the independent recovery polling interval and defaults to `30`. `RESUME_AFTER_SECONDS` sets the minimum checkpoint age in seconds and defaults to `60`. Intervals must be positive and finite; the minimum checkpoint age must be non-negative and finite.

`CONNECTOR_HOST_URL` and `CONNECTOR_HOST_TOKEN_FILE` configure signal intake, with optional `CONNECTOR_HOST_CA_FILE`. `CHANGE_FEED` selects the feed and defaults to `sample-record`; `CHANGE_FEED_INTERVAL_SECONDS` sets its polling interval and defaults to `5`. A whole connector batch is received before its position is advanced.

The database, both clients and configuration may be omitted for local health checks. `PORT` selects the HTTP port and defaults to `8000`.

Run the service from the repository root with `uv run --package workflow-host python -m workflow_host`.

The hello-world behaviour is described in the [implementation plan](../../../docs/15-implementation-plan.md#155-services-and-their-hello-world-behaviour).

## Cloud instance

Set `ZONE=cloud` to run the cloud instance. It screens each stored partner message
before calling `hello-intake@1`, then writes an extracted candidate event to the
cloud outbox. The cloud instance uses only the cloud exchange store, cloud
configuration and cloud model role. It does not connect to local decision,
gateway or connector services.

The cloud instance requires `DATABASE_CONNECTION_STRING` for the cloud exchange
store. `CONFIG_DIRECTORY` and `CONTRACTS_DIRECTORY` select the configuration and
contracts and default to `config` and `contracts`. `MODEL_ENVIRONMENT` selects
`models/cloud-<environment>.yaml` and defaults to `inner-loop`.
`MODEL_TOKEN_FILE` supplies the projected model token when the selected role
requires it. `EXCHANGE_SOURCE` identifies the outbox source and defaults to
`urn:zone:cloud:exchange-relay`. `INTAKE_INTERVAL_SECONDS` sets the polling
interval and defaults to `2`. `DATABASE_LOGIN_TIMEOUT_SECONDS` is an optional
positive integer and defaults to `5`.

Screening uses `SCREENING=stub` by default in Tier 0. Azure Prompt Shields is
selected with `SCREENING=prompt-shields`, `CONTENT_SAFETY_ENDPOINT` and
`SCREENING_CLIENT_ID`. A partner message is third-party content, so it is sent
as a document with an empty user prompt. The document analysis decides; the
service may omit the user prompt analysis for an empty prompt, and an analysis
that it returns must be valid. A failed call or an invalid response leaves the
message `received`, and intake retries it with back-off. Readiness checks the
configured database and cloud configuration. No worker starts when either is
invalid.

When readiness fails, and again when the set of failing checks changes, the service
logs a `Readiness failed:` line with the names of the failing checks and the error
class of a check that raised. When its configuration does not load, it logs a
`Configuration load failed:` line with the loading step and the error class. Neither
line carries configuration values, exception messages or other content.

---

Reviewed and curated with the help of AI.
