# Templates

Copy-and-adapt templates for the extension points of the framework. The agent,
connector, action-adapter, decision-type, rule-set, tool, workflow, model-role,
evaluation-set, message-type and notification-channel templates are available.
Templates not marked available are planned for later milestones
([extending the framework](../docs/11-extending-the-framework.md)).
Each template contains the files to fill in, the tests that must pass and the approval that is required.
The available model-role template includes role bounds, client profile and model
register entry; the available agent template includes its specification, prompt,
tool manifest references and structured output contracts.

| Template | Content |
| --- | --- |
| `use-case-canvas.md` | The questions a use case answers before any code is written, including the applicability record |
| [`workflow/`](workflow/README.md) (available) | Workflow definition with an optional agent and non-binding action, deterministic candidate provider stub, reusable rules-only, fallback and version-change tests |
| [`agent/`](agent/README.md) (available) | Agent specification, instructions-only prompt, structured output schema and reusable specification tests |
| [`tool/`](tool/README.md) (available) | Tool definition with argument and result schemas, implementation stub, reusable tests |
| [`rule-set/`](rule-set/README.md) (available) | Capability contract, rule set implementation composed from generic building blocks, parameters, golden tests |
| `calculation-adapter/` | Adapter stub for a domain engine on scenario copies, with not-assessable handling |
| [`connector/`](connector/README.md) (available) | Read connector stub and reusable tests for scope, change feed, read-back evidence, read-only credentials and stale versions |
| [`action-adapter/`](action-adapter/README.md) (available) | Non-binding action stub with request (with a fixed expiry time), cancel and status by key; qualification checklist and reusable tests |
| [`message-type/`](message-type/README.md) (available) | Payload schema, catalogue entry, release contract, queue settings and reusable exchange qualification tests |
| [`notification-channel/`](notification-channel/README.md) (available) | Notification channel implementation and reusable delivery tests |
| [`decision-type/`](decision-type/README.md) (available) | Decision type configuration, hand-off template, read-back matching rule, reusable protocol tests |
| [`model-role/`](model-role/README.md) (available) | Role mapping per zone, client profile, pinned model register entry and reusable client profile tests |
| [`evaluation-set/`](evaluation-set/README.md) (available) | Case families with cases, twins and failure cases; expected and forbidden outcomes; mandatory cases; targets with tolerances; the decision method |

---

Reviewed and curated with the help of AI.
