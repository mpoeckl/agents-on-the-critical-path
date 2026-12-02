# Read connector template

Copy `connector.py` and implement the capabilities supported by the source. Keep credentials
read-only and return source facts, not business conclusions. Reads must enforce the caller's
access scope. Changes carry source versions and the label of the changed record and must be
processed through an idempotent inbox.
An older version is reported rather than applied. A decision type with a hand-off requires
read-back; it matches the hand-off reference or the object and time window, optionally the
author, never the committed values. Return every candidate with commit time, author, changed
fields and both versions ([sections 11.6 and 5.4](../../docs/11-extending-the-framework.md#116-adding-a-system-of-record-connector)).

## Required tests

Adapt `test_connector.py` and provide a `connector` fixture for the real connector and a
`commit` fixture returning the `ConnectorContract` evidence. Seed one visible and one
inaccessible source record, then make two commits on the visible object: the expected commit
with a hand-off reference and an intervening commit without it. Supply the original feed position,
a query covering both records, a reference match for the expected commit, and a time-window
match covering both commits. Set `expected` and `intervening` from independently known source
evidence, not from connector results. Make the expected committed values differ from the
approved values in the adopter's scenario, to check that matching does not depend on values.

Provide one `write_attempts` callable for every known source write and commit interface using
the connector's actual credentials, and the specific exception types that indicate refusal.
Separately, when the consuming inbox is available, submit an older source version after the
expected version has been applied and check that it is reported stale and not applied. Run
the tests against the real connector and source interfaces, not mocked permissions or a
test-only stale-version implementation. Add source-specific cases where needed. The
system owner approves the connector ([section 11.1](../../docs/11-extending-the-framework.md#111-extension-points)).

---

Reviewed and curated with the help of AI.
