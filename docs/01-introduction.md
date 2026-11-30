# 1. Introduction

This document describes the problem the reference architecture addresses, the conditions under which the pattern applies, its scope and the assumptions it makes about the operator's environment.

## 1.1 Purpose

The reference architecture is a blueprint for AI agents that support time-critical coordination in regulated operations. It is meant for enterprise and solution architects who design such a solution on Azure and Azure Local. It provides:

- a technology-neutral logical architecture and its realisation with Azure services,
- a generic framework that combines deterministic rules with bounded agents,
- a protocol that keeps every binding change with an accountable person,
- a logging framework for decisions, actions and evidence,
- the communication between a protected local zone and a cloud zone,
- the security services and controls for a secure deployment,
- application programming interfaces (APIs) through which client applications use the agents,
- a test strategy for the local zone without Azure Local hardware.

## 1.2 The problem: hours on the critical path

Many operations run on a critical path: a sequence of dependent activities in which a delay of one activity moves the end date. Planned maintenance, production runs, commissioning projects and other work with a fixed end date are examples. An hour on such a path often has a known and high value.

Time is lost between a change and the decision that responds to it. A late delivery, an emergent finding, a missing qualification or a revised document has to be detected, linked to the affected activities, recalculated, matched with alternatives, checked against rules and decided by the right person. The coordination typically runs through telephone, e-mail and spreadsheets across many systems of record and external partners.

Agents can recover part of that time. They detect changes earlier, link them to the plan, search for alternatives across systems, and prepare options with evidence for the person who decides. Most of the recoverable time lies before the decision, not in the entry of the decision into a system of record.

## 1.3 Two conditions in regulated operations

### Accountability for binding changes

A **binding change** is an entry in a system of record that commits the organisation: stock moves, money is owed, a plan changes or a quality record is signed. Sector law, a licence, a contract or company policy often names the person who is accountable for such an entry, for example the holder of a licence or a person who releases a product or a record under sector rules. Human oversight of high-risk AI systems is also a requirement of the EU AI Act, and the OWASP Top 10 for large language model applications lists excessive agency among the main risks.

Sector laws, licences, contracts and company policies of this kind do not mention agents. They assign accountability to a person or a role. An agent that writes a binding change into a system of record blurs that assignment: the record changes, although the accountable person has neither entered nor checked the change.

The reference architecture therefore separates the roles:

- The agent proposes options with evidence.
- A named approver approves one proposal version.
- The accountable person (the committer, who can also be the approver) commits the approved change in the system of record's own interface, where the system's authorisations, validations and audit trail apply.
- The solution reads the committed change back and reconciles it with what was approved.

No component of the solution holds credentials that can commit a binding change. The only actions the solution may take on its own are non-binding: they bind nobody, can be cancelled at no cost, expire on their own and can be queried by an idempotency key ([decision and action protocol](05-decision-and-action-protocol.md)).

### Control over sensitive data

Most regulated organisations hold a class of data that has to remain under their own control: where it is processed, who can reach it and which law applies to it. Export control, national rules for critical infrastructure, sector regulation and company policy build up this obligation in layers. An agent is useful only if it reads this data, so the condition extends to the agent, its logs and the language models behind it.

The reference architecture therefore uses two hosting zones by data class ([logical architecture](03-logical-architecture.md)):

- The **local zone** runs on Azure Local in the operator's data centres. It processes every data class that the solution handles, including those that must stay under the operator's control, and it hosts the models that read them.
- The **cloud zone** runs in an Azure region. It handles the exchange with external partners and processes only data classes that may leave the operator's data centres.

### The baseline to beat

Much of the work on a critical path needs no AI. Reference lists, validity dates and buffer rules fit into a spreadsheet with an alert. The reference architecture therefore builds the **rules-only flow** first. It serves as the comparator in every evaluation, as the fallback when a model fails, and as the deterministic core that the agents use in any case. An agent is credited only with the outcome it achieves beyond the rules-only flow on the same cases ([evaluation and governance](14-evaluation-and-governance.md)).

## 1.4 When the pattern applies

The pattern fits where all of the following hold:

- time on a critical path has a known value, and time is lost between a change and a decision,
- the work spans several systems of record and often external partners,
- binding changes need an accountable person, and the outcome of a commit can be read back,
- at least part of the data must stay under the operator's control.

The decision guide below helps to place a proposed agent capability. It treats laws and policies as design inputs. Whether a given system falls under a specific rule is a legal question; each use case records the answer in its applicability record ([evaluation and governance](14-evaluation-and-governance.md#148-regulatory-considerations)).

```mermaid
flowchart TD
    accTitle: Decision guide for placing a proposed agent capability
    accDescr: A capability whose result changes nothing binding informs, recommends or drafts with decision rights R0 to R2. A reversible, non-binding hold acts within limits with R3 through the action executor. For a binding change, a named person commits through hand-off, commit and read-back when law, a licence, a contract or company policy names an accountable person, or when an error cannot be detected and corrected at acceptable cost. Otherwise automation within tolerances lies outside this reference architecture, which never grants R4, and needs an explicit risk acceptance. The hand-off path and the R0 to R3 paths then ask whether the capability reads data that must stay under operator control. If so, it runs in the local zone with local models, otherwise it may run in the cloud zone.
    A(["Proposed agent capability"]) --> Q1{"Does its result change<br/>something binding?"}
    Q1 -- "No" --> R0["Inform, recommend or draft<br/>(decision rights R0 to R2)"]
    Q1 -- "Only a reversible, non-binding hold" --> R3["Act within limits (R3)<br/>through the action executor"]
    Q1 -- "Yes" --> Q2{"Does law, a licence, a contract<br/>or company policy name<br/>an accountable person?"}
    Q2 -- "Yes" --> H["A named person commits<br/>(hand-off, commit, read-back)"]
    Q2 -- "No" --> Q3{"Can an error be detected<br/>and corrected at acceptable cost?"}
    Q3 -- "No" --> H
    Q3 -- "Yes" --> R4["Outside this reference architecture:<br/>automation within tolerances needs an explicit<br/>risk acceptance (R4 is never granted here)"]
    H --> D{"Does the capability read data<br/>that must stay under operator control?"}
    R0 --> D
    R3 --> D
    D -- "Yes" --> L["Run it in the local zone<br/>with local models"]
    D -- "No" --> C["It may run in the cloud zone"]
```

Answer six questions before the design starts:

1. Where is the time lost? If it is lost while waiting for a decision, a write path accelerates the wrong step.
2. Who is accountable for a wrong entry by law, licence or contract? That person commits.
3. Can the committed change be read back and compared with what was approved?
4. Which data classes does the agent touch, and where may each be processed?
5. What keeps running if the connection to a provider is lost or withdrawn?
6. Does the solution meet its targets with a model that the operator can run itself?

## 1.5 Scope

| In scope | Out of scope |
| --- | --- |
| Logical architecture and its realisation on Azure and Azure Local | Use-case logic, rule content and prompts for a specific domain |
| Framework for workflows, bounded agents, tools, rule sets and calculations | End-user applications; the reference architecture exposes APIs only |
| Decision and action protocol, including hand-off and reconciliation | Simulators of systems of record or partners |
| Decision log, evidence handling and telemetry | Connections to industrial control, protection or safety systems |
| Exchange between the local zone and the cloud zone | Training or fine-tuning of models |
| Identity, network, data protection, supply chain and security operations | Master data management; systems of record stay authoritative |
| Templates and placeholders for every extension point ([extending the framework](11-extending-the-framework.md)) | Writing binding changes into systems of record |
| Cloud-only test environment for the local zone | Procurement, sizing and cost of a specific deployment |

## 1.6 Assumptions

The reference architecture assumes the following about the operator's environment. Where an assumption does not hold, the affected documents name the alternative.

| Area | Assumption |
| --- | --- |
| Azure platform | An Azure landing zone following the Cloud Adoption Framework, with management, connectivity and identity subscriptions |
| Identity | Users have a hybrid identity in Microsoft Entra ID, with Conditional Access and phishing-resistant multifactor authentication |
| Connectivity | Private connectivity between the operator's data centres and Azure, preferably ExpressRoute private peering |
| Local platform | Azure Local instances on validated hardware in the operator's data centres, with GPUs where local models serve production load |
| Systems of record | Read interfaces, change feeds or database views exist and show the time, author and versions of a change; where possible, a reference field can carry the ID of a hand-off |
| Cryptography | The operator runs a public key infrastructure and hardware security modules for the keys of the local zone |
| Security operations | A security operations centre with a SIEM receives the security signals of both zones |
| Language and platform | Services are containerised; the reference implementation will use Python and Microsoft Agent Framework |

## 1.7 How the guidance is organised

Documents 02 and 03 set out the principles and the technology-neutral design. Documents 04 to 07 describe the framework mechanisms: agents and rules, the decision and action protocol, the decision log and the zone exchange. Documents 08 and 09 realise the design on Azure and secure it. Document 10 describes the APIs for client applications, and document 11 the extension points. Documents 12 to 15 cover testing, operations, evaluation and governance, and the deployable reference implementation.

---

Reviewed and curated with the help of AI.
