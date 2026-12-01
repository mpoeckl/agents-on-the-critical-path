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

## Sample connector

The sample reads `sample.record` and `sample.change` using a read-only database
identity. Queries select object IDs and apply the organisational unit, data
class and restrictions in the supplied access scope. Results include provenance
and labels. The feed returns every change in position order, including older
source versions for the consumer to report rather than apply. Feed processing
and its idempotent inbox belong to the consumer.

Read-back selects commits by hand-off reference or by objects and time window,
optionally constrained by author, never by field values. It returns all records
in every matching commit, grouped by commit reference. The separate sample
committer is a person-operated script with a separate database role, not a
connector-host operation. It records the original SQL login, but direct writes
under that role can bypass the script; its author and timestamp are not
tamper-proof, production-grade evidence.

## Internal API

All routes require an audience-bound Kubernetes service account bearer token.
The permission matrix is:

| Route | decision-service | tool-gateway |
| --- | --- | --- |
| `POST /internal/v1/connectors/read` | Allowed | Allowed |
| `POST /internal/v1/connectors/changes` | Allowed | Allowed |
| `POST /internal/v1/connectors/read-back` | Allowed | Refused |

Other units are refused. `/healthz` and `/readyz` are unauthenticated. Requests
use the framework connector models: `read` accepts `query` and `scope`, `changes`
accepts `since`, and `read-back` accepts `match`. Read-back returns committed
change contract fields, including all object versions and changed fields.
The permission matrix authorises routes, not individual records. In the intended
design, connector-host applies the scope supplied on reads, tool-gateway passes
the scope of the run token it verified, and decision-service passes the scope
recorded for the run or approver. The sample does not independently verify the
scope supplied to `read`, and the feed and read-back have no per-record scope
filter. They can expose all sample changes to authorised callers. Use only
synthetic data and trusted services; a production integration must resolve and
enforce trusted scope for every operation before exposing protected source data.

## Configuration

Start with `python -m connector_host`. `PORT` defaults to 8000.
`DATABASE_CONNECTION_STRING` supplies the database connection at runtime and
`DATABASE_LOGIN_TIMEOUT_SECONDS` defaults to 5. Use a read-only identity and
an appropriate identity-based authentication mode. If no database is
configured, the process starts and readiness succeeds, but connector operations
cannot read records.

`CONNECTOR_AUDIENCE` is the TokenReview audience and
`CONNECTOR_SERVICE_ACCOUNTS` is a JSON object mapping full Kubernetes service
account names to deployment unit names. Both must be set to enable internal
authentication. The TokenReview endpoint uses `KUBERNETES_SERVICE_HOST` and
`KUBERNETES_SERVICE_PORT`. `KUBERNETES_API_TOKEN_PATH` and
`KUBERNETES_CA_PATH` optionally override the projected API token and CA paths.
Without authentication configuration, internal routes fail closed.

---

Reviewed and curated with the help of AI.
