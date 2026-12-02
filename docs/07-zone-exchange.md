# 7. Zone exchange

This document defines the communication between the local zone and the cloud zone: the transport, the queues, the message envelope, the controls on both paths, the release contract, the delivery guarantees and the handling of failures.

## 7.1 Rules

- The local zone opens every connection. No component of the cloud zone has a network path or credentials to open a connection into the local zone.
- Only allowlisted message types cross the boundary. Each type has a JSON schema and a direction; each outbound type also has a release contract.
- Outbound messages carry only released values: opaque references, released codes, dates, quantities and enumerations. No free text, no internal identifiers of protected objects, no document references.
- Inbound messages are untrusted input. They become events only after their references and sender are checked against a system of record in the local zone; the facts they report stay reports of the sender.
- Each zone commits locally. No transaction spans the zones. Delivery is asynchronous and at least once; receivers are idempotent.
- Every transfer and every refusal is recorded in the decision log; a refusal raises a security event. A security event consists of the audit record of the refusal (`exchange.refused`, and `release.refused` for a refusal by a release check) and a content-free security signal in the telemetry of the zone, which security operations receive ([section 9.8](09-security.md#98-security-operations)).

## 7.2 Topology

![Zone exchange](images/zone-exchange.svg)

| Element | Realisation |
| --- | --- |
| Transport | Azure Service Bus Premium in the cloud zone, with a private endpoint and public network access disabled |
| Network path | ExpressRoute private peering from the operator's data centres to the virtual network that holds the private endpoint; a site-to-site VPN is an alternative |
| Protocol | AMQP over TLS (port 5671, or 443 with WebSockets where a proxy requires it) |
| Local endpoint | The `boundary-gateway` deployment unit, the only local workload with an identity for the exchange |
| Cloud endpoint | The `exchange-relay` deployment unit with a managed identity |
| Name resolution | The private DNS zone of Service Bus, resolved from the local zone through a DNS forwarder or the Azure DNS Private Resolver |

## 7.3 Queues

One queue per message type and direction. Queue names start with the direction:

- `l2c-<message-type>`: local to cloud. The boundary gateway sends; the exchange relay receives.
- `c2l-<message-type>`: cloud to local. The exchange relay sends; the boundary gateway receives.

| Setting | Configuration |
| --- | --- |
| Duplicate detection | On. Service Bus discards a known `MessageId` within its detection window (at most 7 days); the receiver's inbox discards repeats after longer outages ([section 7.9](#79-delivery-guarantees-and-ordering)) |
| Sessions | On for message types whose order matters within a case or partner; the session ID is the case or partner partition |
| Maximum delivery count | Small (for example 5 to 10); then the message moves to the dead-letter queue. It applies only until the receipt has committed ([section 7.6](#76-inbound-path-cloud-to-local)) |
| Time to live | Requests: their remaining validity (`expiresat` minus the time of sending), set by the dispatcher. Other message types: longer than the longest tolerated link outage. Expired messages are dead-lettered |
| Lock duration | Service Bus allows at most 5 minutes; the receipt transaction is short, because validation and processing run after the receipt has been committed |
| Authorisation | Microsoft Entra ID only; shared access keys disabled. Data Sender and Data Receiver roles assigned per queue, not per namespace |
| Encryption | Customer-managed keys where the data class requires them |

## 7.4 Message envelope

Messages use the structured mode of the CloudEvents 1.0 specification, so that the envelope is independent of the transport. Extension attributes carry the data class, the release contract and the identifiers of the protocol.

| Attribute | Content |
| --- | --- |
| `specversion` | `1.0` |
| `id` | Message ID, unique per `source`; also the Service Bus `MessageId` for duplicate detection, except for a resubmitted dead letter ([section 7.10](#710-failure-handling)) |
| `type` | Message type and major version, for example `org.example.exchange.partner-request.v1` |
| `source` | Sending zone and deployment unit |
| `time` | Time of the state change that produced the message |
| `datacontenttype` | `application/json` |
| `dataschema` | Identifier of the JSON schema of `data` |
| `dataclass` | Data class of the content, for example `DC2` |
| `releasecontract` | Release contract and version (outbound messages only) |
| `correlationid` | Correlation ID of the case; also the Service Bus `CorrelationId` |
| `idempotencykey` | Key of the business operation, where the message reports or requests an action |
| `sequence` | Sequence number per action or per partner partition, where order matters |
| `expiresat` | Requests only: end of the business validity (UTC), taken from the decision, hand-off or action and never extended. A request asks the receiver to act, for example a request to a partner or a notification request; cancellations, reports and reference data carry none |
| `data` | The payload, validated against `dataschema` |

```json
{
  "specversion": "1.0",
  "id": "msg-01J9Z7Q8W2",
  "type": "org.example.exchange.partner-request.v1",
  "source": "urn:zone:local:boundary-gateway",
  "time": "2026-11-30T10:02:11Z",
  "datacontenttype": "application/json",
  "dataschema": "urn:schema:partner-request:1",
  "dataclass": "DC2",
  "releasecontract": "partner-request@1",
  "correlationid": "cor-7Q2M",
  "expiresat": "2026-12-01T10:00:00Z",
  "data": {
    "requestRef": "ref-4K9P",
    "partner": "partner-017",
    "code": "C-12",
    "value": 2,
    "dueDate": "2026-12-04"
  }
}
```

The envelope is limited in size. Receivers refuse unknown types, versions and attributes, a type that does not belong to the queue, and a `time` later than the time of receipt plus the future-time tolerance. They validate `data` against their own copy of the schema of the type and version; `dataschema` must name that schema and is never resolved. Validation errors never echo content from the refused message.

## 7.5 Outbound path (local to cloud)

| Step | Control |
| --- | --- |
| 1 Check before commit | The producing service takes each released field from the source that the release contract names, and runs schema validation and the release check on the outgoing message. A refused message is never written; the producing state change is refused or moves to a defined refusal state |
| 2 Write | The state change, its audit record, the references it releases and the outgoing message with its recipient are written in one local transaction; the message goes to the outbox |
| 3 Dispatch | The boundary gateway reads the outbox. Order applies per session key: messages of one session are sent in order, and a message that fails blocks only its own session. A request whose `expiresat` has passed is not sent; it is closed and recorded as `exchange.expired` |
| 4 Schema validation | Type, version, structure, data types and size against the JSON schema of the type, checked again by the gateway |
| 5 Release check | The release contract, checked again by the gateway: released fields, permitted values and code lists, permitted combinations, resulting data class. Every released reference must be recorded for the recipient of the outbox entry, and a partner field must name that recipient. A message can be valid against its schema and still be refused |
| 6 Send | To the `l2c` queue of the type, with message ID and, where ordered, the session ID |
| 7 Record | `exchange.sent`, or `exchange.refused` with a security event; a refused message never leaves the zone |

Schema validation and the release check are separately coded and tested controls ([ADR-0012](adr/ADR-0012-release-contract.md)). The producer's check prevents state that cannot be sent; the gateway's check is the boundary control.

The dispatcher runs as a single active instance per zone, with leader election through a lease in the database; on a standby cluster it runs with zero replicas. The outbox keeps a message until Service Bus has accepted it, and sent entries are kept for a replay window. A replay sends the original message ID again and passes the dispatch checks, including expiry.

## 7.6 Inbound path (cloud to local)

| Step | Control |
| --- | --- |
| 1 Receive | Peek-lock from the `c2l` queue |
| 2 Envelope and schema | The checks of [section 7.4](#74-message-envelope). A refused message is recorded as `exchange.refused` with the hash of the message, not its content, and raises a security event |
| 3 Duplicate check | The inbox records `source`, `id` and the hash of each message. A known ID with the same hash is completed without effect; a known ID with another hash is refused as a conflict and raises a security event |
| 4 Commit the receipt | The boundary gateway writes the inbox entry with the label of the message (its data class and access restrictions, which no unit can change afterwards), the message as an evidence item and the `exchange.received` audit record in one transaction, then completes the message on the queue |
| 5 Hand-over | The workflow host takes candidate events and partner reports from the inbox as untrusted input, passed to models only as data; the boundary gateway processes action reports and periodic state reports of the cloud zone itself |
| 6 Validation | Validation runs after the receipt, never under a queue lock. References that the local zone released (opaque references and action keys) resolve only through the references released to the reporting partner partition; one that does not resolve is refused and raises a security event. The object references of a candidate event are checked against the system of record by the validation of its workflow definition. Only a validated event starts or updates a case ([untrusted content](04-agent-and-rules-framework.md#411-untrusted-content)) |

**Processing the inbox.** An inbox entry is `received`, `applied`, `rejected` or `dead-lettered`. One local transaction writes the effect of an entry, its audit records and its new status, and changes the status only while the entry is still `received`. An entry therefore takes effect at most once, even after a crash or a lost lease. Entries of one session are processed one at a time, in the order of receipt. A failed attempt is retried with back-off; after the maximum processing attempts the entry becomes `dead-lettered`, is recorded as `exchange.dead-lettered` and raises an alert. Signal intake writes the changes of the change feeds of `connector-host` into the same inbox, each with the label of its changed record ([system-of-record connector](11-extending-the-framework.md#116-adding-a-system-of-record-connector)). The exchange relay applies the same rules in the cloud zone.

Reports of transitions that happened in the cloud zone (for example the state of a partner-side hold) are appended to the decision log once, keyed by idempotency key and report sequence number, as reports of the cloud zone (`zone: cloud`) with the actor and time (`occurredAt`) as reported. A report applies only to an action that the local zone sent for the same partner partition; any other report is refused and raises a security event.

## 7.7 Release contract

The release contract states what may leave the local zone for each outbound message type. The data owner approves it, together with any function that controls the release of data (for example export control); the configuration pipeline releases it. A release contract has a version of its own, independent of the major version of its message type.

| Element | Content |
| --- | --- |
| Message type and version | The type the contract applies to |
| Released fields | Each field with its kind (opaque reference, released code with its code list, number with range, date or date window, enumeration) and, by default, its source: the attribute of the producing record that it is taken from |
| Forbidden content | Free text, internal identifiers of protected objects, document references, attachments |
| Permitted combinations | Field combinations that may appear together, and those that may not |
| Recipients | Partner partitions or cloud components that may receive the message. The recipient of each message comes from the producing record, never from the message |
| Resulting data class | The class of the message content in the cloud zone |
| Approvers and validity | Who approved the contract; review date |
| Volume limits | Maximum number of messages per type and recipient and period |

**Released references.** The local zone issues every opaque reference and action key that it sends out, and records each with the local object, the recipient partition and the message type. The release check refuses a reference that is not recorded or that was recorded for another recipient, and inbound messages resolve released references only through these records. Released references are random, so that they reveal nothing about internal objects.

Both checks apply the same contract, so a contract that releases too much passes both; the data owner's review addresses that risk. Volume limits and a periodic review of what has been released limit what a recipient can infer from many messages together.

```yaml
# Illustrative release contract for the sample message type of the reference implementation
release_contract: partner-request
version: 1
direction: local-to-cloud
schema: urn:schema:partner-request:1
resulting_data_class: DC2
recipient: request.partner        # from the producing record, never from the message
fields:
  requestRef: { kind: opaque-reference, source: request, released_to: recipient }
  partner:    { kind: code, code_list: released-partners, source: request.partner }
  code:       { kind: code, code_list: released-codes, source: request.code }
  value:      { kind: integer, minimum: 1, maximum: 100, source: request.quantity }
  dueDate:    { kind: date, window_days: 30, source: request.dueDate }
forbidden: [free-text, internal-identifiers, document-references, attachments]
volume_limit: { per_recipient_per_day: 200 }
approved_by: [data owner, export control]
review_by: 2027-06-30
```

## 7.8 Message type catalogue

The reference implementation will ship the sample types of the [hello-world sample](../samples/hello-world/README.md). A real deployment defines its own catalogue with the same structure.

| Direction | Typical message types | Typical class |
| --- | --- | --- |
| Local to cloud | Reference data (released code lists; the partner directory with the client applications, groups and sender domains of each partner); requests to partners; decision outcomes for partner-side items; status notices for partner messages (received, accepted, rejected) without internal detail; notification requests (recipient role, decision ID, deadline), whose link the notification service composes from its own configuration | DC1 or DC2 |
| Cloud to local | Candidate events extracted from partner messages; intake status notices without content; partner reports and action reports; periodic state of partner-side items, open or closed within the reconciliation horizon, with their transitions | DC1 or DC2, untrusted |

## 7.9 Delivery guarantees and ordering

- **At least once.** The outbox keeps a message until Service Bus has accepted it; Service Bus keeps it until the receiver has committed the receipt and completed it. A message can arrive more than once; the inbox discards duplicates.
- **Identities.** `source` and `id` identify a message. The dispatcher sends it with `id` as `MessageId`, also on retries and replays, and a changed message is a new message with a new `id`. Where a message carries an idempotency key, its effect applies once per key, for reports once per key and report sequence number. The inbox keeps its entries for the replay horizon and refuses older messages; reconciliation recovers what they reported.
- **Ordering.** Where order matters, messages of one case or partner travel in one session, and order applies per session only. Every event carries its source version or time stamp; an event older than the last applied version of the same object is recorded but not applied.
- **Reconciliation between the zones.** By default, the cloud zone periodically reports every partner-side item that is open or that reached a final state within the reconciliation horizon, with all its transitions. The local zone appends the transitions it has not recorded as late entries with their original time stamps; it never derives a transition from a state alone. An item whose state still differs, or that the decision log shows as open while the report no longer lists it, goes to the escalation owner of the decision type as outcome unknown: the boundary gateway marks the item, and the decision service routes it.

## 7.10 Failure handling

| Failure | Behaviour |
| --- | --- |
| Link or private endpoint unavailable | Outbound messages wait in the outbox; partner-facing functions pause; local decisions continue. The gateway retries with back-off and reports outbox age as a metric |
| Service Bus unavailable or throttled | As above; the cloud zone keeps messages in its own outbox |
| Schema or release refusal | Refused by the producer: the state change is refused or moves to a defined refusal state. Refused by the gateway: the message stays in the outbox, blocks only its session and raises a security event |
| Poison message inbound | Before the receipt has committed: after the maximum delivery count the message moves to the dead-letter queue. After it: after the maximum processing attempts the inbox entry becomes `dead-lettered` |
| Dead letters | Every new dead letter raises an alert. Only platform operations read and resubmit dead letters, which keep their content; each is resubmitted or closed with a recorded reason within the dead-letter close period. A resubmitted message keeps its `id` but gets a new `MessageId`; the receiver checks it like any other message, including duplicates and expiry |
| Request expired | At dispatch, at receipt or on resubmission: not sent or not applied, and recorded as `exchange.expired`; no security event. Both zones apply this rule |
| Unknown type or version | Refused and recorded by hash; no content is logged |
| Token of the gateway identity expired and Entra ID unreachable | Exchange pauses; the local zone continues; messages resume when a token can be obtained |
| Duplicate | Completed without effect; recorded as `exchange.duplicate` |

**Parameters.** The values are defaults that an adopting organisation may change.

| Parameter | Meaning | Default |
| --- | --- | --- |
| Future-time tolerance | How far the `time` of a message may lie after its receipt | 5 minutes |
| Maximum processing attempts | Attempts before an inbox entry becomes `dead-lettered` | 5 |
| Dead-letter close period | Time within which a dead letter is resubmitted or closed | 14 days |
| Reconciliation horizon | How long items in a final state stay in the periodic report | 14 days |
| Replay horizon | How long the inbox keeps entries; longer than the outbox replay window, the longest tolerated link outage and the dead-letter close period together | About 30 days |

## 7.11 Schema evolution

- Additive, optional fields keep the major version. Because receivers refuse unknown attributes, the receiver's schema is updated before any sender uses a new optional field.
- A breaking change is a new major version of the message type. During a transition, both versions are accepted, and each has its own release contract.
- Schemas, release contracts and code lists are versioned in the configuration repository and released through the pipeline ([deployment and operations](13-deployment-and-operations.md)).

## 7.12 Security of the exchange

| Control | Realisation |
| --- | --- |
| Authentication, local zone | Microsoft Entra application with a certificate from the operator's PKI; workload identity federation on new clusters once generally available on AKS enabled by Azure Arc ([ADR-0013](adr/ADR-0013-local-workload-identity.md)) |
| Authentication, cloud zone | Managed identity of the exchange relay |
| Authorisation | Azure Service Bus Data Sender or Data Receiver per queue; the gateway can send only to `l2c` queues and receive only from `c2l` queues |
| Message origin | The queue authenticates the sender: only the exchange relay may send to `c2l` queues, and only the boundary gateway to `l2c` queues. By default, messages are not signed; an organisation that must verify the origin of a message beyond the queue adds signed envelopes |
| Network | Private endpoint; public network access disabled; the local firewall allows the endpoint's address and ports, and the Microsoft Entra ID token endpoint through the proxy for the gateway's credential |
| Keys | Shared access keys disabled on the namespace |
| Negative tests | A connection attempt from the cloud zone to the local zone fails; access to the public endpoint is refused at the protocol level, not only at the network level |

---

Reviewed and curated with the help of AI.
