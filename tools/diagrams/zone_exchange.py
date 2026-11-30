from dlib import Diagram, P

d = Diagram(1500, 820, title="Zone exchange",
            desc="The boundary gateway in the local zone opens every connection to Azure Service Bus over private connectivity. Outbound messages pass schema validation and a separate release check before they are sent to local-to-cloud queues. Inbound messages are received from cloud-to-local queues, validated, de-duplicated and handled as untrusted input. The exchange relay in the cloud zone works the same way with the exchange store.")
d.text(24, 38, "Zone exchange", size=19, bold=True)
d.text(24, 60, "Queued, allowlisted message types; the local zone opens every connection; two separately coded checks on the way out", size=12, color=P["muted"])

# Local zone
d.zone(24, 84, 600, 712, "Local zone", P["local"], P["local_bg"], sub="Operator data centres")
d.box(44, 140, 260, 84, "Workflows and decision service", "check schema and release before commit; write state change, audit record, released references and message together", color=P["local"], title_size=12)
d.box(44, 244, 260, 64, "Outbox", "pending outbound messages", color=P["data"], fill=P["data_bg"], title_size=12)
d.box(44, 640, 260, 64, "Inbox", "receipts with processing status; duplicates discarded", color=P["data"], fill=P["data_bg"], title_size=12)
d.box(44, 720, 260, 60, "Workflow validation", "untrusted candidate checked against the system of record", color=P["local"], title_size=11.5)
d.line([(174, 224), (174, 244)], color=P["local"], sw=1.4)

# Boundary gateway
d.rect(330, 120, 274, 660, fill="#FFFFFF", stroke=P["integ"], sw=1.6, rx=10)
d.text(344, 144, "Boundary gateway", size=13, bold=True, color=P["integ"])
d.text(344, 161, "the only local identity for the exchange", size=10.5, color=P["muted"])
out_steps = [("Dispatch", "one active dispatcher; order per session"), ("Schema validation", "checked again: type, structure, size"),
             ("Release check", "checked again: fields, values, references, recipients"), ("Send", "message ID for duplicate detection; session if ordered")]
y = 178
for t, b in out_steps:
    d.box(344, y, 246, 56, t, b, color=P["integ"], title_size=11.5, body_size=10)
    y += 66
for i in range(3):
    d.line([(467, 178 + i * 66 + 56), (467, 178 + (i + 1) * 66)], color=P["integ"], sw=1.3)
in_steps = [("Receive", "peek-lock"), ("Envelope and schema", "unknown type or version refused"),
            ("Commit the receipt", "inbox, evidence, audit record; then complete")]
y = 486
for t, b in in_steps:
    d.box(344, y, 246, 56, t, b, color=P["integ"], title_size=11.5, body_size=10)
    y += 66
for i in range(2):
    d.line([(467, 486 + i * 66 + 56), (467, 486 + (i + 1) * 66)], color=P["integ"], sw=1.3)
d.line([(304, 276), (322, 276), (322, 206), (344, 206)], color=P["data"], sw=1.3)
# refusal
d.box(44, 420, 260, 80, "Refusal", "security event and audit record; nothing leaves the zone", color=P["warn"], fill=P["warn_bg"], title_size=12)
d.line([(344, 338), (320, 338), (320, 460), (304, 460)], color=P["warn"], sw=1.3)
# inbound to inbox
d.line([(344, 646), (324, 646), (324, 672), (304, 672)], color=P["integ"], sw=1.3)
d.line([(174, 704), (174, 720)], color=P["local"], sw=1.3)

# Network middle
d.zone(652, 84, 196, 712, "Private connectivity", P["ext"], P["ext_bg"], sub="ExpressRoute or VPN")
d.box(668, 330, 164, 150, "Private endpoint", "of the Service Bus namespace; public network access disabled", color=P["ext"], title_size=12)
d.text(750, 560, "AMQP over TLS", size=11, bold=True, color=P["local"], anchor="middle")
d.text(750, 576, "outbound from the", size=10.5, color=P["muted"], anchor="middle")
d.text(750, 591, "local zone only", size=10.5, color=P["muted"], anchor="middle")

# Cloud zone
d.zone(876, 84, 600, 712, "Cloud zone", P["cloud"], P["cloud_bg"], sub="Azure region")
d.rect(896, 140, 300, 460, fill="#FFFFFF", stroke=P["cloud"], sw=1.4, rx=10)
d.text(910, 164, "Azure Service Bus Premium", size=12.5, bold=True, color=P["cloud"])
d.text(910, 181, "one queue per message type and direction", size=10.5, color=P["muted"])
qs = [("l2c-reference-data", "local to cloud"), ("l2c-partner-request", "local to cloud"), ("l2c-decision-outcome", "local to cloud"),
      ("c2l-candidate-event", "cloud to local"), ("c2l-partner-report", "cloud to local"), ("Dead-letter queues", "per queue; owned by platform operations")]
y = 196
for i, (t, b) in enumerate(qs):
    col = P["warn"] if i == 5 else P["integ"]
    d.box(910, y, 272, 56, t, b, color=col, fill=P["integ_bg"] if i < 5 else P["warn_bg"], title_size=11.5, body_size=10)
    y += 66

d.box(1224, 140, 232, 100, "Exchange relay", "receives local-to-cloud messages; dispatches the cloud outbox to cloud-to-local queues", color=P["cloud"], title_size=12)
d.box(1224, 260, 232, 100, "Exchange store", "partner partitions, outbox, inbox, message archive", color=P["data"], fill=P["data_bg"], title_size=12)
d.box(1224, 380, 232, 100, "Intake", "screening and extraction of partner messages as delimited data", color=P["cloud"], title_size=12)
d.box(1224, 500, 232, 100, "Partner exchange", "APIs, portal, mailbox", color=P["cloud"], title_size=12)
d.line([(1196, 190), (1224, 190)], color=P["cloud"], sw=1.3, arrow_start=True)
d.line([(1340, 240), (1340, 260)], color=P["cloud"], sw=1.3, arrow_start=True)
d.line([(1340, 380), (1340, 360)], color=P["cloud"], sw=1.3)
d.line([(1340, 500), (1340, 480)], color=P["cloud"], sw=1.3)

d.text(896, 640, "No component of the cloud zone has a network path or", size=11, color=P["warn"], italic=True)
d.text(896, 656, "credentials to open a connection into the local zone.", size=11, color=P["warn"], italic=True)
d.text(896, 690, "Each zone commits locally; no transaction spans the zones.", size=11, color=P["muted"], italic=True)
d.text(896, 706, "Delivery is at least once; receivers are idempotent.", size=11, color=P["muted"], italic=True)

# Gateway to endpoint to SB
d.line([(590, 404), (668, 404)], color=P["local"], sw=2.2)
d.label(629, 396, "send", size=10, color=P["local"], bold=True, bg=P["white"])
d.line([(832, 404), (896, 404)], color=P["local"], sw=2.2)
d.line([(668, 456), (590, 514)], color=P["local"], sw=2.2)
d.label(629, 470, "receive", size=10, color=P["local"], bold=True, bg=P["white"])
d.line([(896, 456), (832, 456)], color=P["local"], sw=2.2)

d.save("zone-exchange")
