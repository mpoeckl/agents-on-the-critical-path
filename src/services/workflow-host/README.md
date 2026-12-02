# workflow-host

Runs deterministic workflows with checkpoints and hosts the bounded agents.

| Item | Value |
| --- | --- |
| Zone | Local and cloud |
| May call | Tool gateway; model endpoints of its zone; its own tables, the inbox, the outbox and the action request table; opening and updating cases with their triggers; run registration of `decision-service`; the change feeds of `connector-host` for signal intake; released references |
| Must not call | Systems of record; action interfaces; exchange queues |
| Guidance | [Agent and rules framework](../../../docs/04-agent-and-rules-framework.md) |

## Responsibilities

- Registers each supported case in `ops.workflow_case` and runs the active, released standard workflow for that case; holds no use-case code ([workflow definition](../../../docs/11-extending-the-framework.md#workflow-definition)).
- Opens each run through `decision-service`, binds tool and rule calls to its run token, stores the labelled input snapshot as evidence, submits the proposal and records the outcome and trace.
- For a configured non-binding action, requests it for the first-ranked option only when the limits rules pass and R3 is allowed and switched on. The workflow definition specifies the action type, its parameters mapped from option values, and its validity in seconds. The act trace records `requested`, `r3-off`, `actions-disabled`, `no-ranked-option` or `limits-not-passed` without the action identifier. The action executor performs the request; stopped runs cancel their actions in the outcome transaction.
- Polls open run requests for registered, non-closed cases so supersession, correction and person-request runs use current configuration releases.
- Uses SQL checkpoints for workflow-host runs and holds a run-scoped application lock while a run executes. Independently resumes abandoned checkpointed runs under the active workflow version, or stops them with `workflow-version-changed`.
- Takes candidate events from the inbox as untrusted input and validates their references and sender through the tool gateway before opening a run.
- Records stale reports without applying them. A newer validated report opens a case with its labelled inbox trigger or updates the existing case for the same workflow and subjects, without starting another run.
- Commits the case effect, watermark, audit records and inbox status together; retries failed validation and dead-letters after five attempts. The `intake` switch pauses candidate processing for its decision type.
- Receives each labelled connector change in the inbox and stores the feed position in the same transaction. Reports changes without a hand-off reference to `decision-service` for supersession; leaves hand-off commits to read-back. Signal intake is independent of the candidate intake switch.
- Screens and extracts partner messages in the cloud zone.

As a temporary fail-closed restriction, a person-requested or other noninitial run, or a resumed run, can replay an existing action request for the same run, option and action type but cannot create a new one. An attempt to create one stops with `state-conflict`. This also prevents legitimate noninitial and pre-action resumed runs from requesting actions until an authorised transactional decision-state check is available. The case-state check serialises action requests with handled-outside case closure, but it does not establish whether an individual decision has ended while the case remains open. Initial-run retries without a request or resume identifier are not covered by the temporary restriction.

## Settings and run command

`DATABASE_CONNECTION_STRING` configures the operational store. `CONFIG_DIRECTORY` selects the configuration root and defaults to `config`; `CONTRACTS_DIRECTORY` selects the contracts and defaults to `contracts`. Readiness requires the decision types, rule sets and workflow definitions to load.

`DECISION_SERVICE_URL` and `DECISION_SERVICE_TOKEN_FILE` configure run registration. `TOOL_GATEWAY_URL` and `TOOL_GATEWAY_TOKEN_FILE` configure validation, run-bound tools and rules. Each client also accepts an optional `DECISION_SERVICE_CA_FILE` or `TOOL_GATEWAY_CA_FILE`. The workers start only when the database and both clients are configured. `RUN_REQUESTS_INTERVAL_SECONDS` sets the run-request polling interval and defaults to `10`. `INTAKE_INTERVAL_SECONDS` sets the candidate intake interval and defaults to `2`; each pass processes at most 20 entries.

`RESUME_INTERVAL_SECONDS` sets the independent recovery polling interval and defaults to `30`. `RESUME_AFTER_SECONDS` sets the minimum checkpoint age in seconds and defaults to `60`. Intervals must be positive and finite; the minimum checkpoint age must be non-negative and finite.

`CONNECTOR_HOST_URL` and `CONNECTOR_HOST_TOKEN_FILE` configure signal intake, with optional `CONNECTOR_HOST_CA_FILE`. `CHANGE_FEED` selects the feed and defaults to `sample-record`; `CHANGE_FEED_INTERVAL_SECONDS` sets its polling interval and defaults to `5`. A whole connector batch is received before its position is advanced.

The database, both clients and configuration may be omitted for local health checks. `PORT` selects the HTTP port and defaults to `8000`.

Run the service from the repository root with `uv run --package workflow-host python -m workflow_host`.

The hello-world behaviour is described in the [implementation plan](../../../docs/15-implementation-plan.md#155-services-and-their-hello-world-behaviour).

---

Reviewed and curated with the help of AI.
