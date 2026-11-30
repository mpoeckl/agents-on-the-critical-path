# ADR-0004: Bounded agents inside deterministic workflows

| Item | Value |
| --- | --- |
| Status | Proposed |
| Date | 30 November 2026 |
| Principles | P04, P05, P06, P07 |

## Context

Agents are valuable where inputs vary and the next step depends on what was found: interpreting free-text messages, searching across sources, choosing which candidates to examine, explaining trade-offs. Elsewhere, predictability matters more: the order of steps, the checks that must run, the people who must decide. Agents that converse with each other, or that call tools without central control, make the behaviour hard to bound and to audit.

## Decision

- Every agent runs as a step inside a deterministic workflow. The workflow fixes the sequence: intake, validation, context, agent step, rules evaluation, ranking, output validation, proposal. A use case binds this standard workflow through a released workflow definition and adds no workflow code.
- The agent runtime is **Microsoft Agent Framework**, self-hosted in the workflow host container in both zones.
- The model proposes tool calls; the **workflow executes them** through the tool gateway, which enforces the tool manifest of the agent's decision right, the access scope of the run and the budgets, and logs every call. Tool implementations in the agent runtime are thin clients of the gateway without credentials of their own, and the workflow drives the tool loop, so that budgets, rounds and stop conditions are enforced in one place.
- Agents return structured output that is validated against a JSON schema before any further step.
- Agents do not converse with each other. Composition happens in the workflow.
- Each workflow checkpoints its state in the operational store, so that a restart resumes a step instead of repeating it, and only with the workflow version that wrote the checkpoint.

## Consequences

- Every tool call passes one enforcement point and appears in the run trace and the decision log.
- An agent cannot change its tool set, call a write interface or skip a check.
- Workflow code is ordinary, testable code; only the agent step is non-deterministic, and its effect is bounded by the rules evaluation that follows.
- Multi-agent patterns such as group chat or open hand-offs between agents are not available by design.

## Alternatives considered

| Alternative | Reason not selected |
| --- | --- |
| Managed agent service in the cloud (Foundry Agent Service) | Cloud-only; would split the agent runtime between the zones and move agent state out of the local zone |
| Tools implemented inside the agent runtime with their own credentials | Enforcement and logging would depend on every tool implementation; a gateway outside the runtime makes the control explicit and testable |
| Autonomous multi-agent orchestration | Harder to bound, test and audit; no requirement that sequential orchestration with human approval cannot meet |

---

Reviewed and curated with the help of AI.
