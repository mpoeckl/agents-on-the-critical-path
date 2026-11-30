# Hello-world sample

The hello-world sample demonstrates the framework end to end. It contains no use-case logic. Planned for the implementation phase ([implementation plan](../../docs/15-implementation-plan.md#156-hello-world-flow)).

| Element | Purpose |
| --- | --- |
| `hello-intake` agent | Cloud zone, R0: extracts a candidate event from a sample partner message; no tools |
| `hello-explorer` agent | Local zone, R1: reads a sample record, searches a sample guidance index, nominates options, explains the ranking |
| `hello-limits` rule set | Checks a value against a limit: pass, warning, fail or not assessed |
| Sample connector | Table-backed read connector with change feed and a read-back that returns commit time, author and versions |
| Sample action adapter | Table-backed non-binding action with request (fixed expiry time), cancel and status by key, deduplicated by key |
| Sample message types | Inbound `org.example.exchange.candidate-event.v1` and `org.example.exchange.partner-report.v1` (the partner's answer, final states and the periodic report of the sample requests); outbound `org.example.exchange.partner-request.v1`, a request with `expiresat` that carries a released reference and that the partner answers through the partner API, with its release contract |
| `hello-decision` decision type | Routing, validity, hand-off and read-back configuration |
| `hello-request` workflow definition | Binds the trigger `org.example.exchange.candidate-event.v1`, a check of references and sender against the sample record, `list_hello_options`, `hello-explorer`, `hello-limits` and `hello-decision`; without `hello-explorer`, it runs as the rules-only flow (comparator and fallback) |
| `list_hello_options` candidate provider | Lists the options of the sample catalogue for the rules-only flow and the fallback |
| `hello-v1` evaluation set | Four synthetic case families with expected and forbidden outcomes, including a mandatory stop ([basic tests](../../docs/15-implementation-plan.md#157-basic-tests)) |
| Use-case canvas | The canvas of the sample; its applicability record states that the sample uses synthetic data only and makes no compliance claim |

A script stands for the system of record's own interface when a person commits the approved change; it never runs under a workload identity.

---

Reviewed and curated with the help of AI.
