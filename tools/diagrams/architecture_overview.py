from dlib import Diagram, P

d = Diagram(1600, 930, title="Reference architecture at a glance",
            desc="Two hosting zones by data class. The local zone in the operator's data centres holds sensitive data, deterministic services, bounded agents, local models, the decision service and the decision log. The cloud zone in an Azure region handles the exchange with external partners. The local zone opens every connection; only released values leave it. People approve and commit binding changes in the systems of record.")

d.text(24, 40, "Agents propose, people commit, data stays", size=20, bold=True)
d.text(24, 62, "Logical view: two hosting zones by data class, a shared management plane and the people who decide and commit", size=12, color=P["muted"])

# Management plane
d.zone(226, 84, 1170, 70, "Management plane (shared)", P["mgmt"], P["mgmt_bg"])
mx = 446
for t in ["Identity and access", "Hybrid management", "Monitoring without content", "Security posture and SIEM", "Policy and governance", "Signed software supply"]:
    d.box(mx, 100, 150, 40, t, color=P["mgmt"], title_size=11)
    mx += 157

# People
d.zone(24, 180, 186, 560, "People", P["people"], P["people_bg"], sub="Accountable and named")
d.box(38, 240, 158, 80, "Approvers", "decide on one proposal version through a client application", color=P["people"])
d.box(38, 338, 158, 92, "Use-case owners", "own decision types, ranking objectives, limits and approver mapping", color=P["people"])
d.box(38, 448, 158, 80, "Operators", "platform, security and model operations", color=P["people"])
d.box(38, 640, 158, 80, "Committers", "receive the hand-off and enter the approved change in the system of record", color=P["people"])

# Local zone
d.zone(226, 180, 740, 560, "Local zone (protected)", P["local"], P["local_bg"], sub="Operator data centres; all data classes; opens every connection to the cloud zone")
d.box(246, 240, 330, 80, "Decision API and events", "cases, proposals, decisions, hand-offs, evidence and decision-log queries for client applications", color=P["local"])
d.box(590, 240, 356, 80, "Decision service", "proposal versions, routing, approvals bound to version and hash, supersession, expiry, re-check, hand-off, reconciliation", color=P["local"])

d.rect(246, 338, 250, 132, fill="#FFFFFF", stroke=P["local"], sw=1.0, rx=8, dash="4,3")
d.text(258, 356, "Workflow host", size=11, color=P["local"], bold=True)
d.box(258, 366, 226, 94, "Workflows and bounded agents", "workflows own the sequence; agents choose tools and arguments, nominate and explain; never approve or commit", color=P["agent"], fill=P["agent_bg"])
d.rect(508, 338, 438, 132, fill="#FFFFFF", stroke=P["det"], sw=1.0, rx=8, dash="4,3")
d.text(520, 356, "Tool gateway: policy enforcement point outside the agent runtime", size=11, color=P["det"], bold=True)
d.box(520, 366, 130, 94, "Tool checks", "manifest, run token, scope, budgets, call log", color=P["det"], fill=P["det_bg"], title_size=12)
d.box(658, 366, 140, 94, "Rules and calculations", "every number, feasibility result and ranking", color=P["det"], fill=P["det_bg"], title_size=12)
d.box(806, 366, 128, 94, "Retrieval", "access filter before the search; citations", color=P["det"], fill=P["det_bg"], title_size=12)
d.line([(484, 413), (520, 413)], color=P["det"], sw=1.6)

d.box(246, 488, 222, 78, "Local model endpoints", "open-weight models behind an OpenAI-compatible interface", color=P["agent"], fill=P["agent_bg"])
d.box(482, 488, 222, 78, "Operational store", "events, cases, runs, input snapshots, action states", color=P["data"], fill=P["data_bg"])
d.box(718, 488, 228, 78, "Decision log", "append-only audit records; evidence content with its own retention", color=P["data"], fill=P["data_bg"])

d.box(246, 586, 222, 78, "System-of-record connectors", "read, change feeds, read-back; no commit credentials", color=P["integ"], fill=P["integ_bg"])
d.box(482, 586, 222, 78, "Action executor", "non-binding actions only, under its own identity, with an idempotency key", color=P["integ"], fill=P["integ_bg"])
d.box(718, 586, 228, 78, "Boundary gateway", "the only path between the zones: schema validation and release check", color=P["integ"], fill=P["integ_bg"])
d.text(720, 696, "Telemetry carries identifiers only; content", size=11, color=P["local"], italic=True)
d.text(720, 711, "stays in the stores of this zone.", size=11, color=P["local"], italic=True)

# Cloud zone
d.zone(986, 180, 410, 560, "Cloud zone (exchange)", P["cloud"], P["cloud_bg"], sub="Azure region; only data classes released for the cloud")
d.box(1006, 240, 370, 66, "Partner exchange", "partner APIs and portal behind a web application firewall; partner mailbox", color=P["cloud"])
d.box(1006, 322, 370, 78, "Intake and screening", "every message screened before a model reads it; candidate events extracted from delimited data", color=P["cloud"])
d.box(1006, 416, 178, 72, "Cloud model endpoints", "managed models in the required processing boundary", color=P["agent"], fill=P["agent_bg"], title_size=11.5)
d.box(1198, 416, 178, 72, "Exchange store", "partner data, outbox, message archive", color=P["data"], fill=P["data_bg"], title_size=11.5)
d.box(1006, 504, 370, 72, "Exchange queues", "one queue per message type and direction; duplicate detection; dead-letter queues", color=P["integ"], fill=P["integ_bg"])
d.box(1006, 592, 370, 66, "Notification service", "tells a person that a decision waits: a link, never content", color=P["cloud"])

# Partners
d.zone(1412, 180, 170, 560, "External partners", P["ext"], P["ext_bg"], sub="Partners, service providers")
d.box(1424, 240, 146, 66, "Partner systems", "APIs with mutual TLS", color=P["ext"], title_size=11.5)
d.box(1424, 322, 146, 78, "Partner staff", "portal and e-mail", color=P["ext"], title_size=11.5)
d.line([(1424, 273), (1376, 273)], color=P["ext"], sw=1.6)
d.line([(1424, 361), (1400, 361), (1400, 290), (1376, 290)], color=P["ext"], sw=1.6)

# Systems of record
d.zone(226, 770, 740, 140, "Systems of record (authoritative)", P["ext"], P["ext_bg"], sub="ERP, operations, scheduling, quality, documents; no route to control networks")
xs = 246
for t in ["Planning and scheduling", "Operations and maintenance", "Procurement and contracts", "Documents and knowledge"]:
    d.box(xs, 830, 166, 60, t, color=P["ext"], title_size=11)
    xs += 178

# Arrows: zone exchange
d.line([(946, 625), (976, 625), (976, 540), (1006, 540)], color=P["local"], sw=2.4)
d.label(976, 592, "opens", size=10, color=P["local"], bold=True, bg=P["white"])
d.text(1006, 690, "The local zone opens every connection to the exchange queues.", size=10.5, color=P["warn"], italic=True)
d.text(1006, 705, "No component of the cloud zone can open a connection into the local zone.", size=10.5, color=P["warn"], italic=True)

# people <-> decision API
d.line([(196, 280), (246, 280)], color=P["people"], sw=1.8, arrow_start=True)
d.label(221, 272, "decide", size=9.5, color=P["people"], bold=True, bg=P["white"])
# commit path
d.line([(117, 720), (117, 860), (226, 860)], color=P["people"], sw=2.2)
d.label(168, 852, "commit", size=10, color=P["people"], bold=True, bg=P["white"])
# connectors and executor to SoR
d.line([(357, 664), (357, 770)], color=P["integ"], sw=1.6)
d.label(357, 752, "read, read-back", size=9.5, bg=P["white"])
d.line([(593, 664), (593, 770)], color=P["integ"], sw=1.6, dash="6,3")
d.label(593, 752, "non-binding actions", size=9.5, bg=P["white"])
# management plane
d.line([(596, 154), (596, 180)], color=P["mgmt"], sw=1.4, dash="4,3", arrow_start=True)
d.line([(1190, 154), (1190, 180)], color=P["mgmt"], sw=1.4, dash="4,3", arrow_start=True)
d.label(700, 172, "administration in, telemetry out", size=9.5, color=P["mgmt"], bg=P["white"])
d.label(1190 + 104, 172, "administration, telemetry", size=9.5, color=P["mgmt"], bg=P["white"])

d.save("architecture-overview")
