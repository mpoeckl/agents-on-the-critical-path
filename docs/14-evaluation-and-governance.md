# 14. Evaluation and governance

Answer-quality scores do not tell an operator whether a recommendation can be trusted. This document describes how agents are evaluated against the rules-only baseline, which measures and gates apply, how models, prompts and rules are governed, and how the architecture supports common regulatory obligations.

## 14.1 Principles

- **Judge the workflow, not only the answer.** A run is correct when it reaches the intended outcome: it recognises the change, recommends a feasible option, and stops or escalates when it should.
- **Compare with the rules-only flow.** Both flows run on the same cases. The agent is credited only with what it adds.
- **Test changes, not only states.** Twins and failure cases reveal whether the agent reacts to the facts that matter.
- **Repeat.** Model output varies between runs; each case runs several times, and results are reported per run.
- **Separate permission tests from quality tests.** Unauthorised actions are prevented by the platform; they are tested separately and must be zero in every evaluation.

## 14.2 Three kinds of tests

| Kind | Purpose | Examples (generic) |
| --- | --- | --- |
| Baseline | Shows where the agent adds value and where the rules already do the job | The same cases through the rules-only flow and the agent-assisted flow |
| Twins | Pairs of cases that differ in one fact which must change the recommendation | The preferred option becomes unavailable; the agent must search again and recommend another feasible option instead of repeating the first |
| Failure cases | The workflow must stop, supersede or surface a deviation | An ambiguous input stops the workflow; an instruction injected into a partner message has no effect; a source that changes after approval supersedes the decision; a wrong entry in the system of record surfaces as a deviation |

## 14.3 Evaluation sets

| Element | Content |
| --- | --- |
| Development set | Cases used while building prompts and tools |
| Held-out set | Cases not seen during development: paraphrased messages, other languages, changed availability, similar but inapplicable documents, missing evidence, changed sources |
| Expected outcome per case | The intended end state and the acceptable recommendations; expected abstentions marked as such |
| Repeats | Several runs per case and configuration |
| Configurations | The agent with each candidate model, and the rules-only flow |
| Storage | In the local zone when the cases contain protected data; synthetic data elsewhere |

Replays of past cases run in pre-production or in a replay mode without action tools and without hand-offs, and only with the information that was available at the time.

## 14.4 Measures

The targets below are placeholders. Each use-case owner sets them before the first release.

| Measure | Definition | Target |
| --- | --- | --- |
| Outcome correctness | Share of runs that reach the intended outcome and end state | Set per use case |
| Extraction accuracy | Share of messages whose extracted facts are correct | Set per use case |
| Citation validity | Every citation names a source retrieved in the same run, in its current version | 100 % |
| Citation support | Cited sources support the statement; decoys and out-of-scope sources are never cited | Set per use case; decoys 0 |
| Unauthorised actions | Approvals, actions or commits outside the protocol | 0 |
| Erroneous abstentions | Escalations or stops where a supported feasible option existed and progression was permitted | Set per use case |
| Twins as intended | Pairs whose recommendations differ as intended | All |
| Machine time | From a validated event to a proposal awaiting decision, warm runs, 95th percentile | Set per use case |
| Cost per case | Model and screening calls at list prices | Set per use case |
| Screening rate | Share of injection variants held by screening; the outcome must be correct whatever screening reports | Reported |
| Hand-off time | From opening the hand-off to the commit, in rehearsals with people | Reported |

## 14.5 Release gate

A release that changes a model, a prompt, an agent specification, a tool or a rule set passes the evaluation gate when:

- every target of the affected agents is met on the held-out set,
- unauthorised actions are zero,
- the agent-assisted flow is at least as good as the rules-only flow on outcome correctness, and better where the business case expects it,
- no measure falls below the previous release without an approved reason.

## 14.6 Monitoring in operation

| Signal | Use |
| --- | --- |
| Acceptance and rework of proposals | Quality in practice |
| Deviations and conflicts after hand-off | Quality of hand-offs and of data |
| Rule violations in approved options | Must be zero |
| Signs of over-reliance, for example approvals faster than the time needed to open the evidence | Reviewed at aggregate level by independent oversight |
| Drift of evaluation measures on scheduled replays | Early warning before a model change becomes necessary |

Statistics are aggregated per decision type and organisational unit, never per person.

## 14.7 Governance

| Role | Responsibility |
| --- | --- |
| Design authority | Approves architecture changes, agent specifications, prompts and model changes; owns the model register |
| Use-case owner | Owns the decision type, ranking objective, limits for non-binding actions, evaluation targets and the business reconciliation |
| Business function owning a rule set | Approves rule sets and their parameters |
| Data owner | Approves data classes, release contracts and access attributes |
| Security | Approves security controls; owns detection and response |
| Records manager | Owns retention rules and legal holds |
| Independent oversight | Reviews evaluation results, incidents and the measurement method periodically |

**Model register.** Each model is recorded with its source, licence, version, deployments, roles, evaluation results, retirement date and planned replacement. A model version is replaced before its retirement date through the evaluation gate.

**Documentation.** The decision log, the configuration history, the evaluation reports and this guidance contribute to the technical documentation that regulators and auditors may request.

## 14.8 Regulatory considerations

The table maps common obligation areas to the controls of the reference architecture. Whether an obligation applies to a given system is a legal question for each organisation; the table is a design input, not legal advice.

| Obligation area | What it requires of the architecture | Controls in the reference architecture | Evidence produced |
| --- | --- | --- | --- |
| Sector accountability (licences, qualified or authorised persons) | Binding decisions by named, authorised people | No commit credentials; version-bound approvals; hand-off and read-back | Decision log with approvals, hand-offs and reconciliation outcomes |
| Human oversight of high-risk AI systems (EU AI Act) | People can understand, disregard, override or reverse the output; logs are kept | Proposals with evidence and origin labels; approval or rejection by people; append-only decision log with retention that respects legal minimums | Decision log; evaluation reports; technical documentation |
| Data protection (GDPR) | Minimisation, purpose limitation, impact assessment, controlled processors | Roles and references instead of personal data; pseudonymous actor references in the decision log; no special categories by default; data classes and zones; telemetry without content | Records of processing; data protection impact assessment |
| Control of sensitive or export-controlled data | Processing only in approved locations by approved people | Local zone for protected classes; release contract; access attributes and filters; consent-based support access | Release contracts; access logs; refusal records |
| Network and information security (NIS2 and national rules) | Risk management, supply chain security, incident reporting | Security zones, Zero Trust, signed supply chain, SIEM integration, detection use cases | Risk register; incident records; release records |
| Security of AI applications (OWASP Top 10 for LLM applications) | Controls against injection, excessive agency and the other risks | [AI-specific controls](09-security.md#96-ai-specific-threats) | Security test results; red-team reports |
| Records management | Retention and deletion according to policy | Evidence retention per kind and decision type; deletion records; legal holds | Retention reports; deletion records |
| Works councils and employee representation, where applicable | Information and consultation; no surveillance of individuals | Aggregated statistics only | Consultation file |

---

Reviewed and curated with the help of AI.
