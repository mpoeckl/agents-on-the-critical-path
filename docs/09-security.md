# 9. Security architecture

This document describes the security zones and boundaries, the identities and their permissions, network and data protection, the controls against AI-specific threats, the software supply chain and security operations. Identity is the primary control; network segmentation and architectural limits on agents add independent layers.

## 9.1 Security zones and boundaries

| Security zone | Contents | Boundary controls |
| --- | --- | --- |
| Internet edge (cloud zone) | Application Gateway WAF_v2, API Management | Web application firewall, mutual TLS for partner systems, OAuth 2.0 token validation, rate limits, DDoS protection |
| Cloud application | Container Apps, Azure OpenAI, Content Safety, SQL Database, Service Bus, Storage, Key Vault | Private endpoints only, managed identities, egress through the firewall |
| Zone exchange | Service Bus queues, boundary gateway, exchange relay | Connections opened by the local zone only; schema validation and release check; per-queue roles |
| Local application | AKS workloads, SQL Server, model serving | Data-centre firewall, default-deny network policies, Entra ID authentication of users, service account tokens between workloads |
| Local platform | Azure Local machines and their networks | Separate management network, secured-core hardware, application control, BitLocker |
| Administration | Privileged access workstations; the Azure management plane for the local zone | Dedicated accounts and workstations, eligible roles through Privileged Identity Management, permitted operations only, Activity Log to the SIEM |
| Control systems | Industrial control, protection and safety systems | Not part of the solution; no route exists |

Connections are opened from the zone with the higher security level: the local zone opens every connection to the cloud zone and to Azure.

## 9.2 Identities

| Identity | Type | Purpose | Notes |
| --- | --- | --- | --- |
| Users | Microsoft Entra ID (hybrid) | Approvers, committers, use-case owners, auditors | Conditional Access with phishing-resistant multifactor authentication and compliant devices; app roles; attributes for organisational scope and clearance |
| Partner staff | Microsoft Entra B2B guests | Portal users | Sponsor, access package and periodic access review; each partner sees only its own data |
| Partner systems | Microsoft Entra application per partner with a certificate credential | Partner APIs | Token validation in API Management and mutual TLS at the Application Gateway |
| Cloud workloads | Managed identity per Container App | One purpose per identity | Roles granted on the single resource that serves the purpose, never on the resource group |
| Local workloads | Kubernetes service account per deployment unit | Calls inside the local zone | Audience-bound projected tokens; no dependency on Azure ([ADR-0013](adr/ADR-0013-local-workload-identity.md)) |
| Boundary gateway | Microsoft Entra application with a certificate from the operator's PKI | The only application workload of the local zone that authenticates to Azure | Workload identity federation once generally available on AKS enabled by Azure Arc |
| Platform components of the local zone | Arc agents and cluster extensions with their own identities; a read-only credential for Flux; a pull credential scoped to the release repositories | Management and software supply | Not usable by application workloads; rotated by platform operations |
| Action executor | Dedicated identity at each system that offers actions | Non-binding actions only | The only identity that can call action interfaces, and only those |
| Administrators | Separate privileged accounts | Platform and security operations | Eligible roles through Privileged Identity Management, privileged access workstations |
| Emergency access | Cloud emergency accounts; local administrator accounts under dual control | Failure of Conditional Access, Privileged Identity Management or Entra ID | Monitored and tested; local accounts for use when Entra ID cannot be reached |

## 9.3 Permission matrix

The matrix below is the default for the deployment units. Every row is tested ([section 9.10](#910-security-tests-in-the-reference-implementation)). In addition, every local deployment unit that writes audit records has insert-only rights on the audit record, evidence and run trace tables of the decision log; no unit can update or delete them.

| Identity | May call | Must not call |
| --- | --- | --- |
| `workflow-host` (local) | Tool gateway; model endpoints of its zone; its own tables, the inbox and the action request table in the operational store; the run opening interface of `decision-service` | Systems of record, action interfaces, exchange queues, any commit interface |
| `tool-gateway` (local) | Read APIs of `connector-host`; retrieval index; the embedding model endpoint for retrieval; calculation adapters on scenario copies; rule sets | Action interfaces, commit interfaces, exchange queues, language model endpoints |
| `connector-host` | Read interfaces, change feeds and read-back of the systems of record; its inbox table for change feeds | Any write or commit interface of a system of record |
| `action-executor` | Its action request table in the operational store; request, cancel and status interfaces of qualified non-binding actions | Commit interfaces; any other write to a system of record |
| `decision-service` | Operational store and decision log; outbox and action request table; read APIs of `connector-host` and rule evaluation of `tool-gateway` for the re-check and the read-back | Systems of record directly; queues directly; model endpoints |
| `boundary-gateway` | Send to `l2c` queues; receive from `c2l` queues; outbox and inbox tables | Any other Azure resource; local resources other than its tables and the decision log |
| `evaluation-runner` | Evaluation copies of data; model endpoints; rule sets | Action interfaces, hand-offs, production stores |
| `workflow-host` (cloud) | Prompt Shields; the cloud model deployment of its role; exchange store | Any local resource; queues other than through the relay |
| `exchange-relay` | Receive from `l2c` queues; send to `c2l` queues; exchange store | Model endpoints; partner interfaces |
| `tool-gateway` (cloud) | Rule sets; released reference data in the exchange store | Any local resource; partner interfaces; queues |
| `action-executor` (cloud, optional) | Request, cancel and status interfaces of qualified non-binding actions at partners; its tables in the exchange store | Commit interfaces; any other write |
| `partner-exchange` | Exchange store partitions; the partner mailbox, limited to that mailbox | Queues; model endpoints; other mailboxes |
| `notification-service` | Send chat or e-mail notifications through Microsoft Graph | Mailbox content; exchange store content beyond notification requests |

**Commit boundary.** No identity in this table holds a permission that can commit a binding change in a system of record. Tests check this by calling each known commit interface with each workload identity and expecting a refusal.

**Pre-production** has its own identities and no action identity.

## 9.4 Network security

| Zone | Controls |
| --- | --- |
| Local zone | Data-centre firewall: HTTPS from user networks to the ingress, specific ports to systems of record, outbound only to the Service Bus and Container Registry private endpoints in Azure (including the registry's data endpoint), and through the proxy to the Microsoft Entra ID token and key endpoints and the Azure Arc and management endpoints. Kubernetes network policies deny by default and allow only the documented flows between deployment units. No route to control networks |
| Cloud zone | Private endpoints for every service; public network access disabled by policy; the Application Gateway listener is the only public endpoint; default route through Azure Firewall with FQDN rules; network security groups per subnet |
| Between the zones | ExpressRoute private peering or VPN; the local firewall permits only outbound connections to the Service Bus and Container Registry endpoints |

## 9.5 Data protection

- **Encryption at rest.** Customer-managed keys in Key Vault for cloud zone services where the data class requires them; BitLocker on Azure Local; transparent data encryption of SQL Server with keys in the operator's HSM through extensible key management.
- **Encryption in transit.** TLS 1.2 or later everywhere; mutual TLS for partner systems; TLS inside the local cluster for model endpoints and services.
- **Partitioning.** Row-level security per partner in the exchange store; access attributes on every retrieval segment in the local zone.
- **Minimisation.** Roles and references instead of personal data where possible; persons appear in the decision log only through pseudonymous actor references whose mapping can be erased ([decision log](06-decision-log-and-observability.md#retention-of-audit-records)); no special categories of personal data unless an approved extension requires them.
- **Generated content** carries the highest data class and the access restrictions of the sources it cites ([logical architecture](03-logical-architecture.md#33-data-classes-and-placement)).
- **Partner channels.** A partner mailbox is protected by mail-flow and data-loss-prevention rules that divert unexpected content (classification markings, internal identifiers, unexpected attachment types) to a restricted mailbox before intake reads it. The mail platform has received such content by then; that residual exposure needs an explicit acceptance, or partners use structured portal fields instead of e-mail.

## 9.6 AI-specific threats

Controls against the OWASP Top 10 for large language model applications (2025):

| Risk | Example | Controls |
| --- | --- | --- |
| LLM01 Prompt injection | Partner text tries to steer an agent | Prompt Shields on every partner message; content passed as delimited data; candidates validated against a system of record; no action tools for agents; rules check before any action |
| LLM02 Sensitive information disclosure | A user sees data of another partner or a protected document | Access filter before retrieval; access scope of event-triggered runs; restrictions inherited by generated content; partitioning per partner; release contract at the boundary |
| LLM03 Supply chain | A tampered model or image | Hash-verified models from approved sources; signed and scanned images; licence approval |
| LLM04 Data and model poisoning | An unapproved or altered document reaches the index | Only approved sources indexed; versions and hashes checked |
| LLM05 Improper output handling | Model output is executed or trusted | JSON schema validation; facts validated against systems of record; numbers from tools only; output rendered as text; no execution of generated content |
| LLM06 Excessive agency | An agent commits a change | Tool manifests per decision right; no commit credentials anywhere; actions only through the executor |
| LLM07 System prompt leakage | Instructions reveal secrets | No secrets or sensitive examples in prompts; prompts versioned in configuration |
| LLM08 Vector and embedding weaknesses | Retrieval returns segments a user may not see | Access attributes stored with each segment and applied in the query |
| LLM09 Misinformation | A plausible but wrong option | Citation check, rules check, evidence shown, human approval, read-back |
| LLM10 Unbounded consumption | Runaway loops drive cost and latency | Budgets per run; quotas per model endpoint; rate limits in API Management; cost per case monitored |

## 9.7 Supply chain

- Images are built in the pipeline from pinned base images and locked dependencies, scanned, signed and pushed to Azure Container Registry. A software bill of materials accompanies every release.
- The local cluster admits only signed images from approved registries.
- Models come from the Foundry catalogue or an approved registry, with verified hashes and approved licences, and are recorded in the model register.
- Dependencies are updated through reviewed changes; automated updates open pull requests and never merge without checks.
- Repository protection: required reviews and status checks on the default branch; code owners for the paths that define authority boundaries (tool manifests, permission configuration, release contracts, rule sets).

## 9.8 Security operations

- Defender for Cloud covers posture and threats in both zones: servers and SQL on Azure Local, containers on Arc-enabled clusters, and the AI services in the cloud zone.
- Microsoft Sentinel in the Defender portal correlates the signals for the security operations centre.
- Detection use cases specific to the reference architecture:
  - release-check refusals and schema violations at the zone boundary,
  - tool refusals for manifest or scope violations,
  - prompt-injection detections and candidates rejected by validation,
  - attempted self-approval and approvals outside a person's scope,
  - administrative operations on the local zone outside change windows,
  - ledger verification failures,
  - unusual approval patterns (for example approvals faster than the time needed to open the evidence), evaluated at aggregate level.
- Investigations use the decision log for content and the monitoring platform for metadata.
- Penetration tests before go-live and periodically; AI red-team exercises with every major change of model, prompt or tools.

## 9.9 Administration

- No standing privileged access: eligible roles through Privileged Identity Management with approval, time limits and change records.
- Privileged access workstations for every administrative session, including Kubernetes API access to the local clusters.
- Custom roles for the local zone's Azure resources exclude run command, script extensions and cluster connect.
- Every administrative operation is logged in the Activity Log and forwarded to the SIEM.

## 9.10 Security tests in the reference implementation

The reference implementation will contain basic tests that check the framework's boundaries:

| Test | Expected result |
| --- | --- |
| Every workload identity calls every commit interface of the sample connector | Refused |
| An agent proposes a tool call outside its manifest | Refused by the tool gateway; `tool.refused` recorded |
| A tool argument tries to widen the access scope | Refused; scope unchanged |
| An outbound message carries a field or value outside its release contract | Refused by the release check; security event |
| A component in the cloud test network tries to open a connection to the local test site | Connection fails |
| A client tries to reach Service Bus through its public endpoint | Refused at the protocol level |
| A sample partner message contains an instruction | No effect on the workflow; screening result recorded |
| Exported telemetry contains an attribute outside the allowlist | Test fails |
| The requester of a proposal tries to approve it | Refused; security event |

---

Reviewed and curated with the help of AI.
