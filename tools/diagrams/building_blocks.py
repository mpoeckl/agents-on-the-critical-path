from dlib import Diagram, P, text_width

W, H = 1500, 860
d = Diagram(W, H, title="Building blocks by layer and hosting zone",
            desc="Building blocks of the reference architecture in six layers, with their hosting zone, and the trust and operations capabilities that span all layers.")
d.text(24, 38, "Building blocks by layer and hosting zone", size=19, bold=True)
d.text(24, 60, "Each block runs in the zone its most sensitive data allows. Blocks marked Both run as separate instances of the same image in each zone.", size=12, color=P["muted"])

# legend
lx = 24
for lab, col in [("Local zone", P["local"]), ("Cloud zone", P["cloud"]), ("Both zones", "#4A5568")]:
    w = d.pill(lx, 74, lab, col)
    lx += w + 10

layers = [
    ("Channels", [("Decision API and events", "cases, proposals, decisions, hand-offs, evidence and log queries for client applications", "Local"),
                  ("Notification service", "tells a person that a decision waits; link only", "Cloud")]),
    ("Coordination", [("Decision service", "versions, routing, approvals, supersession, expiry, re-check, hand-off, reconciliation", "Local"),
                      ("Workflow host", "deterministic workflows with checkpoints; hosts the agents", "Both")]),
    ("Intelligence", [("Signal intake", "change feeds and partner messages become candidate and validated events", "Both"),
                      ("Bounded agents", "choose tools within a manifest; nominate, explain, draft", "Both"),
                      ("Retrieval and evidence", "access filter before search; citations with versions", "Local"),
                      ("Model endpoints", "OpenAI-compatible; local open-weight or cloud models", "Both")]),
    ("Deterministic", [("Tool gateway", "manifest per decision right, access scope, budgets, call log", "Both"),
                       ("Rules service", "versioned rule sets; pass, warning, fail, not assessed", "Both"),
                       ("Calculation adapters", "domain engines on scenario copies; dates, quantities, costs", "Local")]),
    ("Data", [("Operational store", "events, cases, runs, input snapshots, action states", "Local"),
              ("Decision log", "append-only audit records; evidence content with retention", "Local"),
              ("Exchange store", "partner data, outbox, message archive", "Cloud"),
              ("Configuration", "workflow definitions, rule sets, decision types, prompts, model roles, schemas, release contracts", "Both")]),
    ("Integration", [("System-of-record connectors", "read, change feeds, read-back", "Local"),
                     ("Action executor", "non-binding actions by idempotency key; optional cloud instance", "Local"),
                     ("Boundary gateway", "schema validation and release check; opens every connection", "Local"),
                     ("Exchange queues and relay", "queues per message type and direction; cloud outbox and inbox", "Cloud"),
                     ("Partner exchange", "partner APIs, portal and mailbox intake", "Cloud")]),
]
zc = {"Local": P["local"], "Cloud": P["cloud"], "Both": "#4A5568"}
zf = {"Local": "#FFFFFF", "Cloud": "#FFFFFF", "Both": "#FFFFFF"}

top = 110
band_h = 112
x0 = 24
label_w = 128
area_w = 1110
for i, (layer, blocks) in enumerate(layers):
    y = top + i * (band_h + 10)
    d.rect(x0, y, label_w + area_w + 12, band_h, fill="#F7F9FB" if i % 2 == 0 else "#FFFFFF", stroke="#D9E2EC", sw=1, rx=8)
    d.text(x0 + 14, y + band_h / 2 + 5, layer, size=13.5, bold=True, color=P["ink"])
    n = len(blocks)
    gap = 12
    bw = (area_w - gap * (n - 1)) / n
    bx = x0 + label_w
    for (title, body, zone) in blocks:
        d.box(bx, y + 14, bw, band_h - 26, title, body, color=zc[zone], fill=zf[zone], title_size=12, body_size=10.5)
        # badge
        tw = text_width(zone, 9, bold=True) + 12
        d.rect(bx + bw - tw - 8, y + 6, tw, 16, fill=zc[zone], stroke=zc[zone], rx=8)
        d.text(bx + bw - tw / 2 - 8, y + 18, zone, size=9, bold=True, color="#FFFFFF", anchor="middle")
        bx += bw + gap

# Trust and operations band on the right
tx = x0 + label_w + area_w + 24
tw_ = W - tx - 24
th = len(layers) * (band_h + 10) - 10
d.zone(tx, top, tw_, th, "Trust and operations", P["mgmt"], P["mgmt_bg"], sub="Across all layers and both zones")
items = [("Guardrails and evaluation", "input screening, output schema and citation checks, evaluation runner"),
         ("Identity and access", "user, partner and workload identities; no commit rights"),
         ("Observability", "OpenTelemetry with identifiers only"),
         ("Security monitoring", "posture, threat detection, SIEM"),
         ("Delivery and change", "signed images, GitOps, release gates")]
iy = top + 56
ih = (th - 70 - 4 * 12) / 5
for t, b in items:
    d.box(tx + 14, iy, tw_ - 28, ih, t, b, color=P["mgmt"], title_size=12, body_size=10.5)
    iy += ih + 12

d.save("building-blocks")
