from dlib import Diagram, P

d = Diagram(1500, 860, title="Records and where they go",
            desc="Services of the local zone write audit records, evidence content and run traces to the local zone database in the same transaction as their state changes. Ledger digests go to write-once storage. Telemetry passes an allowlist filter in the service and in the collector and carries identifiers only. The cloud zone reports its transitions through the zone exchange; they are appended to the local decision log once, by key.")
d.text(24, 38, "Records and where they go", size=19, bold=True)
d.text(24, 60, "Content stays in the decision log of the local zone; telemetry carries identifiers only", size=12, color=P["muted"])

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
d.box(370, 162, 300, 150, "Audit records", "ledger table, append-only; one record per transition; identifiers, actor, states, versions, evidence hashes, previous-record hash; never updated or deleted", color=P["data"], fill=P["data_bg"], title_size=12.5)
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
d.box(1030, 412, 426, 76, "Audit export", "records, chain and verification result as one signed bundle", color=P["local"], title_size=12)
d.box(1030, 500, 426, 76, "Retention job", "deletes expired evidence content; appends deletion records; honours legal holds", color=P["local"], title_size=12)
d.line([(990, 186), (1030, 186)], color=P["data"], sw=1.3)
d.line([(990, 274), (1030, 274)], color=P["data"], sw=1.3, arrow_start=True, arrow_end=False)
d.line([(990, 362), (1030, 362)], color=P["data"], sw=1.3, arrow_start=True, arrow_end=False)
d.line([(990, 450), (1030, 450)], color=P["data"], sw=1.3, arrow_start=True, arrow_end=False)
d.line([(990, 538), (1030, 538)], color=P["data"], sw=1.3, arrow_start=True, arrow_end=False)

# Telemetry band
d.zone(24, 624, 1452, 216, "Telemetry path (identifiers and measures only)", P["mgmt"], P["mgmt_bg"])
d.box(44, 676, 250, 140, "OpenTelemetry in each service", "allowlist of attributes; content capture of the agent framework disabled; tests check exported telemetry", color=P["mgmt"], title_size=12)
d.box(350, 676, 300, 140, "Collector in the local zone", "second attribute filter; local buffering while the link is down; sampling", color=P["mgmt"], title_size=12)
d.box(706, 676, 330, 62, "Azure Monitor (connected operation)", None, color=P["mgmt"], title_size=12)
d.box(706, 754, 330, 62, "Local monitoring (disconnected operation)", None, color=P["mgmt"], title_size=12)
d.box(1092, 676, 364, 140, "Cloud zone services", "Application Insights and Log Analytics through a private link scope; security signals to Defender for Cloud and Microsoft Sentinel", color=P["cloud"], title_size=12)
d.line([(294, 746), (350, 746)], color=P["mgmt"], sw=1.5)
d.line([(650, 720), (706, 707)], color=P["mgmt"], sw=1.5)
d.line([(650, 772), (706, 785)], color=P["mgmt"], sw=1.5)
d.line([(1092, 707), (1036, 707)], color=P["cloud"], sw=1.5)
# producers to telemetry
d.line([(169, 576), (169, 676)], color=P["mgmt"], sw=1.3, dash="4,3")
d.label(180, 617, "metrics, traces, logs", size=9.5, color=P["mgmt"], bg=P["white"], anchor="start")
# cloud reports into exchange

d.save("decision-log-flows")
