# partner-exchange

Cloud-zone backend for the partner API, partitioned per partner.

| Item | Value |
| --- | --- |
| Zone | Cloud |
| May call | Exchange store partitions; the partner mailbox limited to that mailbox |
| Must not call | Exchange queues; Model endpoints; Other mailboxes |
| Guidance | [Partner API](../../../docs/10-api-reference.md#106-partner-api-cloud-zone) |

## Responsibilities

- Accept structured `sample-report` messages with references and text, without attachments.
- Return message status without internal detail.
- List unexpired requests in the caller's partition and accept or decline each request once.
- Derive the partner partition from the validated token's client application and the cloud partner directory, never from headers or request bodies.

## Configuration

| Setting | Purpose |
| --- | --- |
| `DATABASE_CONNECTION_STRING` | Connection to the cloud exchange database under the `partner-exchange` identity |
| `PARTNER_DIRECTORY_FILE` | Partner directory path; defaults to `config/exchange/partners.yaml` |
| `PARTNER_TOKEN_ISSUER` | Required issuer claim for partner app-only tokens |
| `PARTNER_TOKEN_AUDIENCE` | Required audience for the partner API |
| `PARTNER_JWKS_URL` | HTTPS JWKS endpoint used to verify token signatures |
| `CONFIG_DIRECTORY` | Exchange message catalogue path; defaults to `config` |
| `CONTRACTS_DIRECTORY` | Message schemas path; defaults to `contracts` |

Every request validates the bearer token, maps its `azp` or `appid` claim to a partner partition, and sets that partition on the database connection before any other SQL statement. The database row-level security predicate enforces the same partition on reads and writes. Partner headers are not used; extra body properties, including `partner`, fail validation. Missing required settings make readiness fail and protected routes return `authentication-failed`.

In Azure, Application Gateway WAF_v2 is the only public listener. It applies managed WAF rules, enforces strict mutual TLS for partner systems, and forwards the verified client certificate or thumbprint to API Management in a rewritten header. API Management validates the token issuer, audience and app role, matches the token's client application to the forwarded certificate, validates the request against the API schema, applies per-partner rate limits and quotas, and logs without payloads. Its virtual-network path reaches the HTTPS ingress of `partner-exchange` in the internal Container Apps environment. The service independently validates the app-only token and derives the partition again. The repository's Azure templates configure these gateway policies and ingress controls.

The deployed settings are `DATABASE_CONNECTION_STRING`, `CONFIG_DIRECTORY`, `PARTNER_DIRECTORY_FILE`, `PARTNER_TOKEN_ISSUER`, `PARTNER_TOKEN_AUDIENCE`, `PARTNER_JWKS_URL` and `OTEL_SDK_DISABLED`.

The service writes the submitted message and its `signal.received` cloud-ledger entry in one transaction. A request answer writes its transition, state, `action.accepted` or `action.refused` cloud-ledger entry, and `partner-report` outbox entry in one transaction. It does not call exchange queues or model endpoints; the relay dispatches reports and cloud intake screens and extracts stored messages.

When readiness fails, and again when the set of failing checks changes, the service logs a `Readiness failed:` line with the names of the failing checks and the error class of a check that raised. When its configuration does not load, it logs a `Configuration load failed:` line with the loading step and the error class. Neither line carries configuration values, exception messages or other content.

---

Reviewed and curated with the help of AI.
