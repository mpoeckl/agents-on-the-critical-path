# Templates

Copy-and-adapt templates for every extension point of the framework. Each template contains the files to fill in, the tests that must pass and the approval that is required. Planned for the implementation phase ([extending the framework](../docs/11-extending-the-framework.md)).

| Template | Content |
| --- | --- |
| `use-case-canvas.md` | The questions a use case answers before any code is written |
| `agent/` | Agent specification, prompt template, output schema, evaluation set skeleton |
| `tool/` | Tool definition with argument and result schemas, implementation stub, tests |
| `rule-set/` | Capability contract, rule set implementation stub composed from the generic building blocks, parameters, golden tests |
| `calculation-adapter/` | Adapter stub for a domain engine on scenario copies, with not-assessable handling |
| `connector/` | Read connector stub with read, change feed and read-back, and a read-only check |
| `action-adapter/` | Non-binding action stub with request, cancel and status by key; qualification checklist |
| `message-type/` | Payload schema, release contract, queue settings, refusal tests |
| `decision-type/` | Decision type configuration, hand-off template, read-back matching rule, protocol tests |
| `model-role/` | Role mapping per zone and model register entry |
| `evaluation-set/` | Case, twin and failure case structure with expected outcomes |

---

Reviewed and curated with the help of AI.
