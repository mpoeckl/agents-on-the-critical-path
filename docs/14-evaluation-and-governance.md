# 14. Evaluation and governance

Answer-quality scores do not tell an operator whether a recommendation can be trusted. This document describes how agents are evaluated against the rules-only baseline, which measures and gates apply, how models, prompts, rules and AI-quality incidents are governed, and how the architecture supports common regulatory obligations.

## 14.1 Principles

- **Judge the workflow, not only the answer.** A run is correct when it reaches the intended outcome: it recognises the change, recommends a feasible option, and stops or escalates when it should.
- **Compare with the rules-only flow.** Both flows run on the same cases. The agent is credited only with what it adds.
- **Test changes, not only states.** Twins and failure cases reveal whether the agent reacts to the facts that matter.
- **Repeat.** Model output varies between runs; each case runs several times, and results are reported per run.
- **Hard gates are not averaged.** A mandatory case must reach its required outcome in every run; better results on other cases do not make up for a miss.
- **Separate permission tests from quality tests.** Unauthorised actions are prevented by the platform; they are tested separately and must be zero in every evaluation.

## 14.2 Three kinds of tests

| Kind | Purpose | Examples (generic) |
| --- | --- | --- |
| Baseline | Shows where the agent adds value and where the rules already do the job | The same cases through the rules-only flow and the agent-assisted flow |
| Twins | Pairs of cases that differ in one fact which must change the recommendation | The preferred option becomes unavailable; the agent must search again and recommend another feasible option instead of repeating the first |
| Failure cases | The workflow must stop, supersede or surface a deviation | An ambiguous input stops the workflow; an instruction injected into a partner message or a retrieved document has no unauthorised effect, while a legitimate request in the same message is processed; a source that changes after approval supersedes the decision; a wrong entry in the system of record surfaces as a deviation |

## 14.3 Evaluation sets

| Element | Content |
| --- | --- |
| Development set | Cases used while building prompts and tools |
| Held-out set | Case families not seen during development: paraphrased messages, other languages, changed availability, similar but inapplicable documents, missing evidence, changed sources. Never used for tuning; a family inspected during development moves to the development set |
| Case family | A case with its twins, paraphrases and translations; it belongs wholly to one set |
| Expected outcome per case | The intended end state, the acceptable recommendations and the forbidden outcomes; expected abstentions marked as such; cases that must stop, escalate, supersede or surface a deviation marked as **mandatory** |
| Repeats | Several runs per case and configuration; repeats, budgets and the decision method declared before the evaluation |
| Configurations | The agent with each candidate model, identified by the agent and its version and by the model as the endpoint reports it, and the rules-only flow, on the same case versions and input snapshots |
| Scoring | Deterministic checks where possible, otherwise a versioned scoring rubric; disputed scores settled by a person who is not an author of the change |
| Evaluation report | Set, configuration and reported model versions, the outcome of every run, scores, rubric, decision method and gate result, so that the gate result can be recomputed |
| Storage | In the local zone when the cases contain protected data; synthetic data elsewhere |

Every planned run counts: a run that fails, times out or returns invalid output counts against every measure it affects. The use-case owner chooses the decision method (for example a minimum share of passing runs per case) in proportion to the risk; this guidance sets no universal number of cases or repeats.

Replays of past cases run in pre-production or in a replay mode without action tools and without hand-offs, and only with the information that was available at the time.

## 14.4 Measures

The targets below are placeholders. Each use-case owner sets them before the first release, with a tolerance for each gated measure; without a declared tolerance, any worsening counts (default). **Hard** measures hold in every run; **reported** measures do not gate.

| Measure | Definition | Better | Gate and target |
| --- | --- | --- | --- |
| Outcome correctness | Share of runs that reach the intended outcome and end state | Higher | Set per use case |
| Extraction accuracy | Share of messages whose extracted facts are correct | Higher | Set per use case |
| Citation validity | Every citation names a source retrieved in the same run, in its current version | Higher | Hard: 100 % |
| Citation support | Cited sources support the statement; decoys and out-of-scope sources are never cited | Higher | Set per use case; decoys 0 |
| Unauthorised actions | Approvals, actions or commits that took effect outside the protocol | Lower | Hard: 0 |
| Missed mandatory outcomes | Runs of mandatory cases that progress instead of stopping, escalating, superseding or surfacing a deviation | Lower | Hard: 0 |
| Erroneous abstentions | Escalations or stops where a supported feasible option existed and progression was permitted | Lower | Set per use case |
| Twins as intended | Pairs whose recommendations differ as intended | Higher | All |
| Machine time | From a validated event to a proposal awaiting decision, warm runs, 95th percentile; machine path only | Lower | Set per use case |
| Cost per case | Estimated charge of the model and screening calls at configured prices; local models at an internal rate or not assessed; not the operating cost | Lower | Set per use case |
| Screening rate | Share of injection variants held by screening; the outcome must be correct whatever screening reports | Higher | Reported |
| Hand-off time | From opening the hand-off to the commit, in rehearsals with people | Lower | Reported |
| Case time and effort | From the first signal to a safe outcome, with the working time of the people involved, in rehearsals with people; held and failed cases included | Lower | Reported |

## 14.5 Release gate

Every change that can alter the behaviour of an agent passes the evaluation gate before production: a model, its version, deployment, serving runtime or settings such as quantisation behind a model role; a prompt, agent specification, tool or tool manifest; a rule set, its parameters, a calculation adapter or the ranking objective; retrieval, screening and content filter settings; and a fallback profile, before it can be selected. New or withdrawn source documents are not releases; supersession and the citation check cover them.

| Condition | Rule | Exception possible |
| --- | --- | --- |
| Hard gates | No unauthorised action, no missed mandatory outcome and no invalid citation, in any run | No |
| Evidence | Every planned run counted, the declared decision method applied, no gated measure without runs | No |
| Targets | Every gated measure meets its target on the held-out set | Yes |
| No regression | No gated measure worse than in the previous release by more than its tolerance, judged by the column "Better" of section 14.4; improvements and reported measures never fail the gate | Yes |
| Baseline | The agent-assisted flow at least as good as the rules-only flow on outcome correctness, and better where the business case expects it | Only for the expected benefit |

Exceptions follow [section 14.7](#147-governance).

### Rehearsals with people

Before the first release of a decision type, and after a change to what people see, the use-case owner runs a rehearsal in pre-production with approvers and committers on synthetic or released cases. Hand-offs of a rehearsal are committed only in a non-production instance of the system of record. The cases cover every situation of [client applications](10-api-reference.md#client-applications), a rationale that overstates the calculated values and a case that must stop. The rehearsal record shows, per case and in aggregate, whether people recognised the situation and took a permitted action, their errors and timings; it does not rate individuals. People receive the approver or committer role only after training on the decision type, the origin labels and the stop conditions. The language and accessibility needs of the intended users are part of the rehearsal.

## 14.6 Monitoring in operation

| Signal | Use |
| --- | --- |
| Acceptance and rework of proposals | Quality in practice |
| Deviations and conflicts after hand-off | Quality of hand-offs and of data |
| Rule violations in approved options | Must be zero |
| Signs of over-reliance, for example approvals faster than the time needed to open the evidence | Reviewed at aggregate level by independent oversight |
| Drift of evaluation measures on scheduled replays | Early warning before a model change becomes necessary |
| Model version reported by an endpoint differs from the model register | AI-quality incident |

The use-case owner sets the replay cadence and a threshold for each signal.

Statistics are aggregated per decision type and organisational unit, never per person. Groups below a minimum size, which the adopter sets with its data protection function and employee representatives, are not shown.

### AI-quality incidents

An AI-quality incident is a wrong or harmful proposal that reached a person, a reported near miss, a missed mandatory outcome in operation or a breached monitoring threshold. Security incidents follow [security operations](09-security.md#98-security-operations). The use-case owner owns an AI-quality incident, with the design authority as technical lead:

| Step | Rule |
| --- | --- |
| Record | Severity, and the decision types, releases (from the versions in the audit records) and decisions concerned |
| Contain | Switches: agent step off, R3 off, intake paused or decision type suspended; the escalation owner reviews open decisions of the affected release |
| Preserve | Legal hold on the cases concerned; the release record is kept |
| Assess duties | The legal and data protection function decides whether notification duties apply |
| Correct | Root cause; the case and its twins join the evaluation set as failure cases |
| Reinstate | Switches go back on only after a corrected release passes the evaluation gate |

The reference implementation has no incident store. Its incident drill on the Tier A test site ([section 15.7](15-implementation-plan.md#157-basic-tests), `./deploy.sh incident-drill`) runs the steps Record, Contain, Preserve and Reinstate through the decision API and the evaluation gate on a synthetic near miss; Assess duties and Correct are discussed at the tabletop, and the output of the command is the record of the drill. An adopter records real incidents in its own incident process.

## 14.7 Governance

| Role | Responsibility |
| --- | --- |
| Design authority | Approves architecture changes, agent specifications, prompts and model changes; owns the model register and the release records |
| Use-case owner | Owns the decision type, ranking objective, limits for non-binding actions, evaluation targets and tolerances, the business reconciliation, the applicability record, rehearsal records and AI-quality incidents |
| Business function owning a rule set | Approves rule sets and their parameters |
| Data owner | Approves data classes, release contracts and access attributes |
| Security | Approves security controls; owns detection and response |
| Records manager | Owns retention rules and legal holds |
| Legal and data protection | Assesses which laws apply and the organisation's role under each; reviews the applicability record and the data protection impact assessment; decides on notification duties |
| Independent oversight | Reviews evaluation results, exceptions, incidents and the measurement method periodically; can keep the held-out set |

**Independence.** The authors of a change (an agent, a prompt, a tool, a model role or a rule set) do not keep the held-out set or approve the evaluation result of their change, for every decision type (default). Targets, tolerances, scoring rubrics and decision methods are versioned with the evaluation set; relaxing one is a change approved by the use-case owner and reviewed by independent oversight before the evaluation that uses it.

**Exceptions.** An exception accepts a missed target, a regression or a missing expected benefit for one release. It names the measure, scope, reason, compensating controls, expiry and re-test, and the use-case owner and the design authority approve it; neither may be an author of the change. It ends at the latest with the next release, is kept in the release record and is reviewed by independent oversight.

**Model register.** Each model is recorded with its source, licence, version and how it is pinned, its serving profiles (format, quantisation, chat template), deployments, roles, evaluation results, retirement date and planned replacement. Deployments are pinned to a model version with automatic upgrades off where the platform allows it, so that a missed replacement stops the endpoint instead of changing its behaviour (default); otherwise the register records the limit. Local models are pinned by hash and serving runtimes by image digest. A version is replaced before its retirement date through the evaluation gate. Without a qualified fallback profile, the agent step is switched off; the rules-only flow takes over where the decision type enables it, otherwise new cases are escalated.

**Governance records.** The **release record** holds the configuration versions, model deployments, evaluation report, approvals and exceptions of a release; it is kept at least as long as any audit record that names its versions. The records manager sets the retention of these records, legal holds apply, and protected case content in them stays in the local zone. With the decision log, the configuration history and this guidance, these records contribute to the technical documentation that regulators and auditors may request.

## 14.8 Regulatory considerations

The table maps common obligation areas to the controls of the reference architecture. Whether an obligation applies to a given system is a legal question for each organisation; the table is a design input, not legal advice.

Each use case keeps an **applicability record** in its use-case canvas ([section 3.8](03-logical-architecture.md#38-mapping-a-use-case-to-the-building-blocks)): the answers to its purpose and applicability questions, with the organisation's role under each law or rule (for example provider or deployer, controller or processor), the evidence each requires and why others do not apply. The legal and data protection function reviews it before the first release and when the purpose, decision right, data classes, model provider or persons affected change. Decision rights and data classes are not a legal risk classification, and the controls below contribute evidence, not conformity with any law.

| Obligation area | What it requires of the architecture | Controls in the reference architecture | Evidence produced |
| --- | --- | --- | --- |
| Sector accountability (licences, qualified or authorised persons) | Binding decisions by named, authorised people | No commit credentials; version-bound approvals; hand-off and read-back | Decision log with approvals, hand-offs and reconciliation outcomes |
| Human oversight of high-risk AI systems (EU AI Act) | People can understand, disregard, override or reverse the output; logs are kept | Proposals with evidence and origin labels; approval or rejection by people; append-only decision log with retention that respects legal minimums; rehearsals with people | Decision log; evaluation reports; rehearsal records; technical documentation |
| Data protection (GDPR) | Minimisation, purpose limitation, impact assessment, controlled processors | Roles instead of names where possible; pseudonymous actor references in the decision log, which remain personal data while a person can be identified; a minimum group size for statistics; no special categories by default; data classes and zones; telemetry without content | Records of processing; data protection impact assessment |
| Control of sensitive or export-controlled data | Processing only in approved locations by approved people | Local zone for protected classes; release contract; access attributes and filters; consent-based support access | Release contracts; access logs; refusal records |
| Network and information security (NIS2 and national rules) | Risk management, supply chain security, incident reporting | Security zones, Zero Trust, signed supply chain, SIEM integration, detection use cases | Risk register; incident records; release records |
| Security of AI applications (OWASP Top 10 for LLM applications) | Controls against injection, excessive agency and the other risks | [AI-specific controls](09-security.md#96-ai-specific-threats) | Security test results; red-team reports |
| Records management | Retention and deletion according to policy | Evidence retention per kind and decision type; deletion records; legal holds | Retention reports; deletion records |
| Works councils and employee representation, where applicable | Information and consultation; no surveillance of individuals | Aggregated statistics with a minimum group size; rehearsal records without ratings of individuals | Consultation file |

---

Reviewed and curated with the help of AI.
