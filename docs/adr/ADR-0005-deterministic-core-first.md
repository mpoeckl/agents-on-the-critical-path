# ADR-0005: Deterministic core and rules-only flow first

| Item | Value |
| --- | --- |
| Status | Proposed |
| Date | 30 November 2026 |
| Principles | P04, P08, P09 |

## Context

Numbers shown to an accountable person (dates, quantities, limits, costs) and feasibility results must be reproducible and owned by a business function. Language models can produce plausible but wrong numbers. Much of the logic of a coordination task fits into rules that a spreadsheet could hold.

## Decision

- Deterministic services compute every number, every rule result and every ranking. Values shown to people come from tool results and are labelled as calculated; model text is never the source of a number.
- Rule sets are versioned, owned by a named business function, tested with golden cases and released through the configuration pipeline.
- Each deterministic capability has a contract: inputs with their accepted sources, method and owner, output, the behaviour when a result cannot be assessed, and golden tests. A result that cannot be assessed is shown as **not assessed**, never as passed.
- The ranking of feasible options follows an objective that the use-case owner defines, ending with a stable tie-breaker. Agents explain the ranking but cannot change it.
- For every workflow, the **rules-only flow** is built first: the same workflow with the candidates of a deterministic candidate provider instead of the agent step. It is the comparator in evaluations, the fallback when a model fails and the core that agents use.

## Consequences

- The value of an agent is measured against a real baseline, not against manual work alone.
- Losing the model does not stop the solution: the rules-only flow takes over where the decision type enables the fallback; otherwise new cases are escalated.
- Use-case owners must state their rules and ranking objective explicitly, which takes effort but makes decisions explainable.

## Alternatives considered

| Alternative | Reason not selected |
| --- | --- |
| Let the model calculate and rank | Not reproducible; no owner of the method; numbers could not be verified |
| Build the agent first, add rules later | No baseline to evaluate against; no fallback during model outages |

---

Reviewed and curated with the help of AI.
