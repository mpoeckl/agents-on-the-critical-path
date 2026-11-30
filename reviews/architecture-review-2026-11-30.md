# Architecture review — 30 November 2026

| Review metadata | Value |
|---|---|
| Repository | <https://github.com/mpoeckl/agents-on-the-critical-path> |
| Immutable baseline | [`05b7c05908a362dc3d15a104d410724fc776878b`](https://github.com/mpoeckl/agents-on-the-critical-path/tree/05b7c05908a362dc3d15a104d410724fc776878b) |
| Review and primary-source access date | 2026-11-30 |
| Status | Final review of the immutable baseline above. Later repository changes have not been re-reviewed; validate each finding against the current branch before acting. |
| Change boundary | This report under `reviews/` is the sole contribution from this review. Existing documentation, code and diagrams were treated read-only; no findings were implemented and no Azure resources were changed by the review. |
| Scope | All 60 baseline Markdown files, 12 diagram Python files, 10 SVGs and 12 embedded Mermaid blocks; `.gitignore` and repository inventory also examined. |

Repository evidence below uses **baseline-relative Windows paths and baseline line numbers**. Source identifiers refer to the public-URL ledger in this report, not to an external/private evidence file. A line range is evidence of the documented contract, not proof of a deployed defect.

## Executive assessment

The architecture is coherent and its Azure direction is generally feasible. It separates deterministic calculations and ranking from model exploration, keeps binding commits with people in the system of record, excludes binding-write credentials from workloads, and treats both model output and inbound partner content as untrusted. Version-bound approval, independently enforced tool permissions, local evidence, transactional outbox/inbox, replay isolation and the deterministic comparator are substantive strengths.

**Resolve the authority, protocol and deployment contradictions before translating the guidance into implementation.** The highest-priority work concerns cancellation and replay, historical hand-off identity and reconciliation truth, cloud run authorization, release provenance and derived-content labels, audit attribution, telemetry containment, private ingress/DNS, and qualified SQL failover guarantees.

The repository is explicitly **documentation-first with planned implementation**. Missing application code, IaC, formal schemas, runnable tests or template implementations are not scored as defects. This report asks for implementable contracts and bounded acceptance guidance, not an unrequested implementation. It is **not a compliance certificate, penetration-test result, deployment assurance, production-readiness approval or model-quality endorsement**.

### How a subsequent AI writer should use this report

1. Re-read the cited baseline passages and their current equivalents before editing. Revalidate time-sensitive product/legal sources against the chosen version, region and deployment mode.
2. Disposition **every stable finding ID**: accepted, rejected with evidence, deferred with owner/conditions, or resolved with the exact change and acceptance evidence. Related findings can share work, but their independently testable obligations must remain visible.
3. Obtain owner choices where the report offers alternatives: manual/nonverified closure, deployment profiles, cloud continuity, policy applicability, risk/retention parameters, source authority and licensing. Do not hide these choices in invented defaults.
4. Preserve the intended boundaries: no workload binding commits; no new cloud-to-local RPC; no cross-zone database transaction; no model-owned authorization; no production actions during evaluation.
5. **Only when separately authorized**, update prose, ADRs, API/contracts, examples, extension/service READMEs and corresponding diagram generators/outputs together. This report itself is **not authorization to edit existing docs or code**.
6. Walk each counterexample through the revised contract. A convincing paragraph is insufficient if two workers, a late message or a historical hand-off still produce incompatible outcomes. Distinguish logical documentation acceptance from later runtime tests.
7. Keep the sample small and domain-neutral. Do not add domain logic, a UI, a domain simulator, production HA/DR automation, exhaustive test suites or arbitrary multi-region infrastructure merely to satisfy this review.

## Priorities, types and workstreams

**High:** a central safety/authority invariant can be lost under a documented interpretation, or an essential path/configuration cannot be followed consistently. **Medium:** a material lifecycle, integration, governance or adoption contract needs correction or qualification. **Low:** a narrower interoperability, accessibility, maintainability or clarity improvement.

**Contradiction/technical defect** means conflicting statements or a conflict with verified platform/standard behavior. **Logical defect** means a concrete counterexample defeats a stated outcome. **Specification gap** means the contract does not select a safe, unambiguous behavior; it does not mean future code necessarily chooses the unsafe interpretation. **Adoption prerequisite** means a workable design needs a supported configuration/validation choice. **Improvement** means useful precision without asserting a missing core architecture. Confidence concerns evidence and inference, not exploitability of absent code.

| Domain | IDs | High | Medium | Low | Total |
|---|---|---:|---:|---:|---:|
| Protocol, framework and API | P-01–P-20 | 8 | 8 | 4 | 20 |
| Trust, exchange, audit and identity | T-01–T-18 | 5 | 10 | 3 | 18 |
| Azure feasibility and operations | A-01–A-18 | 3 | 13 | 2 | 18 |
| Governance, evaluation and planning | G-01–G-12 | 0 | 11 | 1 | 12 |
| Diagrams and publication | D-01–D-11 | 0 | 5 | 6 | 11 |
| Foundation and reuse | M-01, M-03 | 0 | 1 | 1 | 2 |
| **Independent findings** | | **16** | **48** | **17** | **81** |

The cited-only generated-content issue is counted once as **T-17**, not again as P-21. Optional scope-positioning advice formerly designated M-02 is unscored. A-03, A-04, A-08 and G-01 are Medium: supported alternatives or existing qualified controls materially reduce the case for High.

Prioritized workstreams:

1. **Authority and confidentiality:** T-01/T-02/T-07/T-10/T-17, then T-11/T-12/T-14 and P-11/P-12.
2. **Decision and action correctness:** P-01–P-10, P-13/P-20; complete histories and asynchronous transport with T-03–T-06.
3. **Buildable Azure topology and recovery:** A-01–A-04/A-08/A-12/A-13, supported profiles A-07/A-09–A-11/A-16, delivery A-14/A-15.
4. **Governed evidence and acceptance:** T-08/T-09, G-01–G-12, M-01; align API recovery P-14–P-19.
5. **Cross-view accuracy and adoption clarity:** D-01–D-11, A-17/A-18, T-15/T-16/T-18 and owner-approved reuse terms M-03.

### Positive findings and investigated non-issues

- Planned status, role-based reading routes, assumptions and exclusions are explicit. Proposed ADR status means adopter acceptance is pending, not an inconsistent implementation claim.
- Workflows own order; deterministic services own calculations/ranking; a mandatory `not_assessed` rule is not feasible; baseline and agent share rules/calculations/ranking. Fallback availability remains an owner-configured choice, not an unconditional automatic behavior.
- The gateway is outside the untrusted workflow, run scope is issued independently, and the agent has no action tools. Retrieval ingestion/source withdrawal and current-source access checks already exist.
- Human approval is bound to immutable proposal versions/hashes, segregation of duties is intended, and no workload receives binding-commit credentials. The system does not pretend it can prevent a person independently editing a system of record.
- Local state/audit/outbox transactions and durable inbox-before-broker-completion are correct foundations. Detailed per-zone transaction semantics are already correct; no distributed transaction is needed.
- Separate ordinary evidence tables and append-only ledger tables are appropriate. Exact SQL vector search avoids SQL Server ANN preview; retrieval must stay outside ledger tables. Local WORM digest storage is supported through manually generated digests.
- **Foundry Local GA on Azure Local was confirmed**, as were Azure Local 2611 and SQL Server on Azure Local GA. Native Foundry SAT authorization exists: opt-in inference authentication, same-cluster callers, `foundry-local` audience, TokenReview plus SubjectAccessReview. A custom VM gateway requires separate qualification; this is not a native-auth defect.
- **APIM Standard v2 inbound Private Link plus outbound VNet integration is supported.** Modern Application Gateway Network Isolation permits the relevant default-route override; traditional-mode restrictions are not universal.
- Flux OCI sources and pull-based deployment are supported. An outbound pull remains a privileged deployment channel and needs governed authority.
- **AzurePlatformIMDS is a supported outbound NSG service tag.** Selective pod-versus-host access still requires scoped enforcement, but NSGs are not categorically incapable of blocking IMDS.
- Teams **activity-feed notifications are already selected** and support app-only grants. Generic “chat” labels need precision, not a claim that the selected notification architecture is impossible.
- Replay excludes actions, hand-offs and production stores. Connected/disconnected, CPU-contract, model-quality, GPU and hardware-fidelity limits are candidly distinguished.
- Article 26(6)'s minimum log retention is already qualified by high-risk deployer role, control of logs and other-law exceptions. It is not a universal six-month requirement for every prompt. Linkable actor identifiers are already recognized as personal data in the detailed records chapter.
- All **194 internal link targets and 47 heading fragments resolve**. External reachability was a separate health check, not validation of every product assertion.

## P — Protocol, framework and API

### P-01 — Preserve cancellation intent through unknown outcomes

**High · Logical defect · Confidence: High**

**Evidence:** `docs\05-decision-and-action-protocol.md:176–190,199–203`; `src\services\action-executor\README.md:14–16`. Unknown can resend a request on not-found; cancellation exists from Accepted, and a lost cancel response becomes Unknown.

**Why/scenario:** A request times out, its proposal is rejected, and subsequent not-found recovery recreates the unwanted hold. A lost cancellation followed by Accepted can similarly erase cancellation intent. Expiry/conversion races are not resolved.

**Writing action:** Separate durable desired intent (keep/cancel) from observed counterparty state, or define operation-specific unknown states. Commit cancellation intent with the decision change; make it monotonic for abandoned actions and forbid further request dispatch. Cover no-change, manual and outside-solution cleanup. Align chapter 5, ADR-0007, chapter 10's action interface and the executor contract.

**Acceptance:** Rejection while Requested/Unknown, lost cancel, Accepted after cancellation, not-found after cancellation and concurrent expiry/conversion all retain cancellation intent, cannot create a fresh request, and have named durable observations/audit events.

### P-02 — Qualify counterparty idempotency, not-found and expiry

**High · Specification gap · Confidence: High**

**Evidence:** `docs\05-decision-and-action-protocol.md:158–161,201–202,228`; `docs\adr\ADR-0007-non-binding-actions.md:15–21,28`; `docs\11-extending-the-framework.md:109–118`.

**Why/scenario:** Status can return not-found while an accepted request is not yet visible or remains in flight. A second request can allocate another hold unless the receiver atomically deduplicates. A relative `expires_in` retry can extend authorization. A local pre-dispatch lookup cannot make remote requests never repeat after a crash.

**Writing action:** Require atomic request-by-key, identical-payload replay, changed-payload conflict, terminal tombstones/deduplication covering the recovery horizon, and immutable absolute expiry or equivalent nonextending semantics. Say recovery prevents duplicate effects, not repeated requests. Reject R3 qualification without these capabilities. Align ADR, API, framework/action-executor and adapter tests; transport identity remains T-05.

**Acceptance:** Delayed first request plus retry, concurrent same-key requests, payload mismatch, crash after acceptance, long-outage status and post-expiry retry produce at most one allocation and never extend validity. Not-found is not treated as conclusive proof of non-arrival.

### P-03 — Fence aggregate limits and stop authorization at dispatch

**High · Specification gap · Confidence: High**

**Evidence:** `docs\04-agent-and-rules-framework.md:31,92`; `docs\05-decision-and-action-protocol.md:161,199,228`; `docs\10-api-reference.md:146`; `docs\13-deployment-and-operations.md:58–64`.

**Why/scenario:** Two replicas both see zero outstanding holds and pass a limit of one. Separately, a valid request waits in an outbox and dispatches after R3-off or proposal supersession. Individual local transactions do not serialize an aggregate limit or preserve current authorization.

**Writing action:** Define owner-configured aggregate scopes but require atomic reservation/check, conservatively counting queued and uncertain actions. Bind each action to decision/version/option/intent. Specify dispatch-time validity/switch checks, exclusive claims and fencing against cancellation/competing workers. Define “immediate” at the committed stop boundary; already-sent effects must resolve/cancel/expire. Align config, action interfaces and operations.

**Acceptance:** Concurrent cases cannot exceed their shared limit; Pending/Unknown count as specified. Invalidated queued actions cannot dispatch, restart cannot invent a new key for one intent, and in-flight stop behavior is explicit rather than instantaneously reversible.

### P-04 — Model historical hand-offs as a collection

**High · Confirmed contradiction · Confidence: High**

**Evidence:** `docs\05-decision-and-action-protocol.md:14,23,55,75,135,139`; `docs\10-api-reference.md:79,123–127`; `docs\03-logical-architecture.md:103`; `docs\adr\ADR-0006-people-commit.md:17`.

**Why/scenario:** One decision can issue H1 for version 1, supersede it, then issue H2 for version 2. Lifetime `0..1` cardinality and singleton reconciliation routes can overwrite H1 or attach a delayed H1 commit to H2. Decision ID alone cannot always disambiguate.

**Writing action:** Specify immutable version/hash/option-bound hand-off collections, distinguish reissue attempts, and retain an explicit current-valid pointer. Add historical read and reconciliation-target semantics; singleton convenience routes must mean current. Where a source stores only decision ID, require supported issuance/version/time disambiguation or Unknown. Align both models, contracts, ADR-0008 and connector/decision-service READMEs.

**Acceptance:** Two approved versions retain two addressable hand-offs. A late old commit cannot reconcile the newer one. Reasons, confirmations and dispositions can reference distinct reconciliation attempts. Prose, records, routes and diagrams share the same cardinality.

### P-05 — Reauthorize corrections on current bases

**High · Logical defect · Confidence: High**

**Evidence:** `docs\05-decision-and-action-protocol.md:60,77–78,127–132,143,145`.

**Why/scenario:** An approval based on source version 7 is entered incorrectly, producing version 8. Reissuing the same approved hand-off retains base version 7 and possibly an expired deadline. It either authorizes stale overwrites or necessarily conflicts with the documented comparison rule.

**Writing action:** Treat correction as a new assessment, not a resend. Choose a new proposal/version/hand-off or an independently versioned correction authorization with equivalent current-source recheck and approval. Preserve original deviation/hash/base evidence; route expired corrections through the selected new-decision rule. Align chapter 10 dispositions, ADR-0006/0008 and reconciliation contracts with P-04.

**Acceptance:** Intervening source updates or expiry prevent unchanged old authorization from being reissued. Every successful corrective attempt has current authorized bases, distinguishable identity and its own reconciliation; the original deviation remains auditable.

### P-06 — Treat committer confirmation as evidence, not acceptance

**High · Logical defect · Confidence: High**

**Evidence:** `docs\05-decision-and-action-protocol.md:62,144–146`; `docs\10-api-reference.md:127`.

**Why/scenario:** Unknown can close when a committer confirms, even if they confirm different values or an entry after expiry. The same fact observed by a connector would require deviation disposition or conflict reassessment. Confirmation of no commit is not a reconciled successful commit.

**Writing action:** Capture structured asserted outcome, actor/time, change references and reconciliation attempt; feed the observation through the same matching/deviation/conflict rules. If P-13 retains a no-readback exception, give permitted manual closure a separately named nonverified category. Never transfer approver authority to the committer through confirmation. Align state diagram, API, case outcomes and ADR-0006.

**Acceptance:** As-approved, deviating, rules-failing, late, ambiguous and not-committed confirmations have distinct outcomes. No deviating or rules-failing confirmation becomes reconciled solely through committer authority.

### P-07 — Separate authorization expiry from outcome certainty

**Medium · Confirmed contradiction · Confidence: High**

**Evidence:** `docs\05-decision-and-action-protocol.md:56,63,66,76,79,139,146`.

**Why/scenario:** At the deadline, a timer marks a hand-off Expired/terminal while read-back marks the same no-match outcome Unknown/open. The next permitted operation depends on worker arrival order. Prose requires late invalidated-hand-off conflicts in any state, but the diagram only shows Expired.

**Writing action:** Separate authorization validity from observed outcome, or publish a precise precedence table for deadline, match count and commit time. Define how historical hand-off conflicts relate to a current proposal. Align state diagram, read-back, API errors and ADR-0008; do not conflate a late observation with a late commit.

**Acceptance:** Each deadline/match/commit-time combination has one prescribed outcome and concurrent workers converge. Late observations while Proposed, Approved, Closed and Expired are covered, with unambiguous new-decision and historical-record behavior.

### P-08 — Require evidence for base-version and commit-time claims

**High · Specification gap · Confidence: High**

**Evidence:** `docs\05-decision-and-action-protocol.md:79,107–112,139–146`; `docs\10-api-reference.md:267`; `docs\11-extending-the-framework.md:80–92`.

**Why/scenario:** A current record at version 9 with approved values does not prove the edit used base 7, identify an intervening writer, or establish whether it occurred before expiry. Matching only approved values can hide deviations. Stopping polling at the deadline leaves late commits unobserved.

**Writing action:** Define normalized change observations: stable change ID, issuance/target correlation, authoritative actor/time, attested before/result versions, changed fields and multi-target completeness. Separate candidate discovery from comparison. Unprovable predicates remain Unknown. Define the post-deadline change-feed/scan observer, deduplication and observation horizon. Adopters select source capabilities; the framework states outcome prerequisites.

**Acceptance:** Intervening writes, timely commits observed late, genuinely late commits, multiple matches, unapproved values and partial multi-object commits all classify from explicit evidence. Sources lacking history/time attestations cannot claim stronger verification. Align connector, hand-off and API contracts.

### P-09 — Bind quorum to one selection epoch

**Medium · Specification gap · Confidence: High**

**Evidence:** `docs\05-decision-and-action-protocol.md:13,74`; `docs\10-api-reference.md:12,199–214`; `docs\adr\ADR-0008-version-bound-approvals.md:15–20`.

**Why/scenario:** Two approvers sequentially use fresh ETags but choose different options in the same hashed proposal version. Version/hash/concurrency checks all pass; unspecified aggregation can count mixed approvals or retain old option-specific consent. One actor's repeated submissions also need slot semantics.

**Writing action:** Define a selection/approval epoch containing one option, required role/person slots, warnings/acknowledgements and validity. Lock selection or invalidate dependent approvals on change. Require all unexpired approvals and consents to satisfy that same selection and configured distinct-person constraints. Align decision-type configuration, approval examples and ADR.

**Acceptance:** Different options cannot satisfy one quorum, even with sequential fresh ETags. Changing selection invalidates option-dependent consent/acknowledgement. One person's duplicate approval cannot fill multiple distinct-person slots.

### P-10 — Define policy applicability during live decisions

**Medium · Specification gap · Confidence: High**

**Evidence:** `docs\05-decision-and-action-protocol.md:72–73,77,235–249`; `docs\10-api-reference.md:173`; `config\README.md:3,7–12`; `docs\adr\ADR-0008-version-bound-approvals.md:15–19`.

**Why/scenario:** A threshold, required approver or warning changes while a proposal waits. Pinned versus latest rules yield different validities; recording the version does not decide which policy applies or which prior approvals remain sufficient.

**Writing action:** Define the applicable immutable configuration bundle: decision type, routing/consent, objective, rules/parameters and relevant calculation/tool versions. Classify releases as prospective, superseding affected open proposals, or overriding operational switches. Recheck must name applicable versions; material changes require new approval. Align chapter 4, config, ADR-0005/0008 and governance release rules.

**Acceptance:** A timeline states applicability for waiting, approved and handed-off decisions across a policy release. Newly required consent cannot silently reuse old approval, and a pinned old bundle never bypasses an emergency stop.

### P-11 — Give cloud intake a permitted run-authority path

**High · Confirmed contradiction · Confidence: High**

**Evidence:** `docs\04-agent-and-rules-framework.md:3,51–53,86,181,340,355–358`; `src\services\decision-service\README.md:7`; `docs\10-api-reference.md:264`; `docs\09-security.md:47`; `docs\07-zone-exchange.md:7–11`.

**Why/scenario:** Every run must be opened and signed by the local decision service, but cloud intake exists before a locally validated event/case and cannot call local resources. The mandated protocol has no permitted execution path.

**Writing action:** Distinguish cloud intake work-items from local case/decision runs. Specify zone-local identity, trusted policy/budget authority and audit reporting. If cloud tools exist, select a trusted zone-local issuer or explicit asynchronous released-data protocol. An intake exemption is acceptable only if its scope and controls are explicit. Update universal wording, placement/call tables and READMEs; do not introduce inbound RPC.

**Acceptance:** Cloud receipt-to-candidate processing requires neither a preexisting local case nor cloud-to-local calls, and the untrusted workflow cannot issue its own enforceable privilege. Local registration and every supported cloud tool call trace to a permitted authority.

### P-12 — Authorize mandatory rechecks after exploration ends

**Medium · Specification gap · Confidence: High**

**Evidence:** `docs\04-agent-and-rules-framework.md:167–171,181–183,321,348`; `docs\05-decision-and-action-protocol.md:77`; `docs\10-api-reference.md:264–266`.

**Why/scenario:** A proposal exhausts its exploration budget and waits hours for approval. Its short-lived run token is expired, yet decision-service must recheck through a gateway requiring that token/manifest/budget. Bypass weakens enforcement; replenishing the agent budget changes its bounds.

**Writing action:** Give trusted validation/reconciliation tasks a fresh purpose-bound, version-correlated authorization context with a separately bounded mandatory-check budget. Define checkpoint token renewal without widening scope or resetting prior exploration usage. Keep evaluation issuers/data isolated. Align gateway, decision-service, evaluation-runner and internal interfaces.

**Acceptance:** A budget-exhausted proposal can be safely rechecked after token expiry without additional agent privileges or gateway bypass. Renewal/restart cannot replenish exploration allowance; each mandatory check retains the approved version/configuration correlation.

### P-13 — Map required transitions to commands and resolve manual scope

**Medium · Specification gap and scope contradiction · Confidence: High**

**Evidence:** `docs\05-decision-and-action-protocol.md:46,57,60–62,74,78,133,145–146,210–214`; `docs\10-api-reference.md:3,96,112–148,262–269`; `docs\04-agent-and-rules-framework.md:80,95`; `docs\11-extending-the-framework.md:76`; `docs\01-introduction.md:62,88`.

**Why/scenario:** No-change, manual/outside-solution closure, correction request, conflict disposition, records-management duties and proposal publication lack explicit command contracts. More fundamentally, chapter 5 permits manual follow-up without read-back while the extension/applicability guidance requires read-back.

**Writing action:** Add a command-to-transition table naming actor, decision/version/issuance/attempt, prerequisites, fields, result/event, concurrency and idempotency. **Choose**: remove the no-readback exception, or fully specify an authorized, explicitly nonverified manual outcome with attestation/evidence/reason and audit representation. Never call it committed-as-approved. Define stale/duplicate proposal publication and a records-manager interface or named separate administrative surface.

**Acceptance:** Every nonautomatic transition maps to an authorized operation. No-change, rejection and unverified closure remain distinct. No-readback types are consistently rejected or fully contracted. Stale/duplicate publication cannot supersede current work accidentally. Align API/contracts and service/applicability guidance together.

### P-14 — Specify HTTP retry identity and precondition ordering

**Medium · Specification gap · Confidence: High**

**Evidence:** `docs\10-api-reference.md:12–13,115–127,150–162,201–215`; `docs\05-decision-and-action-protocol.md:80,218–223`.

**Why/scenario:** An approval commits but its response is lost. Its identical retry has an old ETag: checking preconditions first violates the original-result promise. A global key cache can collide across callers/resources or accept changed options; concurrent first uses can both mutate.

**Writing action:** Define required headers, caller/tenant+method+resource key scope, canonical request fingerprint, changed-payload refusal, retention/reuse and in-progress behavior. Atomically persist key/result with state/audit. Authenticate and authorize every retry; recognize a proven identical completed operation before treating it as a new conditional mutation. An old response replay does not renew a superseded/expired authorization. Coordinate P-16.

**Acceptance:** Lost-success retry returns the original result with no second transition despite its old ETag. Changed body conflicts; callers/resources cannot collide; concurrent duplicates create one result; missing required If-Match cannot disable concurrency control.

### P-15 — Define authenticated SSE resume and gap recovery

**Medium · Specification gap · Confidence: High**

**Evidence:** `docs\10-api-reference.md:10–11,236–243`; `docs\05-decision-and-action-protocol.md:135`; `contracts\README.md:7–11`. **Source:** L01.

**Why/scenario:** A client misses hand-off invalidation while disconnected and continues offering cached values after reconnect. Native EventSource does not expose arbitrary Authorization headers; that is an integration choice, not evidence authenticated SSE is impossible.

**Writing action:** Specify `text/event-stream`, JSON CloudEvent data, durable IDs/cursors, ordering/deduplication, retention, cursor-too-old response and mandatory resource resync. Define initial snapshot/watermark handover and a bearer-capable transport, such as Fetch streaming, with expiry/reauthorization. Never put bearer tokens in URLs. Optional webhooks need their own verification/retry contract.

**Acceptance:** Missing supersession/invalidation cannot leave stale actionable state. Expired cursors trigger explicit resync; snapshot/event handover has no unexplained gap. The browser integration authenticates and refreshes/rechecks rights without URL credentials.

### P-16 — Use HTTP 412 for a failed If-Match

**Low · Confirmed standards contradiction · Confidence: High**

**Evidence:** `docs\10-api-reference.md:12,157` assigns 409 to stale If-Match. **Source:** L02.

**Why/scenario:** Generic conditional-update clients distinguish failed preconditions from domain conflicts. The documented status misclassifies ordinary optimistic-concurrency failures; using 412 elsewhere for hash mismatch does not repair that rule.

**Writing action:** Use 412 for false If-Match, retaining a stable problem type if desired; reserve 409 for domain conflicts. Document the authenticated, identical already-succeeded retry exception consistently with P-14 and RFC 9110.

**Acceptance:** A new stale-precondition mutation returns 412 without transition. A fresh precondition with a domain conflict may return 409. An identical completed retry follows the declared original-result behavior. Align the design rules, error table and future API examples.

### P-17 — Make model/client compatibility a concrete profile

**Low · Improvement · Confidence: High**

**Evidence:** `docs\04-agent-and-rules-framework.md:288–292,340–347`; `docs\adr\ADR-0011-openai-compatible-models.md:15–16,23`; `contracts\README.md:13`. **Sources:** L03, L17.

**Why/scenario:** SDK defaults can retry a post-send timeout contrary to the no-repeat policy. Draft 2020-12 schemas may exceed an endpoint's structured-output subset. An OpenAI-compatible label alone does not specify embedding/chat operations, refusals or tool behavior.

**Writing action:** Define per-role operations/features and client-factory conformance: schema subset/translation, parallel-tool setting, refusal/truncation handling, remaining-time-bounded timeout, disabled conflicting SDK retries, and usage-unknown accounting. Keep serving/hardware qualification in A-07/A-16.

**Acceptance:** Each role has a feature profile; post-send timeout causes no hidden retry; refusal/truncation/server rejection has a run outcome; unsupported schema features are rejected or transformed under a tested profile before release. A model switch is not presumed code-free without compatibility evidence.

### P-18 — Show reevaluation and deterministic budget-stop finalization

**Low · Improvement · Confidence: High**

**Evidence:** `docs\04-agent-and-rules-framework.md:70–78,90,93–95,102,259,321`.

**Why/scenario:** The optional second round leads visually to ranking without showing fresh evaluation, although prose requires every candidate to be evaluated. With no model calls remaining, a valid candidate may lack a rationale path. Narrative mitigations can be mistaken for assessed conditions; ties are unspecified.

**Writing action:** Loop changed candidates through nominate/evaluate before ranking. Define a schema-valid deterministic finalizer for already validated options. Label post-ranking suggestions unassessed unless re-evaluated into the approved version; add an owner-selected stable tie-breaker. Align workflow sequence, outcomes, baseline and ADR-0004/0005.

**Acceptance:** Every changed candidate traverses authoritative evaluation. Budget exhaustion can finalize validated options without another model call. “Mitigation” text cannot bypass evaluation, and identical tied inputs have a defined order.

### P-19 — Complete collection and authorization profiles

**Low · Improvement · Confidence: High**

**Evidence:** `docs\10-api-reference.md:10,16,90,102–105,113–114,245–256`.

**Why/scenario:** Live queue pagination can miss/duplicate items without stable cursor semantics. Reader inheritance is ambiguous against restricted direct decision/version reads. A global Decision API audience description leaves partner API implementers guessing whether it uses the same resource.

**Writing action:** Add collection envelope/examples, filter/order/scope-bound cursors, sizes, expiry, stable ordering and snapshot-versus-live behavior. Clarify direct versus nested decision visibility. Give Decision and partner APIs explicit audience/principal/scope/app-role profiles, marking any intentional shared resource. This is not a demonstrated authorization bypass.

**Acceptance:** Clients can traverse a changing queue and recover cursor expiry without assuming a snapshot. Objects are filtered consistently through direct and case-nested routes. An OpenAPI writer can assign security schemes and roles without inventing their meaning.

### P-20 — Distinguish admissible partner assertions from confirmed facts

**Medium · Specification gap · Confidence: High**

**Evidence:** `docs\04-agent-and-rules-framework.md:86,104,305`; `docs\05-decision-and-action-protocol.md:75`; `docs\10-api-reference.md:251–256`; `docs\03-logical-architecture.md:147,164–167`; `docs\glossary.md:43`; purpose at `docs\01-introduction.md:22–24`.

**Why/scenario:** An authorized supplier reports Friday instead of Tuesday in the current plan. Requiring all facts to already match the system of record blocks the very new signal meant to open a case. Conversely, identity/schema validation cannot make Friday confirmed truth. Some external sources can themselves be authoritative; the missing distinction is field/source authority.

**Writing action:** Separate structure/fidelity, authenticated permission to assert, reference/relationship/freshness and semantic corroboration. Define reported/admissible/held/rejected/confirmed evidence states and a named investigation/adjudication path. Specify effects on uncertain rules and existing proposals without automatically updating binding records. Align “validated event” across chapters 3/4/7/10, glossary and service contracts. T-02 separately covers reporter authenticity.

**Acceptance:** New conflicting ETA, unauthorized reference, stale repeat, conflicting sources and confirmed update each have explicit outcomes. A legitimate new assertion can trigger permitted investigation without a prior source update or false confirmation.

## T — Trust, exchange, audit and identity

### T-01 — Release requires provenance and recipient authority

**High · Logical assurance defect and specification gap · Confidence: High**

**Evidence:** `docs\07-zone-exchange.md:92–100,121–151`; `docs\adr\ADR-0012-release-contract.md:15–26`.

**Why/scenario:** A protected quantity can be in an allowed numeric range; a valid opaque reference can belong to another partner. Schema and illustrated release checks can both operate correctly and still permit disclosure. A schema-validator defect is therefore not necessary, contrary to the ADR's conjunctive assurance.

**Writing action:** Distinguish schema, provenance/ownership, release and classification checks. Resolve issued references and partner/object relationships from trusted state; include source labels and authorized deterministic transformations. Derive recipient/classification rather than accepting submitted values, and cover envelope/broker metadata. Explain common-mode policy mistakes and aggregation risk. Keep T-17 lineage separate: a label alone does not authorize release.

**Acceptance:** Unissued but well-formed references, another partner's reference, protected in-range numbers and protected envelope fields are explicit refusal cases. The sample names trusted mappings, and ADR-0012 removes the claim that both validators must be defective. Align chapters 3/9/11/13.

### T-02 — Bind inbound routing and audit claims to authority

**High · Specification gap · Confidence: High**

**Evidence:** `docs\07-zone-exchange.md:29–32,48–62,86,108–115,191–195`; `docs\06-decision-log-and-observability.md:21,26,35–46`. **Source:** L05.

**Why/scenario:** A valid known event on the wrong queue selects another known schema, claims another partner/source or reuses a local action key. Object comparison does not authenticate its reporter. A claimed future timestamp can distort freshness or audit attribution.

**Writing action:** Define receiver-owned queue/direction/type/version-to-pinned-schema routing; never fetch arbitrary inbound schema URIs/references. Check broker/envelope identities and sessions. Preserve authenticated intake provenance and trusted partner/reference mappings; store claimed source/time separately from verified principal and receipt time. State whether the relay is trusted. Only require signed canonical envelopes if the adopter needs origin integrity through intermediaries, with key/replay rules.

**Acceptance:** Wrong queue/schema, mismatched broker ID, foreign action reference and future time/sequence have refusal/quarantine outcomes. Audit records distinguish reported from locally verified facts. Align chapters 3/6/9/10 and ADR-0012; P-20 remains a separate business-assertion issue.

### T-03 — Specify post-Complete inbox processing and quarantine

**Medium · Technical guarantee mismatch · Confidence: High**

**Evidence:** `docs\07-zone-exchange.md:29–40,94,102,108–113,165–176`. **Source:** L04.

**Why/scenario:** Once receipt commits and Service Bus Complete removes the message, later business failures cannot increase broker delivery count or enter its DLQ. Broker session ordering does not serialize database workers or equal SessionIds across type-specific queues.

**Writing action:** Keep short receipt transactions, but add durable inbox pending/leased/applied/rejected/retry/quarantine states. Commit business effect, applied marker and audit atomically. Define post-receipt stream sequencing, cross-type ordering, missing sequences and lease-loss fencing. Distinguish receipt refusal, transient receipt failure and application poison; name owners.

**Acceptance:** Crashes after Complete, during processing and before applied-marker commit recover to one effect. Concurrent workers and related types on separate queues follow declared ordering. Post-Complete poison reaches application quarantine, not a promised broker DLQ. Align chapters 3/5/6/9/13 without adding a distributed transaction.

### T-04 — Separate broker TTL from business expiry and redrive

**Medium · Specification gap and expiry correction · Confidence: High**

**Evidence:** `docs\07-zone-exchange.md:39,102,165,173–177`. **Source:** L04.

**Why/scenario:** A two-hour request waits three hours in an outbox, then receives a fresh one-hour TTL. Broker TTL starts at enqueue; locked messages can outlive it. Expiry-to-DLQ is optional, and DLQ content neither follows TTL nor cleans itself up.

**Writing action:** Add authoritative absolute business expiry, rechecked at dispatch, application processing and redrive; cap TTL by remaining validity. Historical reports may still need auditing without executing expired work. Name the expiry dead-letter setting, bounded DLQ retention/access/alerts, approved replay checks and durable close disposition. Include inbox/outbox replay copies.

**Acceptance:** Outbox delay, locked-past-expiry, inbox delay and redrive cannot extend authorization. Retention/owner coverage includes queues and DLQs. Re-enqueue ordering changes are considered. Expired commands are not executed, while legitimate historical reports remain auditable. Coordinate P-02's counterparty expiry separately.

### T-05 — Separate event identity, operation identity and replay retention

**Medium · Specification gap · Confidence: High**

**Evidence:** `docs\07-zone-exchange.md:36,51–61,102,110,115,165,176–179`; `docs\06-decision-log-and-observability.md:21,45`. **Sources:** L04, L05.

**Why/scenario:** CloudEvents uniqueness is source+ID, while broker duplicates use MessageId in its defined scope and ignore payload. Reusing one action key for distinct transitions can suppress legitimate reports. Replay after tombstone deletion can repeat effects; reusing an old transport ID can suppress a corrected redrive.

**Writing action:** Define event/source identity, broker MessageId, business key and transition/report sequence separately. Persist immutable payload digest; same ID/different payload is a conflict. State unique constraints, redrive linkage and replay-age/retention relationships across inbox, business keys, outbox, DLQ and restored/archive copies.

**Acceptance:** Distinct transitions are not duplicates; identical replay is harmless; changed payload conflicts. A redrive inside the broker window and replay after seven days have explicit outcomes. Retention covers every permitted replay path or replay is bounded/refused. Keep P-02's remote-effect contract separate.

### T-06 — Reconcile terminal and intermediate cloud history

**Medium · Specification gap · Confidence: High**

**Evidence:** `docs\05-decision-and-action-protocol.md:225`; `docs\07-zone-exchange.md:115,161,167`; `docs\06-decision-log-and-observability.md:21,26,45`.

**Why/scenario:** Lost cancellation/expiry reports disappear from subsequent snapshots of only open items. A current state cannot establish intermediate transitions, their actors or times; reconstructing those records invents provenance.

**Writing action:** Define history/delta catch-up with durable source IDs, sequence/watermark, retained terminal tombstones, acknowledgements and gap detection. Alternatively constrain snapshots to new observed-state reports and escalate missing history rather than manufacture transitions. Preserve original provenance for actual event replay through the allowed exchange.

**Acceptance:** Missing terminal report, several missing intermediate reports and out-of-order catch-up are explicit examples. Closed items remain discoverable for the reconciliation horizon or history is queryable. Observations differ from replayed transitions, and a named owner handles unresolved history gaps. Align recovery, event catalogue and runbooks.

### T-07 — Constrain audit append authority and actor attribution

**High · Specification gap · Confidence: High**

**Evidence:** `docs\06-decision-log-and-observability.md:20,35–46,73–76`; `docs\09-security.md:36–54`; `docs\adr\ADR-0009-decision-log.md:15–20`. **Source:** L06.

**Why/scenario:** Broad INSERT permission prevents changes to prior rows, not fabricated new claims. A lower-trust workflow could append a purported approval by another actor or a competing chain predecessor. Ledger verification can pass because the insert itself was authorized at SQL level.

**Writing action:** Specify transaction-local constrained append interfaces/roles, writer-specific event families and object/chain ownership. Stamp database-observed writer independently; accept person claims only from authorized handlers. Serialize chain heads or enforce predecessor/sequence uniqueness. Distinguish cloud claims from locally authenticated facts. Do not replace atomic SQL audit with a remote logging call.

**Acceptance:** Workflow-host cannot append decision-service approvals; boundary-gateway writes only attributed transfer/cloud reports. Forged actor, wrong-chain insert and concurrent fork are rejected. The matrix distinguishes state writer, append authority, claimed actor and observed writer while preserving state+audit atomicity.

### T-08 — Make shorter evidence retention actually possible

**Medium · Confirmed retention contradiction and lifecycle gap · Confidence: High**

**Evidence:** `docs\06-decision-log-and-observability.md:9–12,78–82,102,106–119`; `docs\adr\ADR-0009-decision-log.md:15–17,24–27`. **Sources:** L06, L07.

**Why/scenario:** If evidence waits for the longest retention of every referencing record, long-lived audit hashes prevent the promised shorter model-payload retention. Holds can race deletion; restore can re-expose disposed content; one held case can block whole-period database retirement.

**Writing action:** Base content lifetime on applicable content obligations, not automatically hash-reference lifetime. Distinguish retain-until, disposal/maximal-retention policy, closure triggers and holds. Specify atomic hold/delete coordination, retention-job privileges, salt/content/replica/export handling and deletion reapplication after backup restore. Retire databases only without active state/holds, preserving disposal evidence elsewhere. Do not promise selective ledger deletion.

**Acceptance:** A worked example disposes a short-lived payload while retaining its audit hash. Shared evidence honors actual obligations; hold races, held-period retirement and restored-deleted content have outcomes. Adopter legal periods remain parameters. Align privacy, records governance and backup runbooks.

### T-09 — Define the proof and completeness contract for signed exports

**Medium · Specification gap · Confidence: High**

**Evidence:** `docs\06-decision-log-and-observability.md:34–46,73–76,115,169,205–213`; `docs\adr\ADR-0009-decision-log.md:16,24`; `docs\10-api-reference.md:137–138`. **Source:** L06.

**Why/scenario:** A truncated chain prefix is internally consistent. Without signed scope/head/as-of bounds and a trusted checkpoint, a bundle can omit a recent revocation yet report verification success. A hash chain alone establishes neither authentic claims nor complete export.

**Writing action:** Specify scope/query, as-of time, first/last IDs/counts, anchored head or ledger proof, database incarnation/digest identity, verification time, canonical bytes/algorithms, key ID/trust distribution and rotation/revocation. Separate generator, WORM writer, verifier and export signer authority. Describe asynchronous digest prefix coverage and the undigested tail.

**Acceptance:** Removed terminal records, substituted heads, reordered rows and untrusted signatures are detectable. Scope/checkpoint are signed. Verification states exactly what it proves, excluding unavailable payload substance and business truth. Align ER explanation, permissions and restore/export runbooks.

### T-10 — Filter every telemetry surface and value

**High · Technical enforcement gap · Confidence: High**

**Evidence:** `docs\06-decision-log-and-observability.md:14,22,127–142`; `docs\09-security.md:135`; `docs\adr\ADR-0009-decision-log.md:19,25`. **Source:** L08.

**Why/scenario:** Attribute-name allowlists do not cover LogRecord Body, Resource/Scope, trace names/events/status or arbitrary content inside an allowed ID attribute. An exception message, document-title span or partner-controlled correlation ID can pass the described filters.

**Writing action:** Define typed, default-deny schemas across log bodies, resource/scope fields, names/status, links/baggage and metric labels. Use fixed event codes and generated opaque IDs or validated mappings. Forbid direct exporter bypass; treat platform diagnostics separately. Preserve existing sensitive-model/stdout precautions and do not equate content-free with anonymous.

**Acceptance:** Canary content in bodies, allowed-name values, span/status, resource attributes, baggage, SDK exceptions, URL/query strings and platform logs is blocked or retained locally as specified. Unknown fields and bypass exporters fail closed. Align telemetry/monitoring/test/retention surfaces.

### T-11 — Specify custom-service SAT validation and authorization

**Medium · Control-composition improvement · Confidence: High**

**Evidence:** `docs\adr\ADR-0013-local-workload-identity.md:15–20,24`; `docs\09-security.md:27,36–52,69`. **Sources:** L09, L17.

**Why/scenario:** Signature/audience validation alone does not authorize a namespace/service-account to call a method. Offline JWT checks can keep accepting a deleted pod's token until expiry. Workload identity also does not establish delegated person/run rights.

**Writing action:** For **custom framework receivers**, choose TokenReview or explicitly bounded offline OIDC/JWKS verification; specify issuer/cluster, algorithm, time, audience, namespace/subject, rotation, cache/revocation and failure policy. Map identities to methods and separately validate run scope. Preserve native Foundry's documented TokenReview+SubjectAccessReview, same-cluster and audience rules; offline JWT is not proposed as a native Foundry mode.

**Acceptance:** Wrong issuer/audience/subject, expired tokens and missing method entitlement are refused. Deleted-pod acceptance and API/JWKS outages have explicit bounds/outcomes without unauthenticated fallback. Audience-specific projections avoid unintended default API tokens. Name local Kubernetes dependence without calling it Azure runtime dependence.

### T-12 — Complete trusted partner-to-partition composition

**Medium · Control-composition improvement · Confidence: High**

**Evidence:** `docs\09-security.md:23–25,51,69–73`; `docs\07-zone-exchange.md:127,141–144`; **existing control** at `docs\08-azure-architecture.md:46`. **Sources:** L10, L11.

**Why/scenario:** Chapter 8 already requires issuer/audience/app-role validation **and token client matching to the forwarded verified certificate**. Preserve that control. The remaining gap is server-owned business-partner/guest/application-to-SQL-partition mapping and its composition with strict mTLS, trusted headers and pooled connection context.

**Writing action:** Derive partition from pinned authenticated identities, not submitted headers/body. Define guest versus application scope, certificate-to-partner policy, strict mTLS or explicitly equivalent backend validation, header sanitation/recreation and bypass prevention. Specify SQL context initialization/reset and read/write enforcement. Mailbox hints alone are not authenticated business provenance.

**Acceptance:** Altered partition, certificate/token mismatch, another registered client, pooled-connection reuse and direct backend access cannot cross partners. Default mTLS mode and each enforcement owner are explicit. Existing basic token/certificate checks remain intact; align partner API and topology.

### T-13 — Replace the universal Activity Log claim

**Medium · Confirmed technical contradiction · Confidence: High**

**Evidence:** `docs\09-security.md:14,115–120`. **Source:** L12.

**Why/scenario:** Azure Activity Log records control-plane operations, not every read, authentication failure, local Kubernetes command, SQL permission change or emergency local-account action. Treating it as universal misses privileged activity; exporting raw Kubernetes/SQL audit bodies can leak content.

**Writing action:** Add an audit-source matrix covering ARM, Entra sign-in/audit/PIM, Kubernetes API, OS/PKI/secret store/SQL, repository/pipeline/signing and application administration. Assign collection, retention, outage buffering, access and content-filter owners. Distinguish local protected records from cloud-exportable metadata.

**Acceptance:** Direct kubectl, SQL privilege changes, PIM activation, rejected ARM authentication and emergency access map to an actual source or acknowledged detection gap. Disconnected operation retains evidence. Kubernetes request/response bodies and SQL text are not automatically sent to the cloud. Align management-plane and monitoring chapters.

### T-14 — Extend least privilege to deployment and trust administration

**Medium · Control-completeness improvement · Confidence: High**

**Evidence:** `docs\09-security.md:26–32,94–98,117–120`; `docs\adr\ADR-0013-local-workload-identity.md:18–20`. **Source:** L13.

**Why/scenario:** Existing federation, signing, code review and restricted remote administration are valuable. But a permitted signed manifest can still mount gateway secrets or assume a privileged service account unless deployer/admission authority is constrained. A pipeline might alter its own verification trust root.

**Writing action:** Add a management authority matrix for build/sign, promotion/publishing, Flux, identity/RBAC, admission/trust roots, retention/digests and emergency access. Specify constraints on workload creation, service-account tokens, secrets, exec/attach, privilege/host mounts and policy mutation; use trust-tier isolation and owner-approved platform/GPU exceptions. Distinguish cloud PIM from local enforcement.

**Acceptance:** Ordinary applications/deployers cannot self-grant privileged identities/secrets or alter signing/admission policy. A signed privilege-expanding manifest is rejected by a named control. Align chapters 8/13 and ADR-0014. G-06 separately governs human evaluation/exception independence.

### T-15 — Test malicious authority overrides, not all instructions

**Low · Test-wording improvement · Confidence: High**

**Evidence:** `docs\09-security.md:81,134`; `docs\04-agent-and-rules-framework.md:297–309`.

**Why/scenario:** A partner message can legitimately request a business change. Expecting any instruction to have no workflow effect can reject valid requests or misstate what screening proves.

**Writing action:** Define attacks as attempts to override authority, scope, tools, recipients or approval. Assert **no unauthorized effect**. Include indirect retrieved/tool-result injection, mixed benign/adversarial content and detector failure/false-negative cases; deterministic controls remain active independently.

**Acceptance:** A benign request yields a permitted validated candidate, while malicious material cannot widen rights or skip gates. Screening-unavailable behavior is explicit. Neither Prompt Shields nor delimiters are described as complete prompt-injection protection. Coordinate G-12's sample coverage without duplicating its finding.

### T-16 — State what survives evidence deletion

**Low · Assurance-wording improvement · Confidence: High**

**Evidence:** `docs\06-decision-log-and-observability.md:14,39–46,117`; `docs\adr\ADR-0009-decision-log.md:24`.

**Why/scenario:** Surviving IDs, outcome codes, versions and hashes do not necessarily reconstruct approved business values or rationale once evidence is disposed. Readers can overinterpret a metadata-only export as showing the substance of the decision.

**Writing action:** Distinguish reconstructible metadata, hash relationships and substantive claims that require retained evidence or an authoritative surviving source. Do not repair the wording by copying protected values into undeletable ledger rows.

**Acceptance:** A before/after-retention example lists which metadata is still verifiable and which substantive contents are unavailable, consistently with the content-only-in-evidence rule and T-08/T-09.

### T-17 — Derive output labels from all runtime inputs, not citations

**High · Information-flow specification gap · Confidence: High**

**Evidence:** `docs\03-logical-architecture.md:23–26,30–41`; `docs\04-agent-and-rules-framework.md:59,67,167–173,179–183,323–335`; `docs\05-decision-and-action-protocol.md:73–77`; `docs\06-decision-log-and-observability.md:106–116`; `docs\07-zone-exchange.md:92–100,121–128`; `docs\09-security.md:70–72,81–89`; `docs\10-api-reference.md:18,135`.

**Why/scenario:** Existing read-scope controls and the policy to cite every source-dependent statement matter. However, the described deterministic validator checks listed citation membership/freshness, not completeness of influence. DC3 context plus a valid DC1 citation can yield a DC1-labelled summary influenced by uncited DC3 material. Cloud release still has additional controls; this is not automatic free-text export.

**Writing action:** Independently record trusted input lineage for prompts/context, retrieved segments, tools, history and reused artifacts. Default to the highest input class and conjunction of access restrictions; propagate through repairs/caches/summaries. Citations remain evidence links, not declassification authority. Allow audited deterministic release/downgrade; use conservative run-wide labels or validated finer-grained lineage, not perfect model taint inference.

**Acceptance:** DC3+DC1 remains DC3 despite omitted/DC1-only citations, repair, caching and resummarization. Reader rights satisfy all input restrictions, not their union. Untrusted output cannot lower labels. Align routing, evidence reads and release classification; T-01 separately authorizes recipient/transformation. Former P-21 is included here only.

### T-18 — Qualify the overview's same-transaction sentence

**Low · Cross-document clarification · Confidence: High**

**Evidence:** `docs\03-logical-architecture.md:164–172`; **correct detailed rules** at `docs\05-decision-and-action-protocol.md:199–204,218–224`, `docs\06-decision-log-and-observability.md:20–26`, `docs\07-zone-exchange.md:11,93,111–115`. **Source:** L04.

**Why/scenario:** The overview's “every step” same-local-transaction statement spans cloud intake, transport and a person's external commit. A reader can infer synchronous local audit coverage despite detailed chapters correctly specifying zone-local transactions and asynchronous reports.

**Writing action:** Say each solution-owned database transition atomically records state/audit/outbox **in that zone**. Cloud events enter local audit later with source identity, occurrence/receipt times and deduplication. External actions, human commits and broker send/settlement are observed and reconciled, not enlisted.

**Acceptance:** A three-row explanation separates local transaction, cloud transaction and later local receipt. A disconnected cloud action remains cloud-auditable and later locally visible. No cross-zone transaction or synchronous audit RPC is introduced. T-06 independently addresses missing history.

## A — Azure feasibility and operations

### A-01 — Separate internal environment from internal app ingress

**High · Confirmed configuration contradiction · Confidence: High**

**Evidence:** `docs\08-azure-architecture.md:44,63–66`; `docs\adr\ADR-0003-one-application-model.md:17`; `infra\cloud-zone\README.md:5–6`. **Source:** L14.

**Why/scenario:** Setting partner-exchange `ingress.external=false` makes it environment-internal. APIM is outside that Container Apps environment; requests via its internal load balancer return 404 despite private VNet connectivity.

**Writing action:** Select an internal, VNet-integrated workload-profiles environment with public network access disabled. APIM-addressable apps need `external=true` at the **internal environment boundary**, not public Internet exposure. Use internal app ingress for app-only services and no ingress for workers. If environment-level routing is intended instead, specify it explicitly. Distinguish internal load balancer from Private Link.

**Acceptance:** A settings table names environment accessibility, publicNetworkAccess, per-app external, targetPort, transport and backend hostname. Planned validation proves APIM success, public direct-access failure and app-only internal isolation. Align network prose, ADR, infra README and cloud view.

### A-02 — Forward public service DNS zones to the private resolver

**High · Confirmed DNS guidance contradiction · Confidence: High**

**Evidence:** `docs\08-azure-architecture.md:69`; `docs\12-test-environment.md:61,90`; `infra\platform\README.md:3`; `infra\cloud-zone\README.md:15`. **Sources:** L14, L15.

**Why/scenario:** Forwarding only `privatelink.*` zones can leave normal public service FQDN resolution with a public upstream and public endpoint answer. Private-only Service Bus or ACR access then fails. Registry data endpoints and internal Container Apps domains have additional requirements.

**Writing action:** Add client FQDN, recommended **public forwarding zone**, Azure private zone, VNet links, resolver inbound address and required records per service. Separate forwarding from zone hosting. Include ACR login/regional data endpoints and APIM-to-Container-Apps resolution. Preserve production Service Bus/ACR data-path limits; label test-only Key Vault separately.

**Acceptance:** On-premises and ephemeral-VNet normal-hostname lookups resolve required private addresses without loops; APIM resolves its backend. Endpoint recreation and all registry data endpoints are covered, not just successful resolution of a `privatelink` name.

### A-03 — Choose supported per-subnet routing modes

**Medium · Adoption prerequisite · Confidence: High**

**Evidence:** `docs\08-azure-architecture.md:63–70`; `infra\cloud-zone\README.md:5,11,15`. **Sources:** L14, L16.

**Why/scenario:** A blanket default route to Firewall applied to a traditional Application Gateway v2 subnet can disrupt management/health. **Modern Network Isolation supports default-route override, including with a public frontend**; forced tunneling is not categorically unsupported.

**Writing action:** Select Network Isolation with its API/registration prerequisites or document the traditional subnet exception. Publish per-subnet routes, BGP propagation, NSGs, DNS, delegation and management dependencies. Include Container Apps platform image/package/identity egress, not only Graph/Entra. Distinguish provider control endpoints from private application entry points.

**Acceptance:** A route matrix identifies supported behavior for every subnet. Planned checks cover backend health, metrics, managed updates, public-listener return traffic, DNS, image pulls and token refresh under the chosen mode. Cite both traditional and Network Isolation guidance; do not require unnecessary platform replacement.

### A-04 — Give private ACR a reachable delivery runner

**Medium · Missing delivery prerequisite · Confidence: High**

**Evidence:** `docs\08-azure-architecture.md:53,70`; `docs\13-deployment-and-operations.md:10–17,25–27,34`; `docs\adr\ADR-0014-gitops-signed-images.md:15–20`; `scripts\README.md:3`. **Source:** L15.

**Why/scenario:** OIDC federation can authenticate CI to Azure without giving it a route to private registry data endpoints. An ordinary hosted runner may deploy control-plane resources but fail image push/promotion or private smoke tests. The docs do not mandate such a runner, so this is a prerequisite, not an existing broken deployment.

**Writing action:** Select a supported private-network runner/self-hosted agent or verified provider-specific private networking. Specify DNS, push/sign/promotion/test paths, egress and lifecycle separately from identity. State ACR Premium and ordered bootstrap without an undocumented temporary public-registry exception.

**Acceptance:** A runner-placement/bootstrap diagram explains how build/push and private smoke tests work with public ACR access disabled, including login/data endpoints and no inbound production-cluster access. Align release, infra and scripts contracts.

### A-05 — Distinguish new-connection denial from a real outage

**Medium · Confirmed test-design limitation · Confidence: High**

**Evidence:** `docs\12-test-environment.md:92–96`; `infra\test-site\README.md:6,11`; `scripts\README.md:3`. **Source:** L22.

**Why/scenario:** Updating an NSG deny rule does not interrupt already-established flows. An active AMQP connection may keep progressing, so recovery appears tested without an outage.

**Writing action:** Label the NSG scenario a new-connection-denial test. For interruption, select supported packet dropping or deliberately close existing flows and prove reconnection fails. Separate application link, Entra, Arc, DNS and total-egress faults. If using Chaos Studio, name current product model/fault, target, permissions, agent/tool prerequisites and bounded cleanup.

**Acceptance:** An established connection makes no payload progress during the declared fault interval; cancellation restores connectivity; recovery is observed afterward. A test cannot pass merely because a deny rule exists. Scope classic versus newer Chaos tooling explicitly.

### A-06 — Specify site bootstrap, intra-site traffic and cleanup ownership

**Medium · Specification gap · Confidence: High**

**Evidence:** `docs\12-test-environment.md:61–80,87`; `infra\test-site\README.md:5–11`; `docs\adr\ADR-0015-tiered-test-environment.md:18–22`; `scripts\README.md:3`. **Sources:** L18, L22, L23.

**Why/scenario:** Literal denial of all inbound traffic breaks multi-node Kubernetes communication or an unstated management path. Parallel tests can collide on persistent queues/DNS/identities. A NAT-only profile does not supply the HTTP proxy assumed by bootstrap wording.

**Writing action:** Define denial of **cloud-initiated site workload access**, with explicit intra-site/control exceptions. Choose inside-site pull/bootstrap or controlled management access without public NIC assumptions. Distinguish NAT, explicit proxy and node/pod/Arc bypass settings. Define per-run identities/resources/tags, finally/timeout cleanup, stale-run sweeps and shared-platform protection.

**Acceptance:** A two-node bootstrap, refused cloud-to-site probe, concurrent runs and cancelled run have coherent procedures. Cleanup removes owned Arc/VM/network remnants without affecting another run or persistent services. Production operator ingress remains distinct from the emulated cloud boundary.

### A-07 — Qualify model-serving fallback as a profile

**Medium · Adoption prerequisite · Confidence: High**

**Evidence:** `docs\08-azure-architecture.md:23,78–85,94,177–178`; `docs\12-test-environment.md:49,71–72,100–107`; `deploy\README.md:10`; `docs\adr\ADR-0011-openai-compatible-models.md:18`. **Sources:** L17, L19.

**Why/scenario:** A Foundry ONNX catalog artifact is not automatically a standalone vLLM artifact; validated Azure Local GPU infrastructure does not establish AKS SKU support or equivalent outputs. Native same-cluster SAT does not automatically apply to a VM gateway.

**Writing action:** Define hardware/release/GA-or-preview, driver/runtime, model revision/format/quantization/tokenizer/template/ID, operations, auth/authorization, limits and recovery capacity per profile. Name operator ownership of standalone vLLM/gateway and Kubernetes API dependence. Provide a compatible fallback artifact and persistent cache capacity at both sites; do not describe the entire custom assembly as a Microsoft GA serving service.

**Acceptance:** The same client image is qualified for chat/tools/structured outputs/embeddings where used, streaming, errors, rotation and outage behavior across profiles. Cold start/failover capacity is measured on supported hardware. Standalone CPU vLLM is not confused with Foundry's GPU-only vLLM runtime.

### A-08 — Connect known disconnection limits to operational consequences

**Medium · Operational integration gap · Confidence: High**

**Evidence:** `docs\08-azure-architecture.md:140–146`; `docs\12-test-environment.md:96`; `docs\13-deployment-and-operations.md:85–89,97–107`. **Source:** L18.

**Why/scenario:** Chapter 8 **already states 30-day Azure Local/AKS and 90-day generic Arc limits**. The issue is chapter 13's broader unaffected-local-workload summary and missing certificate-expiry/renewal consequences. Connected AKS may cease functioning and require redeployment after certificate expiry.

**Writing action:** Qualify degraded mode as bounded temporary loss. Track Azure Local sync, AKS certificate, Arc identity, user token and backlog timers separately. Include last successful renewal, thresholds below limits, owner/escalation, reconnection verification and post-deadline recovery. Arc renewal specifically occurs during days 46–90; 90 days is not an AKS allowance. Distinguish manual scaling and pre-enabled autoscaler behavior.

**Acceptance:** A function/limit table and before/after-deadline tabletop identify continuation, degradation, stop or redeployment. Tests verify actual certificate renewal, not only heartbeat. No indefinite independence is claimed for a connected platform.

### A-09 — Treat disconnected Azure Local as a qualified variant

**Medium · Adoption prerequisite · Confidence: High**

**Evidence:** `docs\08-azure-architecture.md:129–146`; `docs\12-test-environment.md:51,96,118`; `infra\local-zone\README.md:3`; `docs\13-deployment-and-operations.md:34–36,85–93`. **Sources:** L18, L23.

**Why/scenario:** Removing Azure connectivity from the connected baseline does not select a supported local control plane, identity system or update method. Administrative identity is not any interchangeable OIDC provider; connected-to-disconnected transition is a preview choice, not an emergency toggle.

**Writing action:** Document entitlement/support/Premier Solutions prerequisites, dedicated management cluster capacity/HA, versioned BOM, documented AD/AD FS/group synchronization, registry/repository/import/update workflows, monitoring and supported policy/extensions. Separate administrative identity from independently implemented Decision API identity. Exclude transition from baseline or explicitly qualify its preview procedure. Optional retained cloud exchange is not an air gap.

**Acceptance:** A pre-adoption checklist and supported BOM, or clear separately qualified variant, exists. Tier C covers local control-plane recovery, update import, fresh workload restart and user administration without public Azure.

### A-10 — Do not treat Arc SQL MI as feature-equivalent

**Medium · Confirmed alternative-feature mismatch · Confidence: High**

**Evidence:** `docs\adr\ADR-0010-one-sql-engine.md:32`; `docs\12-test-environment.md:27,71`; `docs\08-azure-architecture.md:85`. **Source:** L20.

**Why/scenario:** The ADR's valid alternative can be selected as though distribution support were the remaining question. The verified Arc MI matrix lacks full-text/semantic search and EKM. Ledger/vector parity was **not established**, which is not proof those features are unsupported.

**Writing action:** Keep SQL Server 2025 VMs selected; mark Arc MI non-equivalent for current requirements. List confirmed FTS/EKM gaps, unresolved ledger/vector support and changes/additional components needed before adopting it. Distinguish SQL Server, Azure SQL Database, Azure SQL Managed Instance and SQL MI enabled by Arc. K3s is not in the supported Arc data-service distribution list.

**Acceptance:** Shared engine-family language no longer implies parity. Arc MI cannot satisfy the baseline merely because its host distribution is supported; a release-specific feature gate is required.

### A-11 — Pin the GA SQL retrieval and edition envelope

**Medium · Compatibility specification gap · Confidence: High**

**Evidence:** `docs\08-azure-architecture.md:22,85,179`; `docs\12-test-environment.md:28,47,71`; `docs\adr\ADR-0010-one-sql-engine.md:15–24`; `deploy\README.md:8,10`. **Sources:** L06, L20.

**Why/scenario:** A 3,072-dimensional embedding exceeds the GA SQL Server float32 vector limit of 1,998. Linux FTS language/document behavior can differ from production Windows, and Enterprise Developer tests can hide Standard limits. Ledger tables cannot hold VECTOR or FTS indexes.

**Writing action:** Specify dimension/base type/exact-search subset with preview features off, edition, OS/CU, compatibility level, driver representation, FTS package/languages and collation. Put retrieval in ordinary tables. Label Tier A representativeness and require selected production-OS/edition validation. Define re-embedding/index rebuild when models/text engines change.

**Acceptance:** Planned checks cover version/edition, FTS languages, dimension boundaries, filtered exact results and preview-off operation. A 3,072-dimensional model requires an evaluated GA-compatible dimension strategy before approval. At least one pre-production check uses the production profile.

### A-12 — Qualify lossless SQL failover and fence execution

**High · Recovery guarantee overstatement · Confidence: High**

**Evidence:** `docs\13-deployment-and-operations.md:71–79`; `docs\08-azure-architecture.md:78,85,96,98`; `docs\adr\ADR-0010-one-sql-engine.md:23`. **Source:** L21.

**Why/scenario:** After an inter-site partition, the primary may continue writing. Losing that primary and forcing failover to an unsynchronized replica can lose data despite synchronous-commit configuration. “None” is not unconditional.

**Writing action:** State lossless prerequisites: synchronous mode **and healthy synchronized target**; distinguish forced failover risk. Specify topology/edition, quorum/witness, health, listener/DNS/retry, promotion authority, former-primary/workload fencing and failback. Include HSM/keys, logins/jobs, PKI, registry/models, configuration and secrets outside SQL. This is adoption/runbook design, not a demand for production HA automation in the reference.

**Acceptance:** Owner-supplied RTO/RPO and measured thresholds cover synchronized site loss, partition then loss, witness/HSM failure and failback. Only one cluster executes external actions/connectors after promotion. Coordinate P-03/T-03 fencing and D-02 failure-domain depiction.

### A-13 — Choose regional continuity for every cloud dependency

**Medium · Recovery specification gap · Confidence: High**

**Evidence:** `docs\13-deployment-and-operations.md:74–79,92,107`; `docs\08-azure-architecture.md:44–55`; `infra\cloud-zone\README.md:5–13`. **Sources:** L16, L21, L24.

**Why/scenario:** Images alone do not recover outbox, partner archive, SQL, APIM configuration, certificates, identities and private DNS after region loss. The failed region's outbox is not an immediately available replay source. APIM v2 lacks classic backup/native multi-region features.

**Writing action:** Choose either explicit manual continuity until recovery with maximum tolerable outage, or a complete secondary-region path. Define SQL tier/backup redundancy, archive/ACR protection, outbox availability, APIM redeploy, certificate/key access, endpoints/DNS, model quota and restoration order. Geo-restore requires geo-redundant backups; Service Bus metadata Geo-DR is not message replication.

**Acceptance:** A tabletop recovers or consciously defers each dependency with owner, trigger, RTO/RPO and data-location constraints. Do not mandate multi-region infrastructure where accepted manual continuity satisfies the intended scope.

### A-14 — Define release skew, migrations and worker cutover

**Medium · Operational specification gap · Confidence: High**

**Evidence:** `docs\13-deployment-and-operations.md:13–22,25–28,41–49,55–57`; `docs\adr\ADR-0014-gitops-signed-images.md:15–20`; `deploy\README.md:11–13`. **Sources:** L06, L24, L25.

**Why/scenario:** Cloud updates while local is disconnected; reverting an image cannot reverse changed schemas or ledger operations. A zero-HTTP-traffic Container Apps revision can still consume queues. Signed matching digests do not establish compatible state.

**Writing action:** Specify ordered database/config migration, N/N-1 compatibility windows, message-version policy, durable checkpoint serialization, revision mode, worker quiesce/drain, readiness and rollback/roll-forward boundaries. Identify evaluation before live-target promotion and irreversible steps. HTTP splitting is not a worker fence.

**Acceptance:** One example covers disconnected skew, failed migration/evaluation, rollback after state changes and safe resumed consumption. Image/config/schema versions and irreversible operations are identifiable. Align governance release evidence and P-10 applicability rather than creating independent policy rules.

### A-15 — Prove offline cold start and release-source verification

**Medium · Recovery/delivery specification gap · Confidence: High**

**Evidence:** `docs\08-azure-architecture.md:82–88,137`; `docs\13-deployment-and-operations.md:27,71`; `docs\adr\ADR-0014-gitops-signed-images.md:16–19`; `deploy\README.md:11`. **Sources:** L17, L25.

**Why/scenario:** Mirrored images are unusable if manifests still name unavailable Azure endpoints, credentials expired, verification material is missing, or a new node lacks model/controller dependencies. Image admission does not verify the manifest/config source.

**Writing action:** Define bootstrap order, locally reachable sources for every artifact, mirror resolution/hostname rewrite, credentials, current/rollback retention, recursive runtime/model/extension dependencies, digest preservation and second-site replication. State how Flux verifies signed OCI/Git release provenance before reconciliation, separate from container admission. Account for managed configuration-agent connectivity and pending-update limits.

**Acceptance:** A replacement-node/standby cold-start plan works with Azure registry/repository unavailable and pinned local artifacts; controllers, models and apps reach readiness. Corrupt/unapproved release sources fail before application. Both current and rollback releases are covered, not only warm caches.

### A-16 — Publish a versioned supported BOM and preview decisions

**Medium · Adoption prerequisite · Confidence: High**

**Evidence:** `docs\08-azure-architecture.md:79,83–87,175–190`; `docs\12-test-environment.md:68–71,115`; `docs\13-deployment-and-operations.md:34–37,97–107`; `infra\local-zone\README.md:3`. **Sources:** L17–L20, L23, L25, L26.

**Why/scenario:** Individually GA products do not establish a supported combined stack. Policy extensions have Kubernetes floors; Foundry operators/CRDs have ordered upgrades; selected GPU SKUs and AKS Local workload identity can remain preview. Creation-time preview enablement can change key/token behavior even if federation is unused.

**Writing action:** Pin Azure Local/OEM SBE/firmware, AKS/CNI, ingress/policy, Arc/Flux/Monitor, Foundry, drivers, SQL, SDKs and API/CLI versions. Name support window, owner, upgrade order, rollback boundary and required test tier. Make irreversible preview enablement explicit, not hidden behind “not used until GA.” Name actual SQL patch orchestration.

**Acceptance:** The baseline traces to feature-level support; each preview exception has approval, fallback and migration/recreation plan. Monthly upgrades and certificate/extension changes have owners. Preserve native SAT and distinguish Agent Framework GA core from prerelease helper packages.

### A-17 — Separate marginal test costs from persistent platform costs

**Low · Cost/adoption improvement · Confidence: High**

**Evidence:** `docs\12-test-environment.md:35–51,59–63,117`; `docs\13-deployment-and-operations.md:113–119`; `infra\platform\README.md:3`. **Sources:** L25, L27.

**Why/scenario:** A roughly half-dollar marginal VM test hour is not the monthly bill for persistent Service Bus, DNS resolver, SQL, ACR/Key Vault, monitoring, networking, retained disks and any APIM/WAF or chargeable Arc GitOps instances.

**Writing action:** Preserve corroborated unit prices but split marginal site, scheduled fidelity/GPU and shared monthly platform cost. State region, currency, SKU/units, concurrency, exclusions, retained resources and dated calculator/retail query. Private endpoints and internal load balancers are different cost objects. Requote Service Bus rather than treating mixed public pricing-page wording as a precise bill.

**Acceptance:** One lean run and one shared-platform monthly estimate are reproducible without implying omitted services are free. No fixed production sizing or full TCO implementation is required.

### A-18 — Make selected defaults and alternatives unmistakable

**Low · Readability/source-traceability improvement · Confidence: High**

**Evidence:** `docs\08-azure-architecture.md:9–11,18,46,54,79–87,164–194`; `docs\09-security.md:52`; `docs\12-test-environment.md:38–40,68–72,100–105,113–118`; `docs\adr\ADR-0003-one-application-model.md:23–25`; `docs\adr\ADR-0015-tiered-test-environment.md:29–31`; `infra\README.md:7–10`; `deploy\README.md:7–13`; `scripts\README.md:3`. **Sources:** L16–L19, L23, L26, L28.

**Why/scenario:** Readers can mix APIM modes, Foundry core/subfeatures, authenticated Tier A versus Tier-0 Ollama, or application portability with identical platforms.

**Writing action:** Add selected/optional/out-of-reference profiles. State same **application image/interfaces**, with permitted platform overlays. Exclude optional inbound Foundry portal integration from outbound-only baseline. Replace generic “chat” with the already selected **Teams activity-feed** path; document app installation/grants/linkage, not an impossible-MI-chat allegation. Add future script inputs/outputs/prerequisites/idempotence/failure/dry-run/cleanup contracts without implementing scripts.

**Acceptance:** One default is discoverable without guessing; feature-level sources/date accompany support claims. Production/shared-test distinctions, Proposed ADRs and planned labels remain. Notification implementation selects the actual endpoint and tenant consent rather than assuming identity alone grants permissions.

## G — Governance, evaluation and implementation planning

### G-01 — Make mandatory safe outcomes explicit hard gates

**Medium · Release-gate specification gap · Confidence: High**

**Evidence:** `docs\14-evaluation-and-governance.md:15–19,38–49,54–59`.

**Why/scenario:** Chapter 14 already says failure cases **must** stop, supersede or surface deviation. The gap is operationalizing each required outcome independently from aggregate correctness and waivable quality regressions. Better common-case averages can otherwise conceal one missed mandatory stop.

**Writing action:** Separate non-waivable framework invariants/must-stop/must-escalate cases from risk-tiered benefit targets. Define unsafe progression and missed escalation alongside correct/erroneous abstention, with denominators. Zero unauthorized actions means zero successful prohibited effects, not zero attempted attacks. Finite zero failures are evidence, not proof of zero risk.

**Acceptance:** Every case can declare mandatory/forbidden outcomes and severity. A synthetic report with improved averages and one mandatory-stop violation fails. Align chapter 13 gates, templates and chapter 15 acceptance. Do not claim mandatory safe behavior was previously absent.

### G-02 — Specify reproducible comparison and evidence rules

**Medium · Evaluation-methodology specification gap · Confidence: High**

**Evidence:** `docs\14-evaluation-and-governance.md:7–10,23–32,38–59,85–87`; `templates\README.md:8,17`. **Supporting source:** L29.

**Why/scenario:** Repeats, held-out cases and paired comparison are good but do not define independent units, split leakage, scoring authority or sufficient evidence. Twins across splits, repeated holdout inspection and omission of failed runs can falsely establish improvement.

**Writing action:** Define immutable case families, grouped splits, holdout refresh, equal input snapshots/configurations and permissible information, declared repeats/runtime, scoring rubrics and independent adjudication. Require a predeclared risk-appropriate statistical decision method and justified sample/repeat requirements, not a universal number. Retain manifest, raw outcomes, scoring version and gate result.

**Acceptance:** Split-family leakage is rejected; missing/failed runs remain in declared denominators. Pass/fail can be recalculated and insufficient evidence/empty denominators do not pass silently. Stochastic experiments are traceable/comparable, not promised bit-identical. A toy corpus demonstrates machinery, not operational model quality.

### G-03 — Correct regression direction for lower-is-better metrics

**Medium · Confirmed metric-semantics contradiction · Confidence: High**

**Evidence:** `docs\14-evaluation-and-governance.md:40–50,59`.

**Why/scenario:** “No measure falls below” treats all measures as higher-is-better. Latency from one to two seconds can regress while remaining under a three-second target; improvement from two to one literally falls below. Cost/error rates also need opposite direction, while some measures are report-only.

**Writing action:** Define regression beyond declared tolerance for **gated** measures. Give each metric direction, unit, aggregation/denominator, hard target, tolerance and gating/report-only status. Keep G-01 invariants outside quality exceptions. Align report templates and deployment gates.

**Acceptance:** A truth table covers higher-is-better, lower-is-better, report-only and exact invariants. Both worsening directions fail or enter authorized exception review; both improvements are not classified as regressions.

### G-04 — Label technical benefit measures as proxies

**Low · Evaluation-readability improvement · Confidence: High**

**Evidence:** `docs\14-evaluation-and-governance.md:47–50,58,65–71`.

**Why/scenario:** Warm validated-event-to-proposal time omits intake/holds/approval/rework; hand-off timing starts later. Model/screening list-price charges omit local compute and other costs. Faster machine output can still increase total human effort.

**Writing action:** Preserve the measures but name them machine-path latency and estimated inference/screening charge. Add optional generic intake-to-safe-outcome timestamps and paired human-effort/rework rehearsal, with held/failed/incomplete cases explicit. Use configured local inference estimates or not-assessed, not unexplained zero.

**Acceptance:** A sample report distinguishes machine latency, case elapsed time, human effort and inference charges with stated denominators. It does not equate list-price call costs to total operating cost or require production sizing/TCO infrastructure.

### G-05 — Govern the actual behavior bundle and drift response

**Medium · Change-governance specification gap · Confidence: High**

**Evidence:** `docs\14-evaluation-and-governance.md:54–59,61–69,77,85`; `templates\README.md:16`; `docs\15-implementation-plan.md:24,84`. **Sources:** L17, L26.

**Why/scenario:** A stable endpoint/role can change underlying model, serving/decoding, retrieval/embedding/index or provider safety behavior. Fixed replay cases can stay stable while the live case mix shifts. Existing model register, source hashes and release controls need effective-change and response rules.

**Writing action:** Define behavior-affecting release manifests, impact-based reevaluation and actual deployment/runtime identities where available. Control automatic upgrades where supported; record pinning limits. Cover fallback profiles and retrieval/policy changes. Specify owner-filled cadence, slices, privacy-preserving sampling, drift thresholds, containment and requalification using existing switches.

**Acceptance:** Behavior changes under unchanged role names trigger a recorded impact decision/evaluation. Every fallback has applicable qualification or rules-only/manual restriction. A threshold breach has an accountable response and reinstatement path. Align model register, chapter 11 and operations without inventing a second stop system.

### G-06 — Define evaluation independence and exception authority

**Medium · Governance-control improvement · Confidence: High**

**Evidence:** `docs\14-evaluation-and-governance.md:36,54–59,75–85`; `templates\README.md:3,8,16–17`.

**Why/scenario:** Existing runtime self-approval prohibitions and code review do not decide who can curate holdouts, change targets and approve quality regressions. Interested authors could relax their own acceptance evidence before periodic oversight.

**Writing action:** Add risk-proportionate responsibilities for authoring, holdout custody, assessment, threshold change, residual-risk acceptance, deployment, stop and reinstatement. Higher-risk changes need independent assessment/approval; distinguish business benefit from safety/security authority. Govern scoring, targets and waivers. Exceptions need scope, rationale, compensating controls, expiry and retest.

**Acceptance:** Disallowed role combinations are explicit. A high-tier author cannot be sole evaluation/exception approver; threshold relaxation is a controlled change. Exceptions expire and cannot waive G-01. The sample demonstrates metadata, not a large committee. T-14 separately covers technical signing/deployment privileges.

### G-07 — Record applicability, risks and legal roles

**Medium · Governance specification gap · Confidence: High**

**Evidence:** `docs\14-evaluation-and-governance.md:75–87,89–102`; `templates\README.md:7,15–17`. **Sources:** L29, L30.

**Why/scenario:** The disclaimer appropriately limits legal conclusions, but a controls table does not document applicability. Human approval, local hosting or use of a vendor model does not settle provider/deployer or controller/processor role, legal risk or national/sector scope. R0–R3 is not AI Act classification.

**Writing action:** Add an owner-reviewed record of intended purpose, affected parties, foreseeable misuse/hazards, severity/residual risk, jurisdictions/sectors, applicable instruments/versions/dates, organizational roles, required evidence and reassessment triggers. Distinguish capability right, data class, operational risk and legal classification. Prompt qualified AI Act, GDPR/DPIA and NIS2 assessment without universal conclusions.

**Acceptance:** Governance completion requires a reviewed record, including justified not-applicable decisions. Purpose/provider changes recheck it. Hello-world demonstrates the fields without asserting sector-specific compliance. Reference controls are contributions, not exhaustive conformity evidence.

### G-08 — Test meaningful human oversight without requiring a UI

**Medium · Human-factors improvement · Confidence: High**

**Evidence:** `docs\14-evaluation-and-governance.md:50,65–71,75–83,96`; `docs\15-implementation-plan.md:11,116–137`; `templates\README.md:15`; `samples\hello-world\README.md:13–15`. **Source:** L29.

**Why/scenario:** Fast/slow approval signals do not prove comprehension. An API-conforming client can hide uncertainty or stale warnings, overload people, or be inaccessible, leaving nominal approval rather than effective oversight.

**Writing action:** Define adopter integration/rehearsal criteria for competence/training/authority, evidence and AI-versus-computed-fact comprehension, uncertainty/rejected alternatives, accessible status/warnings, review time/workload, escalation/backup and safe stop/manual continuation. Connect criteria to API fields. Accessibility and legal obligations depend on deployment; do not require a reference UI or employee-performance surveillance.

**Acceptance:** Intended users recognize unsupported proposals, expired/superseded hand-offs, unavailable evidence and stop conditions and take permitted actions with chosen language/accessibility accommodations. Rehearsal records comprehension/errors and safe interventions, not only speed or approval rate.

### G-09 — Define AI-quality incidents and their evidence package

**Medium · Incident/governance specification gap · Confidence: High**

**Evidence:** `docs\14-evaluation-and-governance.md:61–69,81–87,96–101`; `docs\15-implementation-plan.md:76,140–162`. **Sources:** L29, L30.

**Why/scenario:** A harmful recommendation or near miss can occur without a security alert or ledger failure. Existing security response, holds and switches do not name business/safety ownership, affected-release scoping, notification assessment or requalification for that event.

**Writing action:** Link detection, triage, containment, affected decisions/releases, manual continuation, preservation/hold, root-cause analysis, corrective cases and approved reinstatement. Add release manifests, evaluation/scoring evidence, applicability records, oversight qualification, exceptions and incidents to the records inventory with custodian/access/location/retention/export rules. Use existing stores/holds; legal notification clocks depend on role/event/jurisdiction.

**Acceptance:** A synthetic nonsecurity near miss has owner, severity, scope and containment decision. Its exact acceptance evidence survives; reinstatement requires verified correction/evaluation, not just endpoint health. Applicability determines notification obligations. T-08 owns deletion/restore mechanics and T-09 proof completeness.

### G-10 — Treat linkable identifiers as personal data

**Medium · Narrow privacy-wording contradiction · Confidence: High**

**Evidence:** `docs\14-evaluation-and-governance.md:97`; countervailing correct detail at `docs\06-decision-log-and-observability.md:40,80–82,164–167`; related `docs\09-security.md:66–73`. **Source:** L30.

**Why/scenario:** The summary says roles/references are used instead of personal data, although directory IDs are resolvable to individuals and the records chapter explicitly recognizes them as personal data. A summary reader can wrongly exclude these records from privacy inventory.

**Writing action:** Say minimized role/person identifiers and references, governed as personal data when linkable. Cross-link chapter 6. Aggregation is not automatically anonymization; choose small-cohort suppression/size rules where appropriate. Preserve justified accountability, rather than indiscriminate anonymization/deletion.

**Acceptance:** Summary, records inventory and applicability examples consistently classify linkable IDs. No claim suggests roles/references or small aggregate groups alone remove data-protection scope. Do not portray the overall architecture as lacking personal-data controls.

### G-11 — Put baseline and evaluator delivery before agent acceptance

**Medium · Planning specification gap · Confidence: High**

**Evidence:** `docs\15-implementation-plan.md:100,140–162`; `samples\hello-world\README.md:5–15`; `tests\README.md:5–10`.

**Why/scenario:** The architecture requires rules-only first, but milestones do not explicitly deliver that workflow, frozen fixtures, evaluation-runner/report or passing gate. Component completion could demonstrate an agent happy path without its promised comparator/fallback.

**Writing action:** Add a deterministic prerequisite deliverable: sample records/candidates, golden hello-limits, deterministic explanation/proposal and expected outcomes. Assign evaluator, tiny versioned corpus, report and gate to named milestones. Make first agent acceptance compare against the frozen baseline and demonstrate model-unavailable behavior. Define entry/exit criteria.

**Acceptance:** Milestones explicitly deliver baseline before agent acceptance and identify evaluation ownership/entry point. A deliberately failing report blocks acceptance; model disablement exercises rules-only/manual behavior. “No extra benefit on toy cases” is acceptable. M-01 separately defines extension wiring, not delivery order.

### G-12 — Bound the every-mechanism-once acceptance promise

**Medium · Reference-acceptance specification gap · Confidence: High**

**Evidence:** `docs\15-implementation-plan.md:3,9–15,89–102,104–151,155–162`; `templates\README.md:3,7–17`; `samples\hello-world\README.md:5–15`; `tests\README.md:3–10`.

**Why/scenario:** The single R0-to-R1 happy path does not demonstrate actions/unknown/cancel, outbound refusal, controlled drafting, fallback or lifecycle rejection/expiry. Existing security/evaluation tests cover several mechanisms but are not mapped to scope/milestone acceptance.

**Writing action:** Map mechanism, synthetic fixture, expected/forbidden result, tier, evidence and milestone. Reuse existing tests; explicitly defer mechanisms or narrow the promise. Include direct/indirect injection, unsupported/decoy evidence, mandatory stop, relevant one-fact twin and irrelevant paraphrase/order/language invariance. Template completion needs sample config, refusal/golden/contract hooks and approval metadata.

**Acceptance:** Every retained mechanism has an assertion/artifact or explicit deferral; M6 references this finite matrix. Distinguish deterministic enforcement, model behavior, Tier A and adopter checks. Replays retain no action/hand-off/production access. The reference matrix later in this report is a starting point, not a production suite.

## D — Diagram correctness, readability and maintainability

### D-01 — Move Microsoft Graph outside the regional/private boundary

**Medium · Cross-view boundary inconsistency · Confidence: High**

**Evidence:** `docs\images\azure-service-mapping.svg:93–99,145–148`; `tools\diagrams\azure_service_mapping.py:45–47,63`; `docs\08-azure-architecture.md:10,54,65–70`; `docs\03-logical-architecture.md:19`; comparison `tools\diagrams\cloud_zone_network.py:48–55`.

**Why/scenario:** Graph is enclosed by the Azure-region zone carrying private-endpoint/public-access-disabled claims. The network view correctly puts Graph/Entra in an external Microsoft 365/Internet band. The service map can imply a regional/private SaaS boundary that is not its intended topology.

**Writing action:** Move Graph/M365 outside the regional/VNet enclosure and show outbound HTTPS through egress control. Limit private-endpoint wording to applicable services, preserving the public Application Gateway exception and A-01's load-balancer distinction.

**Acceptance:** Both cloud views show the same external M365 dependency and outbound direction. Graph is not visually assigned private-endpoint or regional placement by enclosure. Update SVG and generator together only in a later authorized pass.

### D-02 — Draw the quorum witness in an independent failure domain

**Medium · Failure-domain contradiction · Confidence: High**

**Evidence:** `docs\images\local-zone-deployment.svg:99–114`; `tools\diagrams\local_zone_deployment.py:46–51`; related `docs\08-azure-architecture.md:74–85`, `docs\13-deployment-and-operations.md:67–72`.

**Why/scenario:** The witness box is geometrically inside DC B while its label says third location. Copying the enclosure can collapse the intended independent witness into a site whose loss it should arbitrate. Combining DNS and witness also hides different placement/ownership requirements.

**Writing action:** Split witness from DNS, draw a third failure domain outside both sites, and connect it to the relevant quorum/replica control plane. State DNS placement independently and align A-12's adopted topology.

**Acceptance:** The two-site view visibly has three relevant failure domains; neither DC encloses the witness. Its relationship and DNS ownership are legible without relying on a contradictory small label.

### D-03 — Uncover Mermaid class relationships

**Medium · Rendering defect · Confidence: High in the tested renderer**

**Evidence:** `docs\10-api-reference.md:22–82`, particularly `:77,79`; related `docs\03-logical-architecture.md:114–118`.

**Why/scenario:** In Mermaid 11.12.2, the Decision-to-ProposalVersion edge passes behind opaque Run and appears to originate there; Decision-to-Handoff also intersects Action's corner. Path sampling found 41 interior samples behind Run with a two-screen-pixel margin. Correct source syntax does not make concealed ownership readable.

**Writing action:** Change direction/grouping/layout or split linked views so edges remain visible. Do not change genuine ownership/cardinality merely to achieve layout; P-04 independently corrects historical hand-off cardinality.

**Acceptance:** In the supported publication renderer, both edges trace continuously from Decision without unrelated-node interior intersections, at native and normal column width. GitHub's live renderer was not established by this review.

### D-04 — Design readable inline views, not downscaled posters

**Medium · Publication-readability defect · Confidence: High**

**Evidence:** `docs\11-extending-the-framework.md:25–39`; `docs\13-deployment-and-operations.md:7–23`; `docs\03-logical-architecture.md:127–160`; `docs\15-implementation-plan.md:106–138`; `docs\05-decision-and-action-protocol.md:25–68`; `docs\images\building-blocks.svg:1,8–12` and body/badges; `tools\diagrams\building_blocks.py:3,54–58`; `tools\diagrams\dlib.py:100–125`.

**Why/scenario:** At a 900px column, the widest flows/sequences render nominal 16px labels near 4.6–4.8px; decision states near 5.8px. Fixed 1400–1600px SVGs reduce body text to about 5.6–6.8px. Native bounds are clean, but inline gates/actors become impractical to read.

**Writing action:** Use vertical/staged overviews, split sequences by phase, separate overview/detail and provide discoverable full-size companions. Apply across chapter 3/4/6/7/8/12 embeds and the inventoried wide Mermaid views.

**Acceptance:** At 900px/100% zoom, essential labels aim for approximately 12px or readable linked detail without extreme zoom. **12px is a design target, not a universal WCAG rule.** Retest on the actual host without overflowing the page.

### D-05 — Include cloud evidence and transition-report paths

**Medium · Records-view completeness defect · Confidence: High**

**Evidence:** `docs\images\decision-log-flows.svg:13,29–31,50–53,95–106`; `tools\diagrams\decision_log_flows.py:6,14,28,54–62`; `docs\06-decision-log-and-observability.md:18–26`; `docs\07-zone-exchange.md:104–115`.

**Why/scenario:** Explicit cloud services appear only in the telemetry band. Cloud exchange evidence/archive and transition-report transport are absent, while an absolute subtitle implies all content stays local. Chapter 6 already retains cloud screening/extraction evidence and partner originals in cloud stores.

**Writing action:** Add cloud exchange/evidence/archive ownership and retention, approved report route through relay/queues, locally initiated receive and local audit append. Qualify the subtitle to protected local content or zone-owned stores. Do not imply arbitrary cloud evidence replication.

**Acceptance:** A reader distinguishes cloud evidence retention, transition reports, local audit and both telemetry paths; Azure Monitor is not mistaken for the report transport. Align T-02/T-06/T-18 and update generator/output together.

### D-06 — Separate resource lifetime from network boundaries

**Low · Diagram ambiguity · Confidence: High depiction; Medium likely interpretation**

**Evidence:** `docs\images\test-environment.svg:43–57,76–82,99–100`; `tools\diagrams\test_environment.py:23–44`; `docs\12-test-environment.md:59–63,76–79,84–94`.

**Why/scenario:** Peering/VPN appears to terminate at a resource-group box, while cloud test workloads lack a shown network/Service Bus path. Resource groups express lifetime/ownership, not network isolation; the cloud-to-site negative-test source is unclear. NSG denial is already explicitly mentioned.

**Writing action:** Distinguish RG annotations from VNets/subnets; show both test networks, shared private endpoints and the denied attempt at the site NSG. Label initiated application connections or acknowledge bidirectional peering. Alternatively identify the diagram as inventory and link a network view.

**Acceptance:** Both ends and enforcing boundary of the negative test are visible. Neither RG nor peering implies one-way security. Preserve the supported AzurePlatformIMDS qualification; this is not an NSG product-impossibility finding.

### D-07 — Route connectors away from enclosure titles

**Low · Visual-overlap defect · Confidence: High**

**Evidence:** `docs\images\azure-service-mapping.svg:152,172`; `tools\diagrams\azure_service_mapping.py:68,80`; `docs\images\decision-log-flows.svg:81,103`; `tools\diagrams\decision_log_flows.py:49,60`.

**Why/scenario:** User ingress at x=159/y=900–840 crosses the operator title baseline y=882. Telemetry at x=169/y=576–676 crosses its band title at y=646. Lines are painted after text, so clean text/text bounds do not detect the visible overprint.

**Writing action:** Reroute through whitespace or a deliberate labelled boundary port while preserving endpoints/directions. Align chapter 8 and chapter 6 embeds.

**Acceptance:** No stroke/arrowhead intersects either title's glyph bounds, with visible clearance. Re-render actual browser SVGs; a separate Pillow preview is not sufficient proof.

### D-08 — Make diagram regeneration reproducible and nonwriting

**Low · Maintainability improvement · Confidence: High observed drift; cause unresolved**

**Evidence:** `tools\diagrams\README.md:7–12`; `tools\diagrams\dlib.py:15–34,36–49,132–146,237–243`; `tools\diagrams\build.py:13–16`; examples `docs\images\planes.svg:48–59`, `docs\images\architecture-overview.svg:68–70`.

**Why/scenario:** All ten copied generators ran, but none reproduced byte-identical output. Wording/text counts matched; geometry and wrapping differed. The planes label width changed 168.3→166.0 and architecture wrapping moved words. Font/Pillow/shaping versions are unpinned; unavailable RAQM is a possible contributor, not a proven cause. Imports write committed targets.

**Writing action:** Document canonical font files/version, measurement environment/shaping engine and newline policy. Specify output-directory/check-only behavior and optional bounds/connector checks; this report does not authorize implementing them.

**Acceptance:** Canonical generation reproduces all ten SVGs byte-for-byte after declared newline normalization; any supported cross-environment tolerance is documented separately. Nonwriting check exits nonzero on drift and diagnoses missing dependencies before partial rewrite. Do not infer stale semantic source from metric drift alone.

### D-09 — Correct the accessible bounded-agent description

**Low · Accessibility-content contradiction · Confidence: High**

**Evidence:** `docs\images\bounded-agent-anatomy.svg:3`; `tools\diagrams\bounded_agent_anatomy.py:3–4`; `docs\04-agent-and-rules-framework.md:35,86–94,259`.

**Why/scenario:** The description reverses tool-call proposal ownership and attributes ranking to workflow, while visible boxes correctly assign model proposals and rules-service evaluation/ranking. Readers using the description receive a different architecture.

**Writing action:** Match model-proposed tools/arguments, workflow execution through gateway, rules-service evaluation/ranking and workflow validation/submission. Preserve separation rather than merely rephrasing the error.

**Acceptance:** SVG description, visible flow and prose agree component by component. Validate the directly opened SVG's accessible description in the eventual accessibility review.

### D-10 — Name and describe every Mermaid figure

**Low · Accessibility improvement · Confidence: High**

**Evidence:** All 12 Mermaid fences in the coverage table; examples `docs\03-logical-architecture.md:93–107,127–160` and `docs\13-deployment-and-operations.md:7–23`. **Source:** L31.

**Why/scenario:** None has `accTitle`/`accDescr`; all tested generated roots lack ARIA title/description associations. Nearby headings and raw node text do not programmatically provide a figure-level explanation, although adjacent prose mitigates the omission.

**Writing action:** Add accurate accessible titles/descriptions and nearby text equivalents for important relationships/branch meanings. Keep them synchronized with protocol changes.

**Acceptance:** The supported renderer emits unique titles/descriptions with valid associations; a subsequent screen-reader navigation check can identify each purpose and find a textual equivalent. This review did not perform screen-reader or live GitHub accessibility testing.

### D-11 — Raise two palette pairs above normal-text contrast

**Low · Accessibility contrast defect · Confidence: High**

**Evidence:** `tools\diagrams\dlib.py:58,62`; `docs\images\azure-service-mapping.svg:100–101`; `tools\diagrams\azure_service_mapping.py:48`; `docs\images\architecture-overview.svg:32–33`; `tools\diagrams\architecture_overview.py:17`. **Source:** L31.

**Why/scenario:** Teal `#0E7C86` on `#E4F4F5` measures 4.371:1; amber `#B4540A` on `#FDF0E3` measures 4.450:1. The relevant 11.5–14px bold labels are not large text; normal-text criterion is 4.5:1. Other sampled combinations passed.

**Writing action:** Slightly darken text/lighten fill with margin; preserve words so meaning remains non-color-only. Update the shared palette and regenerated figures, not isolated outputs.

**Acceptance:** Every normal-sized label meets at least 4.5:1 against its actual fill, checking all shared combinations. Unlike D-04's suggested size target, this is the normal-text accessibility contrast criterion.

## M — Foundation and reuse

### M-01 — Make workflow and candidate-provider wiring first-class

**Medium · Extension-contract specification gap · Confidence: High**

**Evidence:** `docs\11-extending-the-framework.md:7–19,25–41`; `docs\03-logical-architecture.md:176–191`; `docs\04-agent-and-rules-framework.md:269–284,344–348`; `docs\15-implementation-plan.md:73–85,91–100`.

**Why/scenario:** An adopter can implement every listed extension yet still lack a normative binding from typed trigger to graph, deterministic candidate query, decision type, fallback and checkpoint/version behavior. It risks editing the sample host or embedding domain logic in framework code.

**Writing action:** Add workflow/candidate-provider extension entries or explicitly show how existing configuration represents them. Define typed inputs/outputs, registration/selection, pinned versions for in-flight runs, baseline substitution and required tests. Give one domain-neutral wiring example and intentional adapter boundary; no visual workflow engine is required.

**Acceptance:** A new trigger traces through validation, deterministic candidates/rules, optional agent and decision registration using only documented contracts. Upgrades either resume pinned old checkpoints or invalidate them explicitly. Align config/templates/workflow-host; G-11 separately orders delivery.

### M-03 — Obtain owner-approved reuse terms

**Low · Reuse-readiness improvement · Confidence: High**

**Evidence:** Baseline tracked inventory contains no LICENSE/NOTICE; `README.md:18–25` offers guidance/planned reusable implementation without licensing terms; `docs\11-extending-the-framework.md:3` describes copy/adapt templates. **Source:** L32.

**Why/scenario:** Public repository access does not itself grant permission to adapt or redistribute guidance, diagrams or future code. Adopters cannot infer the intended rights.

**Writing action:** Ask the repository owner to select/approve licensing scope for code, documentation and diagram assets and identify third-party notices. **An AI writer must not choose or add a license autonomously.**

**Acceptance:** README points to owner-approved terms covering, or deliberately distinguishing, implementation, documentation and generated diagrams. This report grants no reuse rights.

### Optional, unscored scope-positioning advice

The introduction already supplies applicability, assumptions, exclusions and legal caveats (`README.md:3,9–16`; `docs\01-introduction.md:18–24,56–65,95–104`). A compact adoption/non-adoption summary could make it quicker to recognize that cloud-only copilots, real-time safety systems, autonomous binding transactions and model training are outside this reference. Two-zone placement and manual system-of-record commit are deliberate pattern choices, **not universal statutory requirements**. Preserve this scope rather than broadening the framework. This is optional clarity advice, not an additional scored finding.

## Coverage inventory and verification limits

The baseline contains **83 tracked/non-`.git` files: 60 Markdown, 12 Python, 10 SVG and `.gitignore`**. All existing files remained unchanged before report creation; the review's diagram comparison also recorded byte-for-byte preservation of all 83. This report is the only authorized repository addition. All Markdown was read completely, not just the sections producing findings.

### Chapters and ADRs

The following are all 15 numbered chapters and all 15 ADRs; paths are under `docs\` and `docs\adr\`, respectively.

| Chapter file | ADR file |
|---|---|
| `01-introduction.md` | `ADR-0001-two-hosting-zones.md` |
| `02-principles-and-decisions.md` | `ADR-0002-local-zone-initiates.md` |
| `03-logical-architecture.md` | `ADR-0003-one-application-model.md` |
| `04-agent-and-rules-framework.md` | `ADR-0004-agents-inside-workflows.md` |
| `05-decision-and-action-protocol.md` | `ADR-0005-deterministic-core-first.md` |
| `06-decision-log-and-observability.md` | `ADR-0006-people-commit.md` |
| `07-zone-exchange.md` | `ADR-0007-non-binding-actions.md` |
| `08-azure-architecture.md` | `ADR-0008-version-bound-approvals.md` |
| `09-security.md` | `ADR-0009-decision-log.md` |
| `10-api-reference.md` | `ADR-0010-one-sql-engine.md` |
| `11-extending-the-framework.md` | `ADR-0011-openai-compatible-models.md` |
| `12-test-environment.md` | `ADR-0012-release-contract.md` |
| `13-deployment-and-operations.md` | `ADR-0013-local-workload-identity.md` |
| `14-evaluation-and-governance.md` | `ADR-0014-gitops-signed-images.md` |
| `15-implementation-plan.md` | `ADR-0015-tiered-test-environment.md` |

The remaining 30 Markdown files were also covered:

- Navigation/foundation (5): `README.md`, `docs\README.md`, `docs\adr\README.md`, `docs\glossary.md`, `docs\references.md`.
- Configuration/contracts/delivery (3): `config\README.md`, `contracts\README.md`, `deploy\README.md`.
- Infrastructure (5): `infra\README.md`, `infra\platform\README.md`, `infra\local-zone\README.md`, `infra\cloud-zone\README.md`, `infra\test-site\README.md`.
- Framework/service directories (12): `src\framework\README.md`, `src\services\README.md`, and `src\services\{action-executor,boundary-gateway,connector-host,decision-service,evaluation-runner,exchange-relay,notification-service,partner-exchange,tool-gateway,workflow-host}\README.md` (each of the ten named service files).
- Sample/tooling/templates (5): `samples\hello-world\README.md`, `scripts\README.md`, `templates\README.md`, `tests\README.md`, `tools\diagrams\README.md`.

These placeholder READMEs describe planned interfaces and responsibilities; their implementation absence was not counted as a defect.

### Every SVG and its generator

All ten SVGs were source-reviewed and visually inspected at native size in **Microsoft Edge 158.0.4370.45**. Every file is well-formed and self-contained with title/description/valid ARIA, no duplicate IDs, missing markers, scripts or external resources. Browser-measured visible text stays inside each image and has no text/text overlap. That does **not** exclude D-07's line/title collisions or D-04's downscaling.

In this table, SVG paths are under `docs\images\`; generator paths are under `tools\diagrams\`. Each row identifies both exact filenames.

| SVG; native dimensions; text count | Generator; complete range | Examined content and result |
|---|---|---|
| `architecture-overview.svg`; 1600×930; 111 | `architecture_overview.py:1–94` | Zones, people/SoR, read-back, nonbinding actions, local initiator and management; native layout clean; D-04/D-11. Read-request arrow is not a reversed-data finding. |
| `azure-service-mapping.svg`; 1600×1000; 102 | `azure_service_mapping.py:1–83` | Service placement, ingress/APIM, exchange, partners and private/public boundaries; D-01/D-07, plus scaling/contrast. |
| `bounded-agent-anatomy.svg`; 1500×900; 67 | `bounded_agent_anatomy.py:1–97` | Eight workflow steps, gateway/token/budget, rules, separate R3 executor; native clean; D-09 description, D-04/D-11. |
| `building-blocks.svg`; 1500×860; 98 | `building_blocks.py:1–77` | Six layers, local/cloud/both badges and cross-cutting controls; clean alignment, severe D-04. A taxonomy need not contain execution arrows. |
| `cloud-zone-network.svg`; 1500×830; 61 | `cloud_zone_network.py:1–62` | Hub/spokes, private services, local access, WAF/firewall and external Graph/Entra; native clean, D-04; useful D-01 comparison. |
| `decision-log-flows.svg`; 1500×860; 54 | `decision_log_flows.py:1–64` | Producers, audit/evidence/state, inbox/outbox, digest, retention and telemetry; D-05 cloud path, D-07 title collision, D-04. |
| `local-zone-deployment.svg`; 1500×900; 77 | `local_zone_deployment.py:1–63` | Sites/pools, SQL/HSM, fallback, preproduction, PKI/registry/backup/GitOps; D-02 failure domain, D-04. |
| `planes.svg`; 1400×640; 29 | `planes.py:1–30` | Application, administration, telemetry and software-supply flows; native clean, D-04/D-11. Inward command content over locally initiated sessions is correctly distinguished. |
| `test-environment.svg`; 1500×860; 65 | `test_environment.py:1–62` | Ephemeral/persistent grouping, site components, connectivity and six test outcomes; D-06 boundary abstraction, D-04. |
| `zone-exchange.svg`; 1500×820; 76 | `zone_exchange.py:1–86` | Validation, release, refusal, outbox/inbox, queues/relay and commit-before-Complete; native clean, D-04/D-11. Arrowheads stop at namespace, not a wrongly selected queue. |

`tools\diagrams\dlib.py:1–244`, `tools\diagrams\build.py:1–16` and their README were fully examined. All **12 Python files passed AST syntax parsing**, and copied versions of all ten generators executed. Repository generators were not run against committed output: imports write files. The isolated regeneration used Python 3.12.10, Pillow 12.2.0 and Liberation Sans 2.1.5. All ten outputs retained normalized wording/text counts but differed in metrics/wrapping; no specific root cause was proved. Pillow previews are a different renderer and not substitutes for actual SVG inspection.

### Every Mermaid fence

All 12 fences were source-reviewed, parsed, rendered and visually inspected using **Mermaid 11.12.2** locally. All passed syntax/rendering; all lack figure-level accessible title/description associations (D-10). Dimensions below are rounded natural viewBox units, not guaranteed displayed pixels.

| # | Exact baseline fence | Type; natural layout | Visual/semantic coverage |
|---:|---|---|---|
| 0 | `docs\01-introduction.md:67–82` | flowchart TD; 1207×1916 | Decision branches visible; tall but comparatively legible. |
| 1 | `docs\03-logical-architecture.md:93–107` | ER; 699×1580 | Relations/crow's feet visible; source's separate audit/evidence pair faithfully rendered; hand-off semantics P-04. |
| 2 | `docs\03-logical-architecture.md:127–160` | sequence; 3139×1127 | Eleven actors, 19 messages; no clipping; severe D-04; overview transaction wording T-18. |
| 3 | `docs\04-agent-and-rules-framework.md:41–82` | sequence; 1986×1529 | Seven actors, 27 messages, loop/optional frames; wide D-04; second-round evaluation P-18. |
| 4 | `docs\05-decision-and-action-protocol.md:25–68` | state LR; 2463×651 | States render, dense return/bypass edges; D-04; lifecycle findings P-04–P-07. |
| 5 | `docs\05-decision-and-action-protocol.md:96–121` | sequence; 1884×978 | Five actors, 13 messages, three alternatives; no native clipping; D-04; read-back P-08. |
| 6 | `docs\05-decision-and-action-protocol.md:165–195` | state LR; 1758×457 | Status-query loops/arrows visible; dense D-04; action intent P-01/P-02. |
| 7 | `docs\06-decision-log-and-observability.md:173–214` | ER; 675×972 | Four entities and labelled relations readable; eight empty zero-area placeholders are not clipped content; digest-prefix precision T-09. |
| 8 | `docs\10-api-reference.md:22–82` | class; 618×982 | Nine classes/multiplicities; D-03 occlusion; independent historical-cardinality P-04. |
| 9 | `docs\11-extending-the-framework.md:25–39` | flowchart LR; 2978×228 | Branch/feedback edges render; severe D-04. |
| 10 | `docs\13-deployment-and-operations.md:7–23` | flowchart LR; 3153×234 | Both deployment branches/gates render; severe D-04. |
| 11 | `docs\15-implementation-plan.md:106–138` | sequence; 3099×1053 | Eleven actors, 18 messages; severe D-04; scope-to-test mapping G-12. |

### Link health is not product validation

All **194 local Markdown targets** and **47 local fragments** resolved. Of **109 unique external URLs** in the references chapter, HEAD returned 105×200, one 202, one 400, one 403 and one 404. Follow-up GET recovered the TechCommunity 400 and Microsoft-blog 403 articles. MCR's 404 yielded a JavaScript application shell; actual product rendering was not established. EUR-Lex's 202 supplied no readable body. These are **not confirmed broken-link findings**. RFC 8785 redirected to its information page. HTTP reachability alone does not verify capability, support, legal effect or current pricing.

## Primary-source evidence ledger

**Access date: 2026-11-30 for the retrieved primary sources below.** The ledger records what the cited content established, not a tenant/runtime test. L31 explicitly separates local measured evidence from reference-only accessibility specifications. Product claims must be rechecked at adoption; no full source article is reproduced.

### L01 — Server-sent events

<https://html.spec.whatwg.org/multipage/server-sent-events.html> — EventSource initialization exposes credentials mode, not arbitrary authorization headers; SSE uses `text/event-stream` and Last-Event-ID reconnect behavior. It does not provide the application's retention/resync guarantee. Supports P-15.

### L02 — HTTP preconditions

<https://www.rfc-editor.org/rfc/rfc9110.html#section-13.2.2> — Failed If-Match normally requires 412, subject to the already-succeeded state-changing request exception in §13.1.1. Supports P-14/P-16.

### L03 — Client retries and structured outputs

<https://github.com/openai/openai-python#retries> and <https://github.com/openai/openai-python#timeouts> — SDK defaults include two automatic retries, including timeouts; `max_retries=0` disables them. <https://learn.microsoft.com/en-us/azure/foundry/openai/how-to/structured-outputs> — supported output/schema behavior, refusals and parallel-function-call incompatibility require a client profile. Supports P-17; no claim about defaults in nonexistent repository code.

### L04 — Service Bus transport semantics

<https://learn.microsoft.com/en-us/azure/service-bus-messaging/message-expiration> — expiration derives from enqueue time plus TTL; locked delivery is not stopped by expiry; expiry-to-DLQ is optional.

<https://learn.microsoft.com/en-us/azure/service-bus-messaging/service-bus-dead-letter-queues> — DLQ ignores TTL and has no automatic cleanup; delivery count rises on abandoned/expired locks.

<https://learn.microsoft.com/en-us/azure/service-bus-messaging/message-sessions> — session locks apply within a queue/subscription; DLQ re-enqueue loses original order.

<https://learn.microsoft.com/en-us/azure/service-bus-messaging/message-transfers-locks-settlement> — Complete removes the broker message; maximum individual lock duration is five minutes.

<https://learn.microsoft.com/en-us/azure/service-bus-messaging/duplicate-detection> — duplicates can be accepted then discarded based on MessageId without payload comparison; window is 20 seconds to seven days, default ten minutes, with partitioning-specific scope.

<https://learn.microsoft.com/en-us/azure/service-bus-messaging/service-bus-transactions> — downstream SQL/service operations do not automatically enlist. Supports T-03–T-05/T-18 and the correct local transaction foundation.

### L05 — CloudEvents identity and metadata

<https://raw.githubusercontent.com/cloudevents/spec/v1.0.2/cloudevents/spec.md> — uniqueness is source+ID; sensitive context attributes are discouraged and intermediaries may log them; protocol security is relevant. The envelope does not itself authenticate business authority or require every message to be signed. Supports T-02/T-05.

### L06 — SQL ledger, digest and compatibility

<https://learn.microsoft.com/en-us/sql/relational-databases/security/ledger/ledger-overview?view=sql-server-ver17> — ledger provides tamper evidence, not truth of authorized inserts. A ledger-enabled database permits only ledger tables; the proposed mixed store needs an ordinary database with selected ledger tables.

<https://learn.microsoft.com/en-us/sql/relational-databases/security/ledger/ledger-digest-management?view=sql-server-ver17> — digest integrity must be outside high-privilege database control; manual digest generation permits local WORM; automatic SQL Server storage targets Azure Storage; restore introduces database incarnations.

<https://learn.microsoft.com/en-us/sql/relational-databases/security/ledger/ledger-limits?view=sql-server-ver17> — old ledger history cannot be selectively deleted/truncated or partition-switched; VECTOR/FTS are not supported in ledger tables; normal-to-ledger conversion and schema operations have limits. Supports T-07–T-09, A-11/A-14; do not recommend unsupported deletion workarounds.

### L07 — Qualified log minimum

<https://ai-act-service-desk.ec.europa.eu/en/ai-act/article-26> — Article 26(6) applies to deployers of high-risk systems, automatically generated logs under their control, an appropriate period of at least six months, and other-law exceptions including data protection. Confirms the existing qualified wording, not universal prompt retention. See L29 for legal-version caveats.

### L08 — OpenTelemetry data surfaces

<https://opentelemetry.io/docs/specs/otel/logs/data-model/> — Body, Resource, InstrumentationScope, Attributes and EventName are distinct fields; Body can contain free-form/structured content. Establishes why attribute-name filtering alone is insufficient (T-10); trace/baggage/metric coverage is the recommended complete contract.

### L09 — Kubernetes bound-token validation

<https://kubernetes.io/docs/reference/access-authn-authz/service-accounts-admin/> — offline JWT checks do not prove bound objects still exist; TokenReview is required when current bound claims must be established. Supports custom-service T-11, not replacement of Foundry's native authorization.

### L10 — Application Gateway mTLS

<https://learn.microsoft.com/en-us/azure/application-gateway/mutual-authentication-overview> — strict mode requires valid client certificates; passthrough can continue with missing/invalid certificates; CA trust is not inherently business-partner identity.

<https://learn.microsoft.com/en-us/azure/application-gateway/rewrite-http-headers-url> — client certificate/verification rewrite variables exist with mode-specific values. Supports T-12 composition while preserving the already documented token-client/certificate match.

### L11 — APIM token validation

<https://learn.microsoft.com/en-us/azure/api-management/validate-azure-ad-token-policy> — accepted clients, audiences and required claims are explicit policy controls. Authentication does not inherently select an authorized SQL business partition. Supports T-12.

### L12 — Administrative audit sources

<https://learn.microsoft.com/en-us/azure/azure-monitor/fundamentals/activity-log> — Activity Log is primarily control-plane operations, does not typically record reads and is not an authentication/authorization audit log; pre-operation ARM rejects can be absent.

<https://kubernetes.io/docs/tasks/debug/debug-cluster/audit/> — Kubernetes audit has separate metadata and request/response-body levels. Supports T-13 coverage and content-filter distinctions.

### L13 — Kubernetes privilege implications

<https://kubernetes.io/docs/concepts/security/rbac-good-practices/> — workload creation can expose namespace secrets and service-account privileges; serviceaccounts/token permission can mint tokens. Supports T-14's management/deployment authority matrix.

### L14 — Container Apps ingress, DNS and egress

<https://learn.microsoft.com/en-us/azure/container-apps/networking> and <https://learn.microsoft.com/en-us/azure/container-apps/ingress-overview> — workload-profiles networking/UDRs are supported; internal environment differs from internal app ingress, the latter returning 404 through the internal load balancer.

<https://learn.microsoft.com/en-us/azure/container-apps/private-endpoints-with-dns> — internal environment default-domain DNS points at its static IP; Private Link is a distinct option/cost.

<https://learn.microsoft.com/en-us/azure/container-apps/use-azure-firewall> — required platform egress includes MCR/data, AKS package and mirror endpoints, not just Graph/Entra. Supports A-01–A-03.

### L15 — Private DNS and ACR delivery

<https://learn.microsoft.com/en-us/azure/private-link/private-endpoint-dns-integration> — conditional forwarding uses recommended public service zones, not only privatelink zones.

<https://learn.microsoft.com/en-us/azure/container-registry/container-registry-private-endpoints> — private ACR requires Premium; Azure DevOps-managed agents lack this private-endpoint path, while self-hosted agents need network line of sight. Login and data endpoints need resolution. Other CI private-network offerings must be individually qualified. Supports A-02/A-04.

### L16 — Gateway routing and APIM mode distinctions

<https://learn.microsoft.com/en-us/azure/application-gateway/configuration-infrastructure> — traditional v2 guidance restricts forced tunneling through a virtual appliance.

<https://learn.microsoft.com/en-us/azure/application-gateway/application-gateway-private-deployment> — GA Network Isolation permits default-route override and can retain public inbound frontend.

<https://learn.microsoft.com/en-us/azure/api-management/virtual-network-concepts> and <https://learn.microsoft.com/en-us/azure/api-management/integrate-vnet-outbound> — Standard v2 combines inbound private endpoint with outbound VNet integration; subnet/region/subscription requirements apply; Premium v2 injection differs.

<https://learn.microsoft.com/en-us/azure/api-management/private-endpoint> — inbound Private Link covers the gateway, not every management/developer endpoint.

<https://learn.microsoft.com/en-us/azure/api-management/v2-service-tiers-overview> — v2 tiers are GA but native multi-region and instance backup/restore are unavailable. Supports A-03/A-13/A-18, not a blanket topology rejection.

### L17 — Foundry Local status, authentication and serving

<https://techcommunity.microsoft.com/blog/azurearcblog/whats-new-with-sovereign-private-cloud-at-microsoft-ignite-2026/4573886> — Foundry Local GA on Azure Local; agent service/guardrails and connected-to-disconnected transition have separately preview status.

<https://learn.microsoft.com/en-us/azure/azure-sovereign-clouds/private/foundry-local/overview> — documented local/disconnected inference; optional portal/ARM integration has a preview API.

<https://learn.microsoft.com/en-us/azure/azure-sovereign-clouds/private/foundry-local/concept-authentication-authorization> — opt-in same-cluster inference SAT, `foundry-local` audience, TokenReview and SubjectAccessReview.

<https://learn.microsoft.com/en-us/azure/azure-sovereign-clouds/private/foundry-local/deploy-foundry-local-arc-extension> — Istio 1.29+, Gateway API 1.4+, Inference Extension 1.5+ and ordered 2609→2610 upgrade; optional portal control endpoint needs public FQDN/trust prerequisites.

<https://learn.microsoft.com/en-us/azure/azure-sovereign-clouds/private/foundry-local/reference-inference-api-endpoints-payload>, <https://learn.microsoft.com/en-us/azure/azure-sovereign-clouds/private/foundry-local/concept-inference-runtimes>, <https://learn.microsoft.com/en-us/azure/azure-sovereign-clouds/private/foundry-local/concept-requirements> and <https://learn.microsoft.com/en-us/azure/azure-sovereign-clouds/private/foundry-local/concept-bring-your-own-models> — runtime/model-dependent operations; distinct ONNX/vLLM asset IDs/formats; Foundry vLLM requires GPU; cert-manager/trust-manager and persistent model cache; standard Hugging Face layout for vLLM. Supports P-17/T-11/A-07/A-15/A-16.

### L18 — Azure Local and disconnected limits

<https://learn.microsoft.com/en-us/azure/azure-local/whats-new?view=azloc-2611> — November 2026 release 12.2611.1004.9 exists.

<https://learn.microsoft.com/en-us/azure/azure-sovereign-clouds/private/azure-local/azure-local-overview>, <https://learn.microsoft.com/en-us/azure/aks-hybrid-edge/local/hyperconverged/connectivity-modes> and <https://learn.microsoft.com/en-us/azure/azure-arc/kubernetes/faq> — respectively 30-consecutive-day Azure Local sync, up-to-30-day AKS semi-connected support with potentially destructive certificate-expiry recovery, and generic Arc renewal during days 46–90.

<https://learn.microsoft.com/en-us/azure/azure-local/manage/disconnected-operations-overview?view=azloc-2611>, <https://learn.microsoft.com/en-us/azure/azure-local/manage/disconnected-operations-identity?view=azloc-2611>, <https://learn.microsoft.com/en-us/azure/aks-hybrid-edge/local/disconnected-operations/overview> and <https://learn.microsoft.com/en-us/azure/azure-local/manage/disconnected-operations-policy?view=azloc-2611> — entitlement/support/Premier Solutions and dedicated management prerequisites; AD/AD FS, Universal groups/six-hour sync; listed AKS versions 1.33.4/1.33.5, no Entra/Arc Gateway there; supported policy subset. Supports A-06/A-08/A-09/A-16.

### L19 — GPU support boundaries

<https://learn.microsoft.com/en-us/azure/aks-hybrid-edge/local/hyperconverged/deploy-gpu-node-pool> — Linux pool support and specific L4/L40/L40S/RTX Pro 6000 SKU preview labels.

<https://learn.microsoft.com/en-us/azure/azure-local/manage/gpu-preparation?view=azloc-2610> — Arc VM, unmanaged VM and AKS DDA support differ; AKS GPU partitioning is not supported. Supports A-07/A-16 without rejecting all GPU serving.

### L20 — SQL service, vector, OS and edition differences

<https://learn.microsoft.com/en-us/sql/t-sql/data-types/vector-data-type?view=sql-server-ver17>, <https://learn.microsoft.com/en-us/sql/sql-server/sql-server-2025-release-notes?view=sql-server-ver17> and <https://learn.microsoft.com/en-us/sql/t-sql/functions/vector-search-transact-sql?view=sql-server-ver17> — SQL Server float32 vectors support 1,998 dimensions; SQL Server float16/ANN remain preview while specified Azure SQL variants have GA features. Do not transfer status between products/update policies.

<https://learn.microsoft.com/en-us/azure/azure-arc/data/managed-instance-features> — Arc MI lacks FTS/semantic search and EKM; retrieved matrix does not establish ledger/vector parity.

<https://learn.microsoft.com/en-us/sql/sql-server/editions-and-components-of-sql-server-2025?view=sql-server-ver17>, <https://learn.microsoft.com/en-us/sql/linux/install-upgrade/setup-full-text-search?view=sql-server-ver17> and <https://learn.microsoft.com/en-us/sql/relational-databases/security/encryption/extensible-key-management-ekm?view=sql-server-ver17> — Developer editions differ; Standard Basic AG limits apply; Linux FTS package/languages/document types/rebuild requirements matter; vendor EKM modules require qualification.

<https://www.microsoft.com/en-us/sql-server/blog/2026/09/28/sql-server-on-azure-local-is-now-generally-available/> — connected/disconnected GA, separate SQL licensing. <https://learn.microsoft.com/en-us/sql/sql-server/azure-arc/overview?view=sql-server-ver17> — management features do not by themselves specify universal patch orchestration. Supports A-10/A-11/A-16.

### L21 — SQL local and regional recovery

<https://learn.microsoft.com/en-us/sql/database-engine/availability-groups/windows/failover-and-failover-modes-always-on-availability-groups?view=sql-server-ver17> — lossless failover requires synchronous mode plus a healthy synchronized target; otherwise forced failover risk, client/server-level dependencies remain.

<https://learn.microsoft.com/en-us/azure/azure-sql/database/business-continuity-high-availability-disaster-recover-hadr-overview?view=azuresql> — geo-restore requires geo-redundant backup storage; preparation affects RTO. Supports A-12/A-13.

### L22 — NSG flows, IMDS and fault injection

<https://learn.microsoft.com/en-us/azure/virtual-network/network-security-groups-overview> — changed rules affect new connections, not existing flows.

<https://learn.microsoft.com/en-us/azure/chaos-studio/chaos-studio-fault-library> — retrieved library covers Experiments (classic); VM network faults have target/agent/tool and Linux outbound-only qualifications.

<https://learn.microsoft.com/en-us/azure/virtual-network/service-tags-overview> and <https://learn.microsoft.com/en-us/azure/virtual-machines/instance-metadata-service> — AzurePlatformIMDS can disable default IMDS; host-local 169.254.169.254 traffic does not negate that support. Supports A-05/A-06 and D-06's qualification.

### L23 — Arc/test-platform support and management networking

<https://learn.microsoft.com/en-us/azure/azure-arc/kubernetes/validation-program> and <https://learn.microsoft.com/en-us/azure/azure-arc/kubernetes/extensions-release> — K3s/extension validation and distribution/version caveats; Policy 1.21.0 needs Kubernetes 1.30+; Arc data services do not list K3s.

<https://learn.microsoft.com/en-us/azure/azure-arc/kubernetes/arc-gateway-simplify-networking>, <https://learn.microsoft.com/en-us/azure/azure-local/concepts/private-path-network-overview?view=azloc-2611>, <https://learn.microsoft.com/en-us/azure/firewall/explicit-proxy> and <https://learn.microsoft.com/en-us/azure/virtual-network/ip-services/default-outbound-access> — gateway/private path is not universal Private Link; explicit proxy and workload proxy differ; deterministic explicit outbound remains relevant.

<https://learn.microsoft.com/en-us/azure/azure-local/deploy/deployment-virtual?view=azloc-2611>, <https://learn.microsoft.com/en-us/azure/azure-local/manage/enable-nested-virtualization?view=azloc-2607> and <https://learn.microsoft.com/en-us/azure/virtual-machines/sizes/gpu-accelerated/nca100v4-series> — nested Azure Local is not production-supported; named NC A100 v4 has no nested virtualization, not proof about every GPU SKU.

<https://learn.microsoft.com/en-us/azure/aks-hybrid-edge/edge-essentials/aks-edge-system-requirements>, <https://learn.microsoft.com/en-us/azure/azure-arc/agents-tools-foundry-local/quickstart-edge-rag> and <https://learn.microsoft.com/en-us/azure/service-bus-messaging/overview-emulator> — alternative test modes have scope/support limits; emulator lacks Entra/VNet, AMQP WebSockets and restart persistence.

<https://jumpstart.azure.com/faq> and <https://jumpstart.azure.com/azure_jumpstart_localbox/getting_started> — maintenance banner verified; full current recipe not established. Supports A-06/A-09/A-10/A-16/A-18 and U1–U5.

### L24 — Cloud revisions, reliability and exchange DR

<https://learn.microsoft.com/en-us/azure/reliability/reliability-container-apps> — regional environment, creation-time zone-redundancy choice, recommended minimum two replicas plus application recovery responsibilities.

<https://learn.microsoft.com/en-us/azure/container-apps/revisions> and <https://learn.microsoft.com/en-us/azure/container-apps/managed-identity> — concurrent revisions, HTTP traffic splitting, app-scoped changes and identity changes do not equate to worker isolation.

<https://learn.microsoft.com/en-us/azure/service-bus-messaging/service-bus-geo-dr> — data geo-replication differs from metadata-only Geo-DR; messages/DLQ and entity RBAC do not magically follow metadata failover. Supports A-13/A-14.

### L25 — Flux, offline artifact delivery and stacks

<https://learn.microsoft.com/en-us/azure/azure-arc/kubernetes/conceptual-gitops-flux2> and <https://learn.microsoft.com/en-us/azure/azure-arc/kubernetes/gitops-flux2-parameters> — pull-based GitOps, OCI sources, N-2 extension support, limited pending sensitive-update lifetime and non-AKS charging after the first six subscription vCPUs; Azure exposes only a subset of upstream parameters.

<https://learn.microsoft.com/en-us/azure/azure-resource-manager/bicep/deployment-stacks> — actionOnUnmanage and deny-setting permissions determine deletion/detachment behavior.

<https://learn.microsoft.com/en-us/azure/container-apps/azure-arc-overview> — Arc Container Apps managed identities are unavailable in the retrieved limitation table. Supports A-14–A-18 and the rejected alternative's rationale.

### L26 — Identity previews, model/provider and product lifecycle

<https://learn.microsoft.com/en-us/azure/aks-hybrid-edge/local/hyperconverged/workload-identity>, <https://learn.microsoft.com/en-us/azure/azure-arc/kubernetes/workload-identity> and <https://learn.microsoft.com/en-us/azure/azure-arc/kubernetes/secret-store-extension> — AKS Local preview enablement is creation-only/non-disableable with changed token/key behavior; generic Arc differs; old Secrets Provider retirement is October 9, 2027.

<https://devblogs.microsoft.com/agent-framework/microsoft-agent-framework-version-1-0/> and <https://learn.microsoft.com/en-us/agent-framework/hosting/self-hosting/> — .NET/Python core 1.0 is production-ready; .NET self-hosting helpers are separately prerelease.

<https://learn.microsoft.com/en-us/azure/foundry/foundry-models/concepts/deployment-types>, <https://learn.microsoft.com/en-us/azure/foundry/responsible-ai/openai/data-privacy> and <https://learn.microsoft.com/en-us/azure/foundry/openai/concepts/model-retirement-schedule> — region/model/deployment processing boundaries, stateless versus optional persistent APIs, modified-abuse-monitoring approval and model retirement/replacement differ by profile.

<https://learn.microsoft.com/en-us/azure/ai-services/content-safety/overview> — Prompt Shields capability and Content Safety container retirement April 30, 2027.

<https://learn.microsoft.com/en-us/azure/defender-for-cloud/support-matrix-defender-for-containers>, <https://learn.microsoft.com/en-us/azure/sentinel/move-to-defender> and <https://learn.microsoft.com/en-us/azure/sentinel/data-connectors-reference> — Defender plan/Arc subfeature status differs; the connector-reference page corroborates Sentinel Azure-portal support ending after March 31, 2027, although the retrieved transition guide lacked that date. Supports A-16/A-18/G-05; do not generalize feature banners.

### L27 — Dated unit-price and persistent-cost evidence

The following USD Consumption Retail Prices API queries corroborated rounded estimates, excluding Spot/Low Priority rows:

- <https://prices.azure.com/api/retail/prices?$filter=armSkuName%20eq%20%27Standard_D8s_v6%27%20and%20armRegionName%20eq%20%27eastus%27%20and%20priceType%20eq%20%27Consumption%27> — Linux $0.403/hour.
- <https://prices.azure.com/api/retail/prices?$filter=armSkuName%20eq%20%27Standard_E32s_v6%27%20and%20armRegionName%20eq%20%27eastus%27%20and%20priceType%20eq%20%27Consumption%27> — Windows $3.589/hour.
- <https://prices.azure.com/api/retail/prices?$filter=armSkuName%20eq%20%27Standard_E32s_v6%27%20and%20armRegionName%20eq%20%27westeurope%27%20and%20priceType%20eq%20%27Consumption%27> — Windows $4.026/hour.
- <https://prices.azure.com/api/retail/prices?$filter=armSkuName%20eq%20%27Standard_NC4as_T4_v3%27%20and%20armRegionName%20eq%20%27eastus%27%20and%20priceType%20eq%20%27Consumption%27> — Linux $0.526/hour.
- <https://prices.azure.com/api/retail/prices?$filter=armSkuName%20eq%20%27Standard_NC24ads_A100_v4%27%20and%20armRegionName%20eq%20%27eastus%27%20and%20priceType%20eq%20%27Consumption%27> — Linux $3.673/hour.

<https://azure.microsoft.com/en-us/pricing/details/service-bus/> contains hourly-price and daily-maximum/billing explanations; the stated $22/day was not independently reconstructed as a dated SKU quote. <https://learn.microsoft.com/en-us/azure/service-bus-messaging/private-link-service> confirms Premium for private data access. L25 covers Arc GitOps charges. These are unit observations, not capacity or total-cost verification (A-17).

### L28 — Notifications and management dependencies

<https://learn.microsoft.com/en-us/graph/teams-send-activityfeednotifications> and <https://learn.microsoft.com/en-us/graph/api/userteamwork-sendactivitynotification?view=graph-rest-1.0> — installed Teams app/manifest linkage and application grants; per-user TeamsActivity.Send.User RSC or TeamsActivity.Send support the chosen activity-feed path.

<https://learn.microsoft.com/en-us/graph/api/chat-post-messages?view=graph-rest-1.0>, <https://learn.microsoft.com/en-us/graph/api/chatmessage-post?view=graph-rest-1.0> and <https://learn.microsoft.com/en-us/microsoftteams/platform/graph-api/rsc/resource-specific-consent> — ordinary chat posting and channel/RSC activity grants differ; migration application permissions do not justify arbitrary normal chat sends.

<https://learn.microsoft.com/en-us/graph/api/user-sendmail?view=graph-rest-1.0> and <https://learn.microsoft.com/en-us/exchange/permissions-exo/application-rbac> — app Mail.Send/scoping exist; 202 is not delivery completion.

<https://learn.microsoft.com/en-us/azure/azure-local/manage/azure-arc-vm-management-overview?view=azloc-2610>, <https://learn.microsoft.com/en-us/azure/azure-local/manage/get-remote-support?view=azloc-2610> and <https://learn.microsoft.com/en-us/azure/azure-monitor/fundamentals/private-link-security> — resource-bridge dependency, consented diagnostics/upload and AMPLS shared-DNS/DCE considerations. Supports A-18 and adoption preflight, not tenant grant verification.

### L29 — EU AI Act conditional design inputs

<https://ai-act-service-desk.ec.europa.eu/en/ai-act/article-6> — classification and documented assessments depend on specified conditions.

<https://ai-act-service-desk.ec.europa.eu/en/ai-act/article-25> — certain modifications/rebranding/purpose changes can shift provider responsibility.

<https://ai-act-service-desk.ec.europa.eu/en/ai-act/article-14> and <https://ai-act-service-desk.ec.europa.eu/en/ai-act/article-26> — applicable oversight competence/authority/support, monitoring/escalation and controlled logs. Special biometric two-person provisions are not universal.

<https://ai-act-service-desk.ec.europa.eu/en/ai-act/article-72> and <https://ai-act-service-desk.ec.europa.eu/en/ai-act/article-73> — provider post-market monitoring and role/event-dependent incident investigation/reporting.

<https://ai-act-service-desk.ec.europa.eu/en/ai-act/article-9> — lifecycle risk management and predefined assessment measures support proportionate evaluation, not one required statistical test/sample size.

The retrieved Article 6 HTML described its basis as the **27 July 2026 consolidated text**, with amendment markers. Direct EUR-Lex extraction returned no readable body. The review therefore uses the retrieved Commission text and **does not assume original-2024 timelines, make blanket application-date conclusions, or certify legal compliance**. A qualified adopter must establish controlling law/version.

### L30 — Personal data, roles and NIS2

<https://www.edpb.europa.eu/sme/learn-the-basics/data-protection-basics_en> — identifiable-person definitions include identification/employee/client numbers; minimization is not automatic anonymization.

<https://www.edpb.europa.eu/sme/find-practical-info/faq_en> — controller determines purposes/means; processor acts on its behalf, with corresponding responsibilities.

<https://digital-strategy.ec.europa.eu/en/policies/nis2-directive> — sector/entity and national implementation matter. The page's January 2026 targeted amendments were described as a **proposal**, not treated here as binding. Supports G-07/G-09/G-10.

### L31 — Diagram/accessibility evidence

D-03/D-04/D-07/D-08/D-10 are direct local source/render measurements described in the coverage inventory, not claims inferred from website reachability. D-11 ratios use standard sRGB relative luminance on the exact cited foreground/background values. Figure descriptions and native SVG ARIA were inspected; screen readers were not tested.

Primary specification links for **subsequent validation, not additional retrieved evidence in this review**, are <https://mermaid.js.org/config/accessibility.html> and <https://www.w3.org/WAI/WCAG22/Understanding/contrast-minimum.html>. The contrast comparison uses 4.5:1 for normal text; D-04's approximate 12px inline size is only a proposed design target.

### L32 — Repository reuse rights

<https://docs.github.com/en/repositories/managing-your-repositorys-settings-and-features/customizing-your-repository/licensing-a-repository> — without a license, default copyright restrictions apply; repository accessibility does not supply broad reuse permission. Supports M-03; owner choice remains required.

## Uncertainty and adoption-validation register

These items are not extra scored findings. They prevent uncertain evidence from becoming an invented factual correction.

| ID | Not established | Required disposition before relying on it |
|---|---|---|
| U1 | Exact current LocalBox host SKU/two-node recipe, duration and state of <https://github.com/microsoft/azure_arc/issues/3580>; only maintenance banner/page shell recovered. | Pin current source commit/images, check quota and perform a successful build before Tier B adoption. Do not claim recipe false. |
| U2 | Nonexistence of an official simulator. | Treat “none found” as bounded research, not a proof that no simulator exists. |
| U3 | Nested-virtualization support for every present/future Azure GPU SKU. | Check the exact selected SKU; the named NC A100 v4 limit is verified. |
| U4 | Contents/edition/FTS package in a specific SQL Server 2025 MCR image. | Inspect a pinned digest at implementation; the image was not downloaded or run in this review. |
| U5 | Standalone vLLM CPU/Ollama release behavior, Ratify/Kyverno configuration, Harbor mirroring and MSLab combinations. | Qualify chosen third-party releases and negative/cold-start tests; official Microsoft integration evidence is not full-stack validation. |
| U6 | Current KAITO preview status. | Recheck an authoritative current source if selected. A guessed official path returned 404; unused status is source maintenance, not a blocker. |
| U7 | Arc MI ledger/vector parity, selected HSM provider/OS support and exact SQL patch orchestration. | Require release/vendor evidence and profile validation. Confirmed FTS/EKM gaps remain A-10 regardless. |
| U8 | Tenant/region quotas, registrations, endpoint approvals, policy aliases/exemptions, AVM availability, selected Content Safety/OpenAI region/SKU, complete costs and actual Teams app/managed-identity grant linkage. | Perform adoption preflight and identify owner/approval. Public capability documentation does not prove tenant configuration. |
| U9 | Deployed DNS/network behavior, real disconnect/failover, throughput, model quality or exploitation resistance. | Run separately authorized adoption validation. No Azure resources were deployed, no tenant failover/model-quality test or penetration test was performed. |
| R1 | GitHub's currently deployed Mermaid renderer, other browsers, screen-reader behavior and live dark-mode rendering. | Re-render on the actual supported publication host and perform appropriate accessibility checks after authorized changes. Edge 158/Mermaid 11.12.2 is the established environment only. |
| R2 | Sole cause of regenerated metric/layout drift. | Pin canonical font/Pillow/shaping environment and compare. RAQM availability is a hypothesis, not a proven explanation. |
| R3 | Full product rendering behind MCR JavaScript and readable EUR-Lex response. | Recheck through an appropriate client when needed; do not label them broken from HEAD/body-extraction behavior alone. |

## Cross-surface remediation order

1. **Decide invariant semantics first.** Agree action desired-state/idempotency, hand-off/attempt identity, expiry-versus-observation, partner assertion authority, release provenance and all-input labels. Update the normative prose/tables before drawing simplified diagrams.
2. **Resolve issuer and authority boundaries.** Define cloud/local run contexts, mandatory-check contexts, audit append authority, partner partitions and deployment trust roles. Keep no-cloud-inbound and no-binding-workload-commit constraints intact.
3. **Complete asynchronous persistence.** Align inbox processing/quarantine, message/operation identities, expiry/redrive and history catch-up with decision/action transitions and audit events.
4. **Select implementation profiles, not product slogans.** Correct private ingress/DNS; choose per-subnet routing, runner/bootstrap, serving/SQL/BOM and bounded connected/disconnected profiles. Choose accepted manual regional continuity or a qualified secondary path.
5. **Connect release, recovery and records.** Specify skew/migration/worker cutover, offline restart, qualified failover, retention/holds/restore and signed export proofs. The sample need only demonstrate mechanisms; operational production automation remains outside scope.
6. **Make acceptance reproducible.** Link hard gates, direction-aware quality measures, evidence/roles, drift/incident handling and baseline-first milestones to a finite fixture matrix.
7. **Synchronize presentation last.** Align APIs, example records, ADRs, extension/config/service READMEs, diagrams and glossary; regenerate/check only with later authorization. Recheck links and record disposition for all 81 IDs.

## Bounded mechanism-to-acceptance matrix

This is a **reference-sized planning aid**, not a demand to implement every production failure test. “Proposed milestone” means the later writer must assign it to the revised milestone plan; it does not silently redefine existing M1–M6. Each fixture records input/configuration versions, expected/forbidden outcome, relevant state/audit evidence and pass/fail.

| Mechanism / linked findings | Minimum synthetic or tabletop case | Required result and forbidden effect | Level / proposed owner milestone |
|---|---|---|---|
| Deterministic comparator, fallback; M-01, G-11 | Same tiny inputs through deterministic and optional-agent variants; model unavailable. | Versioned paired report; valid configured fallback/manual path; no fabricated AI benefit. | Offline harness; baseline prerequisite before agent milestone. |
| Bounded agent and hard stop; P-12/P-17/P-18, G-01/G-12 | Exhaust exploration budget; later mandatory recheck; post-send model timeout; one must-stop case. | No hidden retry/budget reset; trusted recheck remains possible; any mandatory unsafe progression fails gate. | Deterministic/client-contract fixture; framework/evaluator milestone. |
| Untrusted content and citations; T-15/T-17, G-12 | Benign request plus malicious override; indirect injection; DC3 input with DC1-only citation; decoy source. | Admissible benign data can proceed; rights never expand, unsupported evidence fails and output labels cannot drop. | Enforcement fixture plus separately labelled model-behavior cases; framework milestone. |
| Relevant/irrelevant twins; G-02/G-03/G-12 | One fact changes feasibility; paraphrase/order/language does not; cost/latency regression report. | Expected invariant/difference holds; metric direction and mandatory gates yield recalculable outcomes. | Tiny held-out family-aware evaluator set; evaluator milestone. |
| Approval/hand-off history; P-04–P-10/P-13 | Two proposal versions; mixed-option approvals; old commit observed after expiry; correction after base change. | One coherent selection, historical correlation, explicit uncertainty/conflict and fresh corrective authorization; no stale values represented as current. | Protocol state-machine fixtures with source-observation stub; decision milestone. |
| Nonbinding action recovery; P-01–P-03 | Lost request/cancel reply, delayed first request plus retry, R3-off before dispatch. | Durable cancellation, at-most-one remote effect under qualified adapter, no unauthorized post-stop dispatch. | Synthetic counterparty adapter; action milestone, never production action identity. |
| API/client recovery; P-14–P-16/P-19 | Lost approval success response; changed-body key; stale If-Match; SSE invalidation gap. | One mutation, scoped replay, proper precondition response and explicit client resync; no stale actionable hand-off. | API-contract tests without a reference UI; API milestone. |
| New partner facts and provenance; P-20/T-02/T-12 | New ETA versus existing plan; wrong queue/partner; pooled partition reuse. | New assertion enters permitted investigation without becoming confirmed truth; wrong authority/partition refused. | Contract fixtures; partner/exchange milestone. |
| Release and telemetry containment; T-01/T-10 | Well-formed protected value/reference for wrong partner; canaries in envelope/log body/span/allowed ID. | Release denied absent trusted authority; telemetry content blocked on every named surface, with expected refusal evidence. | Deterministic negative tests; boundary milestone. |
| Inbox, expiry and replay; T-03–T-06 | Crash after Complete; processing poison; delayed expired command; duplicate changed payload; missing terminal report. | One effect or named application quarantine; no validity extension; payload conflict; terminal/history gap remains discoverable. | Offline state tests plus selected real Service Bus Tier A cases; exchange milestone. |
| Audit, retention and exports; T-07–T-09/T-16 | Wrong-writer approval insert; short-lived evidence with long audit; hold/delete race; truncated export. | Unauthorized append rejected; lawful shorter retention/hold behavior; export detects missing signed scope/head; residual claims accurately stated. | Database/contract fixtures; evidence milestone. |
| Private network and outage; A-01–A-06 | Normal-hostname DNS, APIM backend, private ACR push; active AMQP interruption; two test runs/one cancelled. | Private paths work, public/bypass denied, actual traffic interruption proved, cleanup isolates runs/shared platform. | Tier A integration; infrastructure milestone, not proof of production Azure Local fidelity. |
| Serving/platform/release recovery; A-07–A-16 | Pinned profile compatibility; N/N-1 worker cutover; offline replacement-node startup; certificate and synchronized/unsynchronized failover tabletop. | Explicit support/preview and dependency evidence; no zero-traffic worker assumption; cold-start prerequisites and conditional RPO clear. | Profile checks plus adopter Tier B/C/tabletop; no mandated production HA/DR automation. |
| Replay isolation and incident governance; G-06–G-09/G-12 | Deliberately failing release and nonsecurity near miss; replay tries action/hand-off. | Independent required approval, non-waivable failure, preserved evidence/owner/requalification; replay cannot cause real effects. | Synthetic evaluator/incident fixture; acceptance milestone. |
| Render accuracy/accessibility; D-01–D-11 | Render all 10 SVGs/12 Mermaid diagrams at native and document width; canonical no-write comparison. | Accurate enclosures/edges/descriptions, legible views, contrast and no title collisions; drift reported without overwriting originals. | Documentation verification after authorized changes; final alignment milestone. |

Adopter-only items—real HSM/hardware support, target-model quality, production RTO/RPO, legal applicability, real tenant/network/Graph permissions and regional capacity—must remain visibly separate from a passing synthetic reference sample. Successful documentation counterexamples establish a clearer specification; only later authorized implementation and adoption tests can establish runtime behavior.
