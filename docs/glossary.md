# Glossary

| Term | Meaning |
| --- | --- |
| Access scope | The data a run may read: the rights of the requesting person, or, for an event-triggered run, the attributes of the eligible approvers of the decision it prepares |
| Action executor | The deployment unit that performs non-binding actions under the only identity that can call action interfaces |
| Actor reference | The pseudonymous identifier of a person in audit records; the mapping to the person is held outside the ledger and can be erased |
| Agent | A model-driven step inside a workflow that chooses tools and arguments within a manifest, nominates candidates and drafts explanations |
| Approval | The decision of an accountable person on one proposal version, bound to its version and content hash |
| Approver | The named person who decides on a proposal version; the approver role is set per decision type |
| Audit record | An append-only record of one transition, with identifiers, an actor reference, states, versions and evidence hashes |
| Binding change | An entry in a system of record that commits the organisation, for example a stock movement, an order, a plan change or a signed quality record |
| Boundary gateway | The only path between the zones in the local zone; it opens every connection and applies schema validation and the release check |
| Candidate event | An unvalidated interpretation of a signal, for example the facts extracted from a partner message |
| Capability contract | The inputs, method and owner, output, not-assessable behaviour and tests of a deterministic capability |
| Case | One issue that the solution works on; it can span several runs and decisions |
| Cloud zone | The hosting zone in an Azure region for the exchange with partners and for data classes released for the cloud |
| Commit | The entry of a binding change by a person in the system of record's own interface |
| Committer | The accountable person who commits an approved change in the system of record; the committer role is set per decision type and can be the approver role |
| Data class | A classification that determines where data may be processed (DC1 to DC4 in this guidance) |
| Decision log | Audit records and evidence content in the local zone |
| Decision right | The maximum that the solution may do for a decision type: R0 inform, R1 recommend, R2 draft for approval, R3 act within limits; R4 commit is not granted |
| Decision type | The configuration of a kind of decision: approvers, committers, validity, hand-off, read-back, limits and switches |
| Escalation owner | The role that receives cases without a supported option and items whose outcome stays unknown |
| Evidence content | The content a decision was based on, stored apart from the audit records and addressed by a salted hash |
| Hand-off | The transfer of an approved change to the committer, with the approved values and base versions |
| Idempotency key | An identifier assigned before the first request of an action or message, so that repeats have no additional effect |
| Local zone | The protected hosting zone on Azure Local in the operator's data centres; processes all data classes |
| Non-binding action | An action the solution may take within limits: cancellable at no cost, expires on its own, and supports status queries by key |
| Outbox and inbox | Tables that make sending and receiving messages part of the local transaction and discard duplicates |
| Proposal version | An immutable package of options, evidence, rule results, ranking and versions, with a content hash |
| Read-back | Reading a committed change from the system of record to reconcile it with the approval |
| Reconciliation outcome | Committed as approved, committed with deviation, conflict or outcome unknown |
| Release contract | The approved specification of what an outbound message type may carry out of the local zone |
| Rule set | A versioned, owned, tested set of deterministic checks with results pass, warning, fail or not assessed |
| Rules-only flow | The workflow with deterministic candidate generation instead of the agent step; comparator and fallback |
| Run | One execution of a workflow for a case, with its input snapshot |
| Run token | A signed, short-lived token that the decision service issues when it opens a run; it binds the run ID, the agent version and the access scope that the tool gateway enforces |
| Signal | An observed change: a change feed entry of a system of record or a partner message |
| Supersession | The replacement of the current proposal version by a new version when one of its inputs or sources changes; the decision continues with the new version |
| System of record | The authoritative business system for a kind of data, for example planning, asset management, supply chain or documents |
| Tool gateway | The policy enforcement point for agent tools: manifest, arguments, access scope, budgets, data class and logging |
| Tool manifest | The closed list of tools an agent may call, derived from its decision right |
| Validated event | A candidate event that matched the system of record; only a validated event starts or updates a case |

---

Reviewed and curated with the help of AI.
