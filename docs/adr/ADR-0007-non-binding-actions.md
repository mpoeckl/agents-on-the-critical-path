# ADR-0007: Non-binding actions through a separate executor

| Item | Value |
| --- | --- |
| Status | Proposed |
| Date | 30 November 2026 |
| Principles | P01, P05, P06 |

## Context

Some actions save time without committing the organisation, for example a hold on a resource, a provisional booking or a reservation that expires on its own. Allowing the solution to perform them can protect an option while a person decides. Retries after timeouts are a common source of duplicate actions.

## Decision

- The solution may perform an action on its own only if all of the following apply; a low value alone is not sufficient:
  - the terms with the counterparty, or the operator's own rules for internal resources, define it as non-binding and cancellable at no cost before it expires;
  - it expires on its own after a set time unless a person converts it into a binding commitment;
  - the receiving system supports cancellation and a status query by an identifier that the solution assigns (idempotency key);
  - the use-case owner has set limits for number, quantity and duration, and the rules service checks them before each request.
- The workflow requests the action after the rules check. A separate **action executor** with its own identity performs it. No agent has an action tool.
- A request without a response has the state **outcome unknown**. The executor resolves it with a status query under the same key and never sends a second request with a new key.
- Actions left behind by a rejected, expired or superseded decision are cancelled.

## Consequences

- Bounded autonomy (decision right R3) without binding effect.
- The executor identity is the only identity that can call action interfaces, and only those interfaces.
- Each action adapter must implement request, cancel and status by key.

## Alternatives considered

| Alternative | Reason not selected |
| --- | --- |
| Action tools for agents | The model would decide whether to act; the manifest would contain a write tool |
| Retries with a new request | Can create duplicate actions after a lost response |
| No autonomous actions | Valid choice; the protocol supports it by leaving R3 switched off per decision type |

---

Reviewed and curated with the help of AI.
