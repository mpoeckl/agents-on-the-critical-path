# ADR-0012: Schema validation and release check at the zone boundary

| Item | Value |
| --- | --- |
| Status | Proposed |
| Date | 30 November 2026 |
| Principles | P02, P03, P13 |

## Context

Data leaving the local zone must be limited to values released for the cloud zone. A message can be structurally valid and still carry content that must not leave, for example an internal identifier, free text or a combination of fields that reveals more than each field alone. Messages arriving from the cloud zone carry partner content and are untrusted.

## Decision

- Only allowlisted message types cross the boundary, each with a JSON schema and, for outbound types, a **release contract**.
- Two separately coded and tested controls apply to every outbound message, first in the producing service before it commits and again in the boundary gateway before it sends:
  - **Schema validation** checks the message type, structure, data types and size.
  - The **release check** applies the release contract: which fields may cross, with which values (released code lists and opaque references instead of internal identifiers) and combinations, to which recipients, and with which resulting data class. Recipients and released references are checked against local records, never taken from the message, and, by default, the producing service takes each field only from the source that the contract names.
- Outbound messages carry no free text. Released references are random, and volume limits per message type and recipient restrict what a recipient can infer from many messages together.
- Inbound messages are untrusted input. They become events only after their references and sender are checked against a system of record in the local zone. Each queue accepts only its message type, and released references in inbound messages resolve only to what was released to the reporting partner.
- Every transfer and every refusal is recorded in the decision log; a refusal raises a security event ([zone exchange](../07-zone-exchange.md#71-rules)).
- The data owner approves each release contract; the configuration pipeline releases it.

## Consequences

- The two controls guard against a defect in either implementation. They share the contract, so a contract that releases too much passes both; the data owner's review of fields, sources, combinations and volume limits addresses that risk.
- Every new outbound message type needs a release contract and its approval.
- Refusals are visible to security operations.

## Alternatives considered

| Alternative | Reason not selected |
| --- | --- |
| Schema validation only | A valid message can still carry content that must not leave |
| Data loss prevention scanning only | Pattern-based detection is useful as an additional control but cannot express what is released |

---

Reviewed and curated with the help of AI.
