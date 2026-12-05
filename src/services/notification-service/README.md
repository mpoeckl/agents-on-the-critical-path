# notification-service

Tells a person that a decision waits, with a link and no content.

| Item | Value |
| --- | --- |
| Zone | Cloud |
| May call | Send Teams activity feed notifications and e-mail, containing a link only, through Microsoft Graph |
| Must not call | Mailbox content; Decision content |
| Guidance | [Building blocks](../../../docs/03-logical-architecture.md#34-building-blocks) |

## Responsibilities

- Reads only notification requests applied by the cloud exchange relay. Never reads
  decision content or mailbox content.
- Delivers the oldest due pending request through the log channel. The link is
  composed here as `<NOTIFICATION_LINK_BASE>/decisions/<decision ID>`; no URL
  crosses the boundary.
- Expires requests at `expires_at` without sending. Failed sends increment
  `attempts`, retry after 60 seconds and become `failed` after five attempts.
- Logs a fixed message with message and decision IDs only, never the recipient
  or link. No notification audit event is defined.

## Settings and operation

| Setting | Meaning |
| --- | --- |
| `DATABASE_CONNECTION_STRING` | Cloud database under the `notification-service` identity; use Microsoft Entra authentication outside Tier 0 |
| `NOTIFICATION_LINK_BASE` | Required HTTPS base URL without credentials, query or fragment |
| `NOTIFICATION_CHANNEL` | `log` by default; all other values, including `graph`, fail readiness |
| `DELIVERY_INTERVAL_SECONDS` | Positive finite polling interval, default `2` |
| `DATABASE_LOGIN_TIMEOUT_SECONDS` | Positive database login timeout, default `5` |

With no settings the service provides health endpoints only and starts no loop.
Partial or invalid settings fail readiness and start no loop. `/readyz` checks
the database connection and settings. There is no business ingress; disable
Container Apps ingress as required by section 8.3.

The worker drains due requests, then waits for the polling interval. SQL
`UPDLOCK, READPAST` selects the oldest request in a short transaction. A
session-owned application lock serialises sends across workers without keeping
a transaction open during channel calls. Successful sends become `delivered`
with `delivered_at`. The worker finishes an in-flight call before shutdown.

Successful requests are not sent again in normal operation. A process or
database failure after a channel accepts the notification but before the
delivery commit can cause a repeat. An adopter requiring deduplication across
that failure window must use the message ID as the channel's idempotency key.

## Channel extension

`channels.py` defines frozen `Notification` routing data and
`NotificationChannel.send(notification) -> None`. Failures raise
`ContentFreeError("channel-unavailable")` without external exception content.
The hello-world `LogChannel` records identifiers only.

The [notification channel template](../../../templates/notification-channel/)
contains a fail-closed `GraphChannel` stub and reusable qualification tests.
An adopter resolves recipient roles to people in the cloud zone, sends fixed
text and the link only, and obtains approval from security and the use-case
owner (section 11.1).

For Microsoft Graph (section 8.3), e-mail uses one sending mailbox with send
rights scoped to that mailbox through application RBAC in Exchange Online,
without mailbox read rights. Teams activity feed notifications use a Teams app
installed for each recipient, with the application permission for activity feed
notifications or resource-specific consent per user.

Microsoft Graph delivery, Azure permissions, role-to-person resolution and
local-zone notification requests are not exercised. This is the section 15.5
Tier 0 behaviour, not an additional section 15.7 acceptance-matrix row.

When readiness fails, and again when the set of failing checks changes, the service
logs a `Readiness failed:` line with the names of the failing checks and the error
class of a check that raised. When its configuration does not load, it logs a
`Configuration load failed:` line with the loading step and the error class. Neither
line carries configuration values, exception messages or other content.

---

Reviewed and curated with the help of AI.
