# partner-exchange

Cloud-zone backend for the partner API, partitioned per partner.

| Item | Value |
| --- | --- |
| Zone | Cloud |
| May call | Exchange store partitions; its partner mailbox |
| Must not call | Exchange queues; Model endpoints; Other mailboxes |
| Guidance | [Partner API](../../../docs/10-api-reference.md#106-partner-api-cloud-zone) |

## Responsibilities

- Accept structured `sample-report` messages with references and text, without attachments.
- Return message status without internal detail.
- Serve partner requests and responses as implemented by the corresponding work package.
- Derive the partner partition from the validated token's client application and the cloud partner directory, never from headers or request bodies.

## Configuration

| Setting | Purpose |
| --- | --- |
| `DATABASE_CONNECTION_STRING` | Connection to the cloud exchange database under the `partner-exchange` identity |
| `PARTNER_DIRECTORY_FILE` | Partner directory path; defaults to `config/exchange/partners.yaml` |
| `PARTNER_TOKEN_ISSUER` | Required issuer claim for partner app-only tokens |
| `PARTNER_TOKEN_AUDIENCE` | Required audience for the partner API |
| `PARTNER_JWKS_URL` | HTTPS JWKS endpoint used to verify token signatures |

Every request validates the bearer token, maps its `azp` or `appid` claim to a partner partition, and sets that partition on the database connection before any other SQL statement. The database row-level security predicate enforces the same partition on reads and writes. Partner headers are not used; extra body properties, including `partner`, fail validation. Missing required settings make readiness fail and protected routes return `authentication-failed`.

In Azure, Application Gateway WAF_v2 is the only public listener. It applies managed WAF rules, enforces strict mutual TLS for partner systems, and forwards the verified client certificate or thumbprint to API Management in a rewritten header. API Management validates the token issuer, audience and app role, matches the token's client application to the forwarded certificate, validates the request against the API schema, applies per-partner rate limits and quotas, and logs without payloads. Its virtual-network path reaches the HTTPS ingress of `partner-exchange` in the internal Container Apps environment. The service independently validates the app-only token and derives the partition again. These Azure gateway policies and ingress controls are implemented in M6.

The service writes the submitted message and its `signal.received` cloud-ledger entry in one transaction. It does not call exchange queues or model endpoints; cloud intake screens and extracts the stored message.

---
Reviewed and curated with the help of AI.
