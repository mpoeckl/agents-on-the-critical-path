# Message type template

Add a type when an exchange needs a new, bounded payload contract, not for each
message instance. Copy this directory and follow section 11.8 of
`docs/11-extending-the-framework.md`:

1. Define the payload schema and direction. Replace `<name>` in `schema.json`,
   catalogue and queue names. Install the schema under `contracts/exchange/` and
   the catalogue entry under `config/exchange/message-types.yaml`. Use the common
   CloudEvents envelope, not a second envelope in the payload.
2. For a local-to-cloud type, define its release contract under
   `config/release-contracts/`. Specify each field's source in the producing
   record, permitted recipients, values, combinations, volume and resulting data
   class. Define referenced code lists in `code-lists.yaml`. Obtain the data
   owner's approval and review by the code owners of `config/release-contracts/`.
   Replace the approval and review placeholders before loading the contract.
   A schema alone is not permission to release data.
3. Configure one queue per direction: `l2c-<name>` for local-to-cloud or
   `c2l-<name>` for cloud-to-local. Copy `queue.json` into the emulator's
   `deploy/inner-loop/servicebus-config.json` queue list. Use sessions where
   case or partner order matters, duplicate detection and a small maximum
   delivery count (the stub uses five). For requests, the transport sets time
   to live to the remaining `expiresat`, which must never be extended. For
   other types, set catalogue `timeToLiveSeconds` and the queue default longer
   than the longest tolerated link outage. The Azure queue follows in the
   infrastructure code of M6; this file configures only the inner loop.
4. Bind `TestMessageTypeContract` in `test_message_type.py` to a
   `message_type_case` fixture and run it against both zones. Cover a valid
   round trip, every forbidden field, value and combination, unreleased and
   wrong-recipient references, duplicates, changed known IDs, unknown versions
   and expired requests. Add a forbidden variant for every release constraint.

The schema and contract stubs illustrate an outbound request with an opaque
reference, recipient and bounded integer. Adapt all three together. Remove
`releaseContract` for inbound types; remove `timeToLiveSeconds` for requests
and add it for non-requests. The two commented alternatives in the catalogue
are conditional members, not additional settings to enable together.

## Reusable test fixture

Construct `MessageTypeCase` with the loaded catalogue and contracts, outbound
message type, valid producing record, local-object mappings, forbidden record
variants, partner, source, clock and holder unique to the test, a fixed
`expires_at` taken from the producing request, the producing unit's name and both
zones' connection factories and transports. A `ForbiddenRecord` contains the
producing record and its expected refusal code. `effect_count` counts only this case's
applied effect; `changed_data` is a different but schema-valid payload for the
known-ID conflict test. See the sample binding in
`tests/integration/test_message_type_template.py`.

The fixture must finalise its inbox entries, close pending or refused outbox
entries, release its leases and settle its own active and dead-letter messages,
even on assertion failure. Do not drain other tests' sessions or assert global
pass totals. The suite drives only the case's source and session. The sample
relay supports the sample types; a new type also needs its receiving handler.

The producer projects only explicitly mapped fields out of a producing record.
An extra private source member is therefore omitted, not a reason to refuse the
whole record. Use `extra_data` on a forbidden variant to test an attempted extra
payload member: the suite verifies its omission by the producer and its refusal
by the release check and gateway. Other forbidden variants must fail production.
`producer_code` may specify an earlier producer refusal, such as a reference
already assigned to another recipient, independently of the gateway refusal.
Producer refusals are rolled back before the caller records the content-free
release refusal and security signal.

## Schema evolution

Under section 7.11, additive optional fields keep the major version only after
receivers have been updated to accept them. A breaking change is a new major
version with its own release contract. Update outbound release rules before
sending any newly permitted field. Unknown versions remain refused.

---

Reviewed and curated with the help of AI.
