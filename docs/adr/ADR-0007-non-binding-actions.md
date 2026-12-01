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
  - it expires on its own at an expiry time fixed when the key is assigned, unless a person converts it into a binding commitment; a repeated request cannot extend it;
  - the receiving system supports cancellation and a status query by an identifier that the solution assigns (idempotency key), and deduplicates requests by that key, also concurrent ones;
  - the use-case owner has set limits for number, quantity and duration, each for a scope, and a limits rule set that the workflow evaluates for the option before each request; the action executor enforces the limits at dispatch.
- The workflow requests the action after the rules check. A separate **action executor** with its own identity performs it, after checking the R3 switch, cancellations and the expiry time again and enforcing the limits at dispatch. No agent has an action tool.
- A request without a response has the state **outcome unknown**. The executor resolves it with a status query under the same key and never sends a request with a new key. A not-found answer is not proof that the request never arrived; a resend uses the same key.
- Cancellation is final: actions left behind by a decision that no longer needs them are cancelled, and no request for them is sent again.

## Consequences

- Bounded autonomy (decision right R3) without binding effect.
- The executor identity is the only identity that can call action interfaces, and only those interfaces.
- Each action adapter must implement request, cancel and status by key, and the counterparty must deduplicate requests by key.

## Alternatives considered

| Alternative | Reason not selected |
| --- | --- |
| Action tools for agents | The model would decide whether to act; the manifest would contain a write tool |
| Retries with a new request | Can create duplicate actions after a lost response |
| No autonomous actions | Valid choice; the protocol supports it by leaving R3 switched off per decision type |

---

Reviewed and curated with the help of AI.
