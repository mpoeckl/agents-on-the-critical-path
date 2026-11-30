# connector-host

Reads systems of record: queries, change feeds and read-back of committed changes.

| Item | Value |
| --- | --- |
| Zone | Local |
| May call | Read interfaces of systems of record |
| Must not call | Any write or commit interface |
| Guidance | [Adding a system-of-record connector](../../../docs/11-extending-the-framework.md#116-adding-a-system-of-record-connector) |

## Responsibilities

- Read connectors behind the connector interface
- Change feeds through an inbox
- Read-back for reconciliation, with commit time, author and versions of each candidate

Planned for the implementation phase; the hello-world behaviour is described in the [implementation plan](../../../docs/15-implementation-plan.md#155-services-and-their-hello-world-behaviour).

---

Reviewed and curated with the help of AI.
