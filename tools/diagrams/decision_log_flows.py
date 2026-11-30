from dlib import Diagram, P

d = Diagram(1500, 1000, title="Records and where they go",
            desc="Services of the local zone write audit records, evidence content and run traces to the local zone database in the same transaction as their state changes. Ledger digests go to write-once storage. The cloud zone keeps its own audit records, evidence and partner messages; it reports the transitions that matter for a decision through the zone exchange, and the boundary gateway appends them to the local decision log once, by key. Telemetry passes a filter on fields and values in the service and in the collector of each zone and carries identifiers only.")
d.text(24, 38, "Records and where they go", size=19, bold=True)
d.text(24, 60, "Local content stays in the local zone database; cloud zone records stay in the cloud zone; telemetry carries identifiers only", size=12, color=P["muted"])

# Local zone container
d.zone(24, 84, 1452, 520, "Local zone", P["local"], P["local_bg"])
# Producers
d.text(44, 136, "Producers", size=13, bold=True, color=P["ink"])
prods = [("Workflow host", "runs, agent steps, model calls"), ("Tool gateway", "tool calls, refusals, rule evaluations"),
         ("Decision service", "versions, approvals, hand-offs, reconciliation"), ("Action executor", "action transitions"),
         ("Boundary gateway", "transfers, refusals, cloud reports")]
py = 148
for t, b in prods:
    d.box(44, py, 250, 76, t, b, color=P["local"], title_size=12)
    py += 88

# Database
d.rect(350, 120, 640, 470, fill="#FFFFFF", stroke=P["data"], sw=1.4, rx=10)
d.text(366, 144, "Local zone database (one transaction per state change)", size=13, bold=True, color=P["data"])
d.box(370, 162, 300, 150, "Audit records", "ledger table, append-only; one record per transition; identifiers, actor reference, states, versions, evidence hashes, previous-record hash; never updated or deleted", color=P["data"], fill=P["data_bg"], title_size=12.5)
d.box(690, 162, 280, 150, "Evidence content", "inputs, tool results, model interactions, cited excerpts; addressed by hash; restricted roles; deleted when its retention ends, with a deletion record", color=P["data"], fill=P["data_bg"], title_size=12.5)
d.line([(670, 237), (690, 237)], color=P["data"], sw=1.3, arrow_start=True)
d.label(680, 330, "hash reference", size=9.5, color=P["data"], bg=P["white"])
d.box(370, 350, 600, 92, "Operational store", "working state: cases, runs, proposal status, action states; run trace with steps, timings and outcome codes (references only)", color=P["data"], fill=P["data_bg"], title_size=12.5)
d.box(370, 462, 600, 108, "Outbox and inbox", "outgoing messages written with the state change; processed message IDs for duplicate detection; transitions reported by the cloud zone are appended once, by key, with their original time stamps", color=P["data"], fill=P["data_bg"], title_size=12.5)

# producer arrows
for i in range(5):
    y = 148 + i * 88 + 38
    d.line([(294, y), (350, y)], color=P["local"], sw=1.3)

# Right column: verification and access
d.text(1030, 136, "Verification and access", size=13, bold=True)
d.box(1030, 148, 426, 76, "Write-once digest storage", "database ledger digests on premises, outside the database", color=P["local"], title_size=12)
d.box(1030, 236, 426, 76, "Scheduled verification", "ledger verification and hash-chain check; a failure is a security incident", color=P["local"], title_size=12)
d.box(1030, 324, 426, 76, "Decision log API", "queries by case, decision, action or correlation; evidence with access checks", color=P["local"], title_size=12)
d.box(1030, 412, 426, 76, "Audit export", "records of a scope as of a time, chain heads, ledger anchor and verification result, signed", color=P["local"], title_size=12)
d.box(1030, 500, 426, 76, "Retention job", "deletes expired evidence content; appends deletion records; honours legal holds", color=P["local"], title_size=12)
d.line([(990, 186), (1030, 186)], color=P["data"], sw=1.3)
d.line([(990, 274), (1030, 274)], color=P["data"], sw=1.3, arrow_start=True, arrow_end=False)
d.line([(990, 362), (1030, 362)], color=P["data"], sw=1.3, arrow_start=True, arrow_end=False)
d.line([(990, 450), (1030, 450)], color=P["data"], sw=1.3, arrow_start=True, arrow_end=False)
d.line([(990, 538), (1030, 538)], color=P["data"], sw=1.3, arrow_start=True, arrow_end=False)

# Cloud zone records
d.zone(350, 624, 1126, 120, "Cloud zone records (kept in the cloud zone)", P["cloud"], P["cloud_bg"])
d.box(370, 658, 300, 72, "Cloud audit records", "ledger tables in Azure SQL Database; transitions reported to the local zone", color=P["cloud"], title_size=12)
d.box(690, 658, 380, 72, "Exchange store evidence", "screening results, extraction model interactions, candidate events; own retention", color=P["cloud"], title_size=12)
d.box(1090, 658, 366, 72, "Message archive", "original partner messages in Blob Storage with a retention policy", color=P["cloud"], title_size=12)
d.line([(370, 694), (240, 694), (240, 576)], color=P["cloud"], sw=1.5)
d.label(250, 652, "transition reports", size=9.5, color=P["cloud"], bg=P["white"], anchor="start")
d.label(250, 667, "(zone exchange)", size=9.5, color=P["cloud"], bg=P["white"], anchor="start")

# Telemetry band
d.zone(24, 764, 1452, 216, "Telemetry path (identifiers and measures only)", P["mgmt"], P["mgmt_bg"], label_dx=170)
d.box(44, 816, 250, 140, "OpenTelemetry in each service", "allowlist of fields and values; content capture of the agent framework disabled; tests check exported telemetry", color=P["mgmt"], title_size=12)
d.box(350, 816, 300, 140, "Collector in the local zone", "second filter on fields and values; local buffering while the link is down; sampling", color=P["mgmt"], title_size=12)
d.box(706, 816, 330, 62, "Azure Monitor (connected operation)", None, color=P["mgmt"], title_size=12)
d.box(706, 894, 330, 62, "Local monitoring (disconnected operation)", None, color=P["mgmt"], title_size=12)
d.box(1092, 816, 364, 140, "Cloud zone telemetry", "collector of the cloud zone; Application Insights and Log Analytics through a private link scope; security signals to Defender for Cloud and Microsoft Sentinel", color=P["cloud"], title_size=12)
d.line([(294, 886), (350, 886)], color=P["mgmt"], sw=1.5)
d.line([(650, 860), (706, 847)], color=P["mgmt"], sw=1.5)
d.line([(650, 912), (706, 925)], color=P["mgmt"], sw=1.5)
d.line([(1092, 847), (1036, 847)], color=P["cloud"], sw=1.5)
# producers to telemetry
d.line([(169, 576), (169, 816)], color=P["mgmt"], sw=1.3, dash="4,3")
d.label(160, 700, "metrics, traces, logs", size=9.5, color=P["mgmt"], bg=P["white"], anchor="end")

d.save("decision-log-flows")
