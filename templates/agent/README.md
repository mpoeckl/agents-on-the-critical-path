# Agent template

Copy `agent.yaml`, `prompt.txt`, `output.schema.json` and `test_agent.py`. Release
the specification as `<agent>-<version>.yaml` under `config/agents/`, the prompt
as `prompts/<prompt>.txt`, and the schema as
`contracts/agents/<output-schema>.schema.json`.

Follow section 11.3 before release:

1. Complete every field of the specification in section 4.5: purpose, decision
   right, zone, model role, closed tool manifest, output schema, per-run budgets,
   second-round triggers, access scope and evaluation set.
2. Keep the prompt to instructions. The framework inserts the named data
   element as delimited, escaped data; never treat it as instructions. Include
   no real data, sensitive examples or expected results.
3. Use a structured nomination and explanation schema. Values refer only to
   tool results or option IDs; do not add free numbers. Check both output
   schemas against the model role's client profile.
4. Build the evaluation set in case families, including twins and failure cases
   and marking mandatory cases. Keep each family wholly in development or
   held-out.
5. Evaluate the agent against the rules-only flow on the same cases. Release
   only after the evaluation gate passes. The release refuses any tool category
   above the agent's decision right.

The design authority approves the specification, prompt and output schema.

---

Reviewed and curated with the help of AI.
