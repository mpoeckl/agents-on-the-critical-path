# Action adapter template

Implement a qualified non-binding action adapter in the action-executor only. Before
implementation, confirm every item in the qualification checklist from section 5.5:

- The terms or internal rules define the action as non-binding.
- Cancellation is available at no cost before expiry.
- The request carries an expiry fixed when its idempotency key is assigned.
- The counterparty expires the action on its own and refuses a late request.
- The counterparty supports status and cancellation queries by the same key.
- Concurrent duplicate requests with the same key and parameters return the same
  action; a key reused with different parameters is refused.
- Keys are retained until after the fixed expiry time.
- The use-case owner has approved number, quantity and duration limits for each scope.

Implement the `ActionAdapter` protocol in `adapter.py`. Keep its effects independent of
the action-executor's database transaction, as they would be at a remote counterparty.
Do not expose a binding commit through this interface.

The `adapter` fixture in `test_action_adapter.py` must pass the reusable tests for a lost
request response followed by status, deduplication and conflicting parameters, fixed
expiry, cancellation after a lost response, and expiry. Add implementation-specific tests
for not-found status, cancellation races, R3 switched off and shared-limit refusals as
required by sections 5.5 and 11.7.

Approval: use-case owner and system owner.

---

Reviewed and curated with the help of AI.
