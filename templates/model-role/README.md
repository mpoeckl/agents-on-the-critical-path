# Model role template

Copy `model-roles.yaml`, `profile.yaml` and `register-entry.yaml`. Place the role
mapping in `config/models/<zone>-<environment>.yaml`, the profile in
`config/models/profiles/`, and the register entry in `config/models/register.yaml`.
Replace all example identifiers with the endpoint, serving configuration and
model deployment that have been approved.

Follow section 11.10 before a role change goes live:

1. Add the source, licence, pinned version and digest, serving profiles,
   deployments, roles, evaluation results, retirement date and planned
   replacement to the model register.
2. Map each role to an endpoint per zone and environment. Only models served in
   the local zone may receive the protected class.
3. Run the client profile tests and the evaluation set of every agent that uses
   the role. A fallback profile passes the evaluation gate before it can be
   selected.
4. Keep automatic upgrades off where the platform allows it. If a deployment
   cannot be pinned, record that limitation in the model register.

The design authority approves the model role and its changes.

---

Reviewed and curated with the help of AI.
