# Templates

Copy-and-adapt templates for the extension points of the framework. The connector template is available; the other templates are planned for the implementation phase ([extending the framework](../docs/11-extending-the-framework.md)). Each template contains the files to fill in, the tests that must pass and the approval that is required.

| Template | Content |
| --- | --- |
| `use-case-canvas.md` | The questions a use case answers before any code is written, including the applicability record |
| `workflow/` | Workflow definition, candidate provider stub, tests for the rules-only path, the fallback and a workflow version change |
| `agent/` | Agent specification, prompt template, output schema, evaluation set skeleton |
| `tool/` | Tool definition with argument and result schemas, implementation stub, tests |
| `rule-set/` | Capability contract, rule set implementation stub composed from the generic building blocks, parameters, golden tests |
| `calculation-adapter/` | Adapter stub for a domain engine on scenario copies, with not-assessable handling |
| [`connector/`](connector/README.md) | Read connector stub and reusable tests for scope, change feed, read-back evidence, read-only credentials and stale versions |
| [`action-adapter/`](action-adapter/README.md) | Non-binding action stub with request (with a fixed expiry time), cancel and status by key; qualification checklist and reusable tests |
| `message-type/` | Payload schema, release contract, queue settings, refusal tests |
| `decision-type/` | Decision type configuration, hand-off template, read-back matching rule, protocol tests |
| `model-role/` | Role mapping per zone, client profile and model register entry with the pinned model version |
| `evaluation-set/` | Case families with cases, twins and failure cases; expected and forbidden outcomes; mandatory cases; targets with tolerances; the decision method |

---

Reviewed and curated with the help of AI.
