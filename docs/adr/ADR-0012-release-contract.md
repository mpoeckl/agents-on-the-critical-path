# ADR-0012: Schema validation and release check at the zone boundary

| Item | Value |
| --- | --- |
| Status | Proposed |
| Date | 30 November 2026 |
| Principles | P02, P03, P13 |

## Context

Data leaving the local zone must be limited to values released for the cloud zone. A message can be structurally valid and still carry content that must not leave, for example an internal identifier, free text or a combination of fields that reveals more than each field alone. Messages arriving from the cloud zone carry partner content and are untrusted.

## Decision

- Only allow-listed message types cross the boundary, each with a JSON schema and, for outbound types, a **release contract**.
- Two separate controls apply to every message:
  - **Schema validation** checks the message type, structure, data types and size.
  - The **release check** applies the release contract: which fields may cross, with which values (released code lists and opaque references instead of internal identifiers) and combinations, to which recipients, and with which resulting data class.
- Outbound messages carry no free text. A documented exception (for example a short reason field) is limited in length and screened.
- Inbound messages are untrusted input. They become events only after validation against a system of record in the local zone.
- Every transfer and every refusal is recorded in the decision log; a refusal raises a security event.
- The data owner approves each release contract; the configuration pipeline releases it.

## Consequences

- Leakage requires a defect in two independent controls and in the contract review.
- Every new outbound message type needs a release contract and its approval.
- Refusals are visible to security operations.

## Alternatives considered

| Alternative | Reason not selected |
| --- | --- |
| Schema validation only | A valid message can still carry content that must not leave |
| Data loss prevention scanning only | Pattern-based detection is useful as an additional control but cannot express what is released |

---

Reviewed and curated with the help of AI.
