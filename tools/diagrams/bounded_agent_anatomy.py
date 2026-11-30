from dlib import Diagram, P

d = Diagram(1500, 900, title="Anatomy of a bounded agent",
            desc="A deterministic workflow owns the sequence. The decision service opens the run and issues a signed run token. In the agent step, the model proposes which tool to call next and with which arguments; the workflow executes each call through the tool gateway, which checks the run token, the manifest, the argument schema, the access scope, the budgets and the data class, and records every call. The agent nominates candidate options. The rules service evaluates every candidate and ranks the feasible options by the owner's objective. With R3 only, the workflow requests a non-binding action from the action executor after the rules check. The model drafts the explanation; the workflow validates the output and submits a proposal version to the decision service, which routes it to the accountable approver. Every step writes its audit records to the decision log.")
d.text(24, 38, "Anatomy of a bounded agent", size=19, bold=True)
d.text(24, 60, "The workflow owns the sequence; the model chooses tools and arguments; the tool gateway enforces; deterministic services decide feasibility and rank", size=12, color=P["muted"])

# Workflow host
d.zone(24, 84, 560, 796, "Workflow host", P["local"], P["local_bg"], sub="Deterministic workflow with checkpoints in the operational store")
steps = [
    ("1  Open the run", "decision service creates the run record and the signed run token"),
    ("2  Gather context", "deterministic reads through the tool gateway; input snapshot"),
    ("3  Agent step", None),
    ("4  Evaluate and rank", "rules service evaluates every candidate and ranks feasible options by the owner's objective"),
    ("5  Act within limits (R3 only)", "non-binding action requested after the rules check"),
    ("6  Explain and draft", "rationale and texts that cite option IDs and sources"),
    ("7  Validate the output", "JSON schema, citations retrieved in this run, numbers from tools, labels"),
    ("8  Submit the proposal version", "content hash; the decision service takes over"),
]
y = 140
ys = {}
for t, b in steps:
    if t.startswith("3"):
        h = 190
        d.rect(44, y, 520, h, fill=P["agent_bg"], stroke=P["agent"], sw=1.6, rx=8)
        d.text(58, y + 22, "3  Agent step", size=13, bold=True, color=P["agent"])
        d.text(58, y + 40, "bounded by budgets: tool calls, rounds, wall clock, tokens", size=10.5, color=P["muted"])
        d.box(58, y + 52, 238, 62, "Model proposes", "which tool to call next, with which arguments", color=P["agent"], title_size=11.5)
        d.box(312, y + 52, 238, 62, "Workflow executes", "each proposed call through the tool gateway", color=P["agent"], title_size=11.5)
        d.line([(296, y + 74), (312, y + 74)], color=P["agent"], sw=1.4)
        d.line([(312, y + 96), (296, y + 96)], color=P["agent"], sw=1.4)
        d.box(58, y + 124, 492, 52, "Agent nominates candidates", "structured output: candidate options with the sources they rely on; a second round only on defined triggers", color=P["agent"], title_size=11.5)
    else:
        h = 62
        d.box(44, y, 520, h, t, b, color=P["local"], title_size=12, body_size=10.5, align="left")
    ys[t] = (y, h)
    y += h + 14
keys = list(ys.keys())
for a, b in zip(keys, keys[1:]):
    ya, ha = ys[a]
    yb, hb = ys[b]
    d.line([(304, ya + ha), (304, yb)], color=P["local"], sw=1.4)

# Middle column
mx, mw = 650, 400
d.box(mx, 140, mw, 84, "Model endpoint", "OpenAI-compatible; model role from configuration; untrusted content passed as delimited data", color=P["agent"], fill=P["agent_bg"])
gy = 240
d.zone(mx, gy, mw, 318, "Tool gateway", P["det"], P["det_bg"], sub="Policy enforcement point outside the agent runtime")
checks = [
    ("Run token and manifest", "verified token from the decision service; tool in the agent's manifest?"),
    ("Arguments", "do they validate against the strict tool schema?"),
    ("Access scope", "taken from the run token; the model cannot widen it"),
    ("Budget and data class", "tool calls and time left; may the result reach this model?"),
    ("Record", "call, arguments hash, result hash, sources, duration, outcome code"),
]
cy = gy + 52
for t, b in checks:
    d.box(mx + 14, cy, mw - 28, 46, t, b, color=P["det"], title_size=11.5, body_size=10, align="left")
    cy += 52
d.box(mx, 578, mw, 70, "Rules service", "versioned rule sets: pass, warning, fail or not assessed; ranking by the owner's objective", color=P["det"], fill=P["det_bg"])
d.box(mx, 664, mw, 70, "Action executor", "non-binding action, requested by the workflow after the rules check (R3 only)", color=P["integ"], fill=P["integ_bg"], dash="5,3")
d.box(mx, 750, mw, 70, "Decision service", "routes the version to the accountable approver", color=P["local"])

# Right column
rx, rw = 1110, 366
d.zone(rx, 84, rw, 474, "Tools", P["integ"], P["integ_bg"], sub="Typed, categorised, scoped to the run; no writes to systems of record")
tools = [("Read tools", "system-of-record reads through connectors"), ("Retrieval", "approved sources; access filter before the search"),
         ("Calculations", "domain engines on scenario copies"), ("Rule pre-check", "optional during exploration; the workflow evaluates again")]
ty = 140
for t, b in tools:
    d.box(rx + 14, ty, rw - 28, 90, t, b, color=P["integ"], title_size=12)
    ty += 102
d.box(rx, 700, rw, 120, "Decision log", "one audit record per transition and per tool call; evidence content (inputs, tool results, model interactions) addressed by hash", color=P["data"], fill=P["data_bg"])

# Arrows
y3, h3 = ys["3  Agent step"]
d.line([(564, y3 + 74), (606, y3 + 74), (606, 182), (650, 182)], color=P["agent"], sw=1.6, arrow_start=True)
d.label(606, 312, "model calls", size=9.5, color=P["agent"], bg=P["white"])
d.line([(564, y3 + 112), (650, y3 + 112)], color=P["det"], sw=1.8)
d.label(612, y3 + 106, "execute", size=9.5, color=P["det"], bg=P["white"])
y2, h2 = ys["2  Gather context"]
d.line([(564, y2 + 40), (590, y2 + 40), (590, 268), (650, 268)], color=P["det"], sw=1.3)
d.line([(1050, 400), (1110, 400)], color=P["det"], sw=1.8)
y4, h4 = ys["4  Evaluate and rank"]
d.line([(564, y4 + 31), (620, y4 + 31), (620, 613), (650, 613)], color=P["det"], sw=1.6)
y5, h5 = ys["5  Act within limits (R3 only)"]
d.line([(564, y5 + 40), (606, y5 + 40), (606, 699), (650, 699)], color=P["integ"], sw=1.2, dash="5,3")
d.label(606, 650, "request", size=9.5, color=P["integ"], bg=P["white"])
y8, h8 = ys["8  Submit the proposal version"]
d.line([(564, y8 + 31), (630, y8 + 31), (630, 785), (650, 785)], color=P["local"], sw=1.8)
# to decision log
d.line([(1050, 785), (1110, 785)], color=P["data"], sw=1.2, dash="4,3")
d.line([(1050, gy + 52 + 4 * 52 + 23), (1080, gy + 52 + 4 * 52 + 23), (1080, 730), (1110, 730)], color=P["data"], sw=1.2, dash="4,3")
d.text(1110, 846, "Every step of the workflow also writes its audit records,", size=10.5, color=P["muted"], italic=True)
d.text(1110, 861, "in the same local transaction as its state change.", size=10.5, color=P["muted"], italic=True)

d.save("bounded-agent-anatomy")
