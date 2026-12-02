# Notification channel template

Implement `notification_service.channels.NotificationChannel` in the cloud
notification service only, following sections 11.1 and 8.3. `GraphChannel` is an
interface template: it fails closed with `ContentFreeError("channel-unavailable")`
and has no Graph dependency or network effect. The reference sample uses
`LogChannel`; Microsoft Graph remains adopter work under section 15.7.

## Payload and delivery rules

- Accept the immutable `Notification` routing envelope. Do not fetch decision
  content, interpret instructions in it, or add content to a notification.
- Send only the cloud-composed link with fixed, content-free text
  `notification.requested`. Treat recipient addresses as transport routing,
  not message text. Do not copy recipient or link values to telemetry.
- `LogChannel` records only the fixed text, `message_id` and `decision_id`.
  It does not record even the link.
- Resolve roles to recipients in the cloud only, using cloud-owned identity
  configuration. Do not accept local-zone addresses or role resolution as
  authority to send.
- Use `delivery.deliver_next` to enforce the original deadline before sending.
  Expired requests and expired retries must never reach the channel. Report
  channel failures with `ContentFreeError("channel-unavailable")`, without
  response bodies, recipient addresses or links, so the worker can retry within
  its bounded retry policy. A retry must not extend expiry.

## Permissions and approval

Use Microsoft Entra authentication with a managed identity or workload identity
federation, not embedded credentials. For e-mail, grant send rights for one
notification mailbox only through Exchange Online role-based access control for
applications (`Application Mail.Send`); do not grant tenant-wide mailbox access.
For Teams, install the Teams app for each recipient and obtain the application
permission `TeamsActivity.Send`, or use the per-user resource-specific consent
permission `TeamsActivity.Send.User` where applicable. Choose the least privilege
route and obtain the required administrator or resource-owner consent. Reach
Graph outbound through the cloud firewall under section 8.3.

Security and the use-case owner must approve the channel, its fixed text,
recipient resolution, permissions and expiry behaviour before deployment.
Qualify any real Graph implementation and its permission configuration in the
adopter environment; no live Graph calls are part of these sample tests.

## Reusable tests

Supply a fresh `channel` fixture implementing `ChannelHarness` from
`test_notification_channel.py`, then subclass `TestNotificationChannelContract`.
Its `adapter` must call the actual implementation, not a replacement that
manufactures the expected payload. Capture the real transport payload or log
records in `payloads`, normalised to `text` and `link` for external channels or
`text`, `message_id` and `decision_id` for the log channel. Capture every adapter
invocation in `attempts`, and set `log_only` only for `LogChannel`.

The harness's `fail_next` switch injects one content-free transport failure.
Its `deliver(notification, now=...)` method must run the real `deliver_next`
with controlled time and persistent test storage, keeping the same request and
retry state between calls. It may replace SQL claim helpers for an isolated
unit test, but must not replace the worker or bypass the actual adapter.
The repository binding in
`tests/unit/templates/test_notification_channel_template.py` demonstrates this
pattern without SQL containers. Tests cover link-only fixed text, no send at
expiry, failure and retry, and expiry while waiting for retry.

---

Reviewed and curated with the help of AI.
