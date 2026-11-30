# Framework packages

Shared Python packages that implement the mechanisms of the reference architecture. Planned for the implementation phase ([implementation plan](../../docs/15-implementation-plan.md#154-framework-packages)).

| Package | Responsibility |
| --- | --- |
| `core` | Identifiers, canonical JSON and hashing, clock abstraction, outcome codes, errors without content |
| `decision_log` | Audit records in the same transaction as state changes, hash chains, pseudonymous actor references, evidence store with salted hashes and retention, verification, export |
| `telemetry` | OpenTelemetry setup with an attribute allowlist |
| `exchange` | Envelope, outbox and inbox, Service Bus adapter, schema validation, release check |
| `rules` | Rule set interface, result model, generic building blocks, capability contracts, ranking |
| `agents` | Agent specifications, tool manifests, tool gateway client with run tokens, budgets, output validation, citation check, prompt assembly |
| `decisions` | Decision protocol, routing, version binding, supersession, expiry, re-check, hand-off, reconciliation |
| `actions` | Non-binding action protocol with idempotency keys and status queries |
| `connectors` | Read connector and action adapter interfaces; provenance types |
| `models` | Model roles and OpenAI-compatible client factory |
| `security` | Token validation, access scope, data class checks |

---

Reviewed and curated with the help of AI.
