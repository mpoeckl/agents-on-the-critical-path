# Hello-world sample

The hello-world sample proves that the framework works end to end. It contains no use-case logic. Planned for the implementation phase ([implementation plan](../../docs/15-implementation-plan.md#156-hello-world-flow)).

| Element | Purpose |
| --- | --- |
| `hello-intake` agent | Cloud zone, R0: extracts a candidate event from a sample partner message; no tools |
| `hello-explorer` agent | Local zone, R1: reads a sample record, searches a sample guidance index, nominates options, explains the ranking |
| `hello-limits` rule set | Checks a value against a limit: pass, warning, fail or not assessed |
| Sample connector | Table-backed read connector with change feed and read-back |
| Sample action adapter | Table-backed non-binding action with request, cancel and status by key |
| Sample message types | One message type per direction, with a release contract for the outbound type |
| `hello-decision` decision type | Routing, validity, hand-off and read-back configuration |

A script stands for the system of record's own interface when a person commits the approved change; it never runs under a workload identity.

---

Reviewed and curated with the help of AI.

