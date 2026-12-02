# Glossary

| Term | Meaning |
| --- | --- |
| Access scope | The data a run may read: the rights of the requesting person, or, for an event-triggered run, the attributes of the eligible approvers of the decision it prepares |
| Action executor | The deployment unit that performs non-binding actions under the only identity that can call action interfaces |
| Actor reference | The pseudonymous identifier of a person in audit records; personal data while the person can be identified; the mapping to the person is held outside the ledger, and erasing it removes the link |
| Agent | A model-driven step inside a workflow that chooses tools and arguments within a manifest, nominates candidates and drafts explanations |
| AI-quality incident | A wrong or harmful proposal, a reported near miss, a missed mandatory outcome in operation or a breached monitoring threshold; contained with the switches until a corrected release passes the evaluation gate |
| Applicability record | The part of the use-case canvas that records the purpose, the persons affected, the laws and rules considered and the organisation's role under each |
| Approval | The decision of an accountable person on one option of a proposal version, bound to its version and content hash |
| Approver | The named person who decides on a proposal version; the approver role is set per decision type |
| Audit record | An append-only record of one transition, with identifiers, an actor reference, states, versions and evidence hashes |
| Binding change | An entry in a system of record that commits the organisation, for example a stock movement, an order, a plan change or a signed quality record |
| Boundary gateway | The only path between the zones in the local zone; it opens every connection and applies schema validation and the release check |
| Build machine | The machine with a network path to the registry's private endpoint on which image push and signing, release publication and smoke tests run: a self-hosted runner of the source control service, or a virtual machine in the platform network that the pipeline drives through Azure Resource Manager without inbound connections; one build at a time ([delivery model](13-deployment-and-operations.md#131-delivery-model)) |
| Candidate event | An unvalidated interpretation of a signal, for example the facts extracted from a partner message |
| Candidate provider | A deterministic tool that lists every candidate option for a case; the candidate source of the rules-only flow and of the fallback |
| Capability contract | The inputs with their accepted sources, method and owner, output, not-assessable behaviour and tests of a deterministic capability |
| Case | One issue that the solution works on; it can span several runs and decisions |
| Case family | A case with its twins, paraphrases and translations; it belongs wholly to the development or the held-out set |
| Client profile | The operation, JSON Schema subset, tool call setting and accepted request parameters of a model role |
| Cloud site | A local-zone site in Azure created by the `cloud` site adapter; the Tier A test site and an environment for development |
| Cloud zone | The hosting zone in an Azure region for the exchange with partners and for data classes released for the cloud |
| Commit | The entry of a binding change by a person in the system of record's own interface |
| Committer | The accountable person who commits an approved change in the system of record; the committer role is set per decision type and can be the approver role |
| Data class | A classification that determines where data may be processed (DC1 to DC4 in this guidance) |
| Decision log | Audit records and evidence content in the local zone |
| Decision right | The maximum that the solution may do for a decision type: R0 inform, R1 recommend, R2 draft for approval, R3 act within limits; R4 commit is not granted |
| Decision type | The configuration of a kind of decision: approvers, committers, validity, hand-off, read-back with its deadline, limits and switches |
| Deployment stack | An Azure resource that deploys a set of resources and manages them as one unit; its deny settings refuse changes to the managed resources other than through updates of the stack, except the excluded actions. The test environment uses one stack per layer: the persistent platform layer, the cloud zone layer and each run ([test environment](12-test-environment.md#125-tier-a-design)) |
| Escalation owner | The role that receives escalated cases and decisions whose outcome stays unknown; it can request a new run, close such a decision as not verified or close the case as handled outside the solution |
| Evaluation gate | The conditions that a change able to alter agent behaviour meets before production: hard gates, complete evidence, targets, no regression beyond tolerance, and the comparison with the rules-only flow |
| Evidence content | The content a decision was based on, stored apart from the audit records and addressed by a salted hash |
| Hand-off | The transfer of an approved change to the committer, with the approved values and base versions; one per approved proposal version, whose ID is the reference for the commit |
| Idempotency key | An identifier assigned before the first request of an action or message, so that repeats have no additional effect |
| Label | The data class and access restrictions of generated content, derived from every input of its run |
| Local zone | The protected hosting zone on Azure Local in the operator's data centres; processes every data class that the solution handles |
| Mandatory case | An evaluation case that must stop, escalate, supersede or surface a deviation; one miss in any run fails the evaluation gate |
| Model serving profile | Model server, model artefact, hardware and token check that may serve a model role after the evaluation gate, for example Foundry Local or vLLM ([serving profiles](08-azure-architecture.md#model-serving-profiles)) |
| Non-binding action | An action the solution may take within limits: cancellable at no cost, expires on its own at a fixed time, and deduplicated, cancelled and queried by key |
| Outbox and inbox | Tables that make sending and receiving messages part of the local transaction; the inbox discards duplicates and records the label, set by the receiving unit, and the processing status of each received message |
| Platform bill of materials | The versioned list of platform components and versions with which a release is validated, with support end, owner and validating tier |
| Platform source | The signed source of namespaces, roles, network and admission policies, published only by the platform pipeline and applied by a cluster-scoped Flux configuration |
| Proposal version | An immutable package of options, evidence, rule results, ranking and versions, with a content hash |
| Read-back | Reading a committed change from the system of record to reconcile it with the approval |
| Reconciliation outcome | Committed as approved, committed with deviation, conflict or outcome unknown |
| Release contract | The approved specification of what an outbound message type may carry out of the local zone |
| Release record | The configuration versions and model deployments of a release, with its evaluation report, approvals and exceptions |
| Released reference | An opaque reference or action key that the local zone issues for one recipient and records, so that messages can be checked against it |
| Rule set | A versioned, owned, tested set of deterministic checks with results pass, warning, fail or not assessed |
| Rules-only flow | The workflow with the candidates of a candidate provider instead of the agent step; comparator and fallback |
| Run | One execution of a workflow definition version for a case in the local zone, with its input snapshot; cloud intake of a partner message is not a run |
| Run token | A signed, short-lived token that the decision service issues when it opens a run, for the tool calls and rule evaluations of that run; it binds the run ID, the workflow and agent versions and the access scope that the tool gateway enforces |
| Signal | An observed change: a change feed entry of a system of record or a partner message |
| Site adapter | Infrastructure code that creates a local-zone site of one type (`azure-local` or `cloud`) and fills the site contract |
| Site contract | What every local-zone site provides to the shared deployment layers: the Arc-connected cluster, node pool labels, storage, ingress and load-balancer classes, SQL Server and model endpoints, the registry for the release and images, egress and DNS settings, identity mode |
| Supersession | The replacement of the current proposal version by a new version when one of its inputs or sources changes, a configuration release applies to open decisions or a deviation needs a correction; the decision continues with the new version |
| Switch | A setting per decision type (agent step, R3, intake, suspension) that the use-case owner or security operations change through the Decision API for an emergency stop |
| System of record | The authoritative business system for a kind of data, for example planning, asset management, supply chain or documents |
| Tool gateway | The policy enforcement point for tool calls: the manifest of the agent or, in a run without an agent, the tools of the workflow definition; arguments, access scope, budgets, data class and logging |
| Tool manifest | The closed list of tools an agent may call, derived from its decision right |
| Validated event | A candidate event whose references and sender the workflow host checked against the system of record before any run; its reported facts stay reports of the sender. Only a validated event starts or updates a case |
| Workflow definition | Released configuration in `config/workflows/` that binds a trigger, validation, context tools, a candidate provider, an optional agent, rule sets with their ranking objective, an optional non-binding action and a decision type to the standard workflow |

---

Reviewed and curated with the help of AI.
