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
- Change feeds consumed by `workflow-host` through its labelled inbox
- Reference and sender validation for candidate intake
- Read-back for reconciliation, with commit time, author and versions of each candidate

## Sample connector

The sample reads `sample.record` and `sample.change` using a read-only database
identity. Queries select object IDs and apply the organisational unit, data
class and restrictions in the supplied access scope. Results include provenance
and labels. The feed returns the changes after a position in bounded batches
(500 by default), in position order, including older source versions for the
consumer to report rather than apply. The workflow host consumes complete feed batches for signal intake and advances
the opaque feed position only after the labelled changes are stored in its inbox.
Feed processing and the idempotent inbox belong to the consumer.

Read-back selects commits by hand-off reference or by objects and time window,
optionally constrained by author, never by field values. It returns all records
in every matching commit, grouped by commit reference. The sample
committer is a script that persons run under the database role `sample-committer`;
it is not an operation of the connector host. It records the login of the committing
person as the author and the database time of the commit transaction. Because the
role can also write the tables directly, the sample is not evidence of who committed;
a real system of record records the author itself.

## Internal API

All routes require an audience-bound Kubernetes service account bearer token.
The permission matrix is:

| Route | decision-service | tool-gateway | workflow-host |
| --- | --- | --- | --- |
| `POST /internal/v1/connectors/read` | Allowed | Allowed | Refused |
| `POST /internal/v1/connectors/changes` | Allowed | Allowed | Allowed |
| `POST /internal/v1/connectors/read-back` | Allowed | Refused | Refused |
| `POST /internal/v1/connectors/validate` | Refused | Allowed | Refused |

Other units are refused. `/healthz` and `/readyz` are unauthenticated. Requests
use the framework connector models: `read` accepts `query` and `scope`, `changes`
accepts `since`, `read-back` accepts `match`, and `validate` accepts
`{"objectIds":["..."],"sender":"..."}` with one to ten object identifiers. Validation
returns only each reference's existence, version, organisational unit and whether the
sender may report on it. It applies no access scope and never returns record fields.
Read-back returns committed
change contract fields, including all object versions and changed fields.

The permission matrix authorises each calling unit for its routes. Reads return only
the records that the access scope passed by the caller covers: the tool gateway
passes the scope of the run token that it verified, and the decision service passes
the scope that it recorded for the run or the approver
([access scope](../../../docs/04-agent-and-rules-framework.md#413-access-scope)).
The change feed returns object identifiers, versions, commit times, labels and any hand-off
reference, without field values. The read-back returns the changed fields of every candidate; only the
decision service calls it, under its own identity, and the Decision API applies the
access rules of each person to what it shows
([design rules](../../../docs/10-api-reference.md#101-design-rules)).
Validation is separate from the read interface and is called only by the tool gateway
under its own identity, for the workflow host's candidate validation.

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

When readiness fails, and again when the set of failing checks changes, the service
logs a `Readiness failed:` line with the names of the failing checks and the error
class of a check that raised. The line carries no configuration values, exception
messages or other content.

---

Reviewed and curated with the help of AI.
