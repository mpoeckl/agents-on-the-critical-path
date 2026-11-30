# 7. Zone exchange

This document defines the communication between the local zone and the cloud zone: the transport, the queues, the message envelope, the controls on both paths, the release contract, the delivery guarantees and the handling of failures.

## 7.1 Rules

- The local zone opens every connection. No component of the cloud zone has a network path or credentials to open a connection into the local zone.
- Only allowlisted message types cross the boundary. Each type has a JSON schema and a direction; each outbound type also has a release contract.
- Outbound messages carry only released values: opaque references, released codes, dates, quantities and enumerations. No free text, no internal identifiers of protected objects, no document references.
- Inbound messages are untrusted input. They become events only after validation against a system of record in the local zone.
- Each zone commits locally. No transaction spans the zones. Delivery is asynchronous and at least once; receivers are idempotent.
- Every transfer and every refusal is recorded in the decision log; a refusal raises a security event.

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
| Duplicate detection | On; the message ID is the idempotency key of the message. Service Bus keeps the detection window to at most 7 days; duplicates after longer outages are discarded by the receiver's inbox |
| Sessions | On for message types whose order matters within a case or partner; the session ID is the case or partner partition |
| Maximum delivery count | Small (for example 5 to 10); then the message moves to the dead-letter queue |
| Time to live | Per message type, shorter than the business validity of the content; expired messages are dead-lettered |
| Lock duration | Service Bus allows at most 5 minutes; the receipt transaction is short, because validation and processing run after the receipt has been committed |
| Authorisation | Microsoft Entra ID only; shared access keys disabled. Data Sender and Data Receiver roles assigned per queue, not per namespace |
| Encryption | Customer-managed keys where the data class requires them |

## 7.4 Message envelope

Messages use the structured mode of the CloudEvents 1.0 specification, so that the envelope is independent of the transport. Extension attributes carry the data class, the release contract and the identifiers of the protocol.

| Attribute | Content |
| --- | --- |
| `specversion` | `1.0` |
| `id` | Message ID; also the Service Bus `MessageId` for duplicate detection |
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
  "data": {
    "requestRef": "req-4K9P",
    "partner": "partner-017",
    "code": "C-12",
    "value": 2,
    "dueDate": "2026-12-04"
  }
}
```

The envelope is limited in size, and receivers refuse unknown types, unknown versions and unknown attributes. Validation errors never echo content from the refused message.

## 7.5 Outbound path (local to cloud)

| Step | Control |
| --- | --- |
| 1 Check before commit | The producing service runs schema validation and the release check on the outgoing message. A refused message is never written; the producing state change is refused or moves to a defined refusal state |
| 2 Write | The state change, its audit record and the outgoing message are written in one local transaction to the outbox |
| 3 Dispatch | The boundary gateway reads the outbox. Order applies per session key: messages of one session are sent in order, and a message that fails blocks only its own session |
| 4 Schema validation | Type, version, structure, data types and size against the JSON schema of the type, checked again by the gateway |
| 5 Release check | The release contract, checked again by the gateway: released fields, permitted values and code lists, permitted combinations, recipients, resulting data class. A message can be valid against its schema and still be refused |
| 6 Send | To the `l2c` queue of the type, with message ID and, where ordered, the session ID |
| 7 Record | `exchange.sent`, or `exchange.refused` with a security event; a refused message never leaves the zone |

Schema validation and the release check are separately coded and tested controls ([ADR-0012](adr/ADR-0012-release-contract.md)). The producer's check prevents state that cannot be sent; the gateway's check is the boundary control.

The dispatcher runs as a single active instance per zone, with leader election through a lease in the database; on a standby cluster it runs with zero replicas. The outbox keeps a message until Service Bus has accepted it, and sent entries are kept for a replay window.

## 7.6 Inbound path (cloud to local)

| Step | Control |
| --- | --- |
| 1 Receive | Peek-lock from the `c2l` queue |
| 2 Envelope and schema | Unknown type, version or attribute is refused and recorded with the hash of the message, not its content |
| 3 Duplicate check | The inbox records processed message IDs; a duplicate is completed without effect |
| 4 Commit the receipt | The boundary gateway writes the inbox entry, the message as an evidence item and the `exchange.received` audit record in one transaction, then completes the message on the queue |
| 5 Hand-over | The workflow host takes new entries from the inbox as untrusted input, passed to models only as data |
| 6 Validation | The workflow validates the candidate against the system of record in its own transaction, never under a queue lock; only a validated event starts or updates a case |

Reports of transitions that happened in the cloud zone (for example the state of a partner-side hold) are appended to the decision log once, keyed by idempotency key and report sequence number, with their original time stamps.

## 7.7 Release contract

The release contract states what may leave the local zone for each outbound message type. The data owner approves it, together with any function that controls the release of data (for example export control); the configuration pipeline releases it.

| Element | Content |
| --- | --- |
| Message type and version | The type the contract applies to |
| Released fields | Each field with its kind: opaque reference, released code (with its code list), number with range, date or date window, enumeration |
| Forbidden content | Free text, internal identifiers of protected objects, document references, attachments |
| Permitted combinations | Field combinations that may appear together, and those that may not |
| Recipients | Partner partitions or cloud components that may receive the message |
| Resulting data class | The class of the message content in the cloud zone |
| Approvers and validity | Who approved the contract; review date |
| Volume limits | Maximum number of messages per type and recipient and period |

Released references are random, so that they reveal nothing about internal objects. Volume limits and a periodic review of what has been released limit what a recipient can infer from many messages together.

```yaml
# Illustrative release contract for the sample message type of the reference implementation
release_contract: partner-request
version: 1
direction: local-to-cloud
schema: urn:schema:partner-request:1
resulting_data_class: DC2
recipients: partner partition named in the message
fields:
  requestRef: { kind: opaque-reference }
  partner:    { kind: code, code_list: released-partners }
  code:       { kind: code, code_list: released-codes }
  value:      { kind: integer, minimum: 1, maximum: 100 }
  dueDate:    { kind: date, window_days: 30 }
forbidden: [free-text, internal-identifiers, document-references, attachments]
volume_limit: { per_recipient_per_day: 200 }
approved_by: [data owner, export control]
review_by: 2027-06-30
```

## 7.8 Message type catalogue

The reference implementation will ship one sample type per direction. A real deployment defines its own catalogue with the same structure.

| Direction | Typical message types | Typical class |
| --- | --- | --- |
| Local to cloud | Reference data (released code lists, partner directory, sender domains); requests to partners; decision outcomes for partner-side items; status notices for partner messages (received, accepted, rejected) without internal detail; notification requests (recipient, decision ID, deadline, link) | DC1 or DC2 |
| Cloud to local | Candidate events extracted from partner messages; intake status notices without content; partner reports and action reports; periodic state of open partner-side items | DC1 or DC2, untrusted |

## 7.9 Delivery guarantees and ordering

- **At least once.** The outbox keeps a message until Service Bus has accepted it; Service Bus keeps it until the receiver has committed the receipt and completed it. A message can arrive more than once; the inbox discards duplicates.
- **Ordering.** Where order matters, messages of one case or partner travel in one session, and order applies per session only. Every event carries its source version or time stamp; an event older than the last applied version of the same object is recorded but not applied.
- **Reconciliation between the zones.** The cloud zone periodically reports the state of its open items. The local zone compares the report with the decision log and records missing transitions as late entries. Items whose state differs or remains unknown go to the escalation owner of the decision type as outcome unknown.

## 7.10 Failure handling

| Failure | Behaviour |
| --- | --- |
| Link or private endpoint unavailable | Outbound messages wait in the outbox; partner-facing functions pause; local decisions continue. The gateway retries with back-off and reports outbox age as a metric |
| Service Bus unavailable or throttled | As above; the cloud zone keeps messages in its own outbox |
| Schema or release refusal | Refused by the producer: the state change is refused or moves to a defined refusal state. Refused by the gateway: the message stays in the outbox, blocks only its session and raises a security event |
| Poison message inbound | After the maximum delivery count it moves to the dead-letter queue; platform operations resubmit or close it with a reason |
| Unknown type or version | Refused and recorded by hash; no content is logged |
| Token of the gateway identity expired and Entra ID unreachable | Exchange pauses; the local zone continues; messages resume when a token can be obtained |
| Duplicate | Completed without effect; recorded as `exchange.duplicate` |

## 7.11 Schema evolution

- Additive, optional fields keep the major version. Because receivers refuse unknown attributes, the receiver's schema is updated before any sender uses a new optional field.
- A breaking change is a new major version of the message type. During a transition, both versions are accepted, and each has its own release contract.
- Schemas, release contracts and code lists are versioned in the configuration repository and released through the pipeline ([deployment and operations](13-deployment-and-operations.md)).

## 7.12 Security of the exchange

| Control | Realisation |
| --- | --- |
| Authentication, local zone | Microsoft Entra application with a certificate from the operator's PKI; workload identity federation once generally available on AKS enabled by Azure Arc ([ADR-0013](adr/ADR-0013-local-workload-identity.md)) |
| Authentication, cloud zone | Managed identity of the exchange relay |
| Authorisation | Azure Service Bus Data Sender or Data Receiver per queue; the gateway can send only to `l2c` queues and receive only from `c2l` queues |
| Network | Private endpoint; public network access disabled; the local firewall allows the endpoint's address and ports, and the Microsoft Entra ID token endpoint through the proxy for the gateway's credential |
| Keys | Shared access keys disabled on the namespace |
| Negative tests | A connection attempt from the cloud zone to the local zone fails; access to the public endpoint is refused at the protocol level, not only at the network level |

---

Reviewed and curated with the help of AI.
