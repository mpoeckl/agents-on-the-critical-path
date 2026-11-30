# evaluation-runner

Runs evaluation sets through the agent and the rules-only flow.

| Item | Value |
| --- | --- |
| Zone | Local |
| May call | Evaluation copies of data; Model endpoints; Tool gateway and run registration of its environment, with run tokens of that environment |
| Must not call | Action interfaces; Hand-offs; Production stores |
| Guidance | [Evaluation and governance](../../../docs/14-evaluation-and-governance.md) |

## Responsibilities

- Cases, twins and failure cases
- Basic measures and a comparison with the rules-only flow
- Runs without action tools and without hand-offs
- The evaluation gate and the evaluation report ([evaluation gate](../../../docs/14-evaluation-and-governance.md#145-release-gate))

Planned for the implementation phase; the hello-world behaviour is described in the [implementation plan](../../../docs/15-implementation-plan.md#155-services-and-their-hello-world-behaviour).

---

Reviewed and curated with the help of AI.
