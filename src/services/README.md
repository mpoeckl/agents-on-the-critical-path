# Services

One folder per deployment unit. All services are built from the same container recipe and run in the zone their data allows ([logical architecture](../../docs/03-logical-architecture.md#35-deployment-units)).
Build a member with `docker build -f src/services/Dockerfile --build-arg SERVICE=decision-service .` from the repository root.

| Service | Zone | Purpose |
| --- | --- | --- |
| [`decision-service`](decision-service/README.md) | Local | Decision API, events and the decision protocol |
| [`workflow-host`](workflow-host/README.md) | Both | Workflows and bounded agents |
| [`tool-gateway`](tool-gateway/README.md) | Both | Tool enforcement, rule sets, calculations, retrieval |
| [`connector-host`](connector-host/README.md) | Local | Read connectors to systems of record |
| [`action-executor`](action-executor/README.md) | Local (cloud optional) | Non-binding actions |
| [`boundary-gateway`](boundary-gateway/README.md) | Local | The only path between the zones |
| [`exchange-relay`](exchange-relay/README.md) | Cloud | Cloud side of the zone exchange |
| [`partner-exchange`](partner-exchange/README.md) | Cloud | Partner API and mailbox intake |
| [`notification-service`](notification-service/README.md) | Cloud | Notifications with links only |
| [`evaluation-runner`](evaluation-runner/README.md) | Local | Evaluation against the rules-only flow |

M5's cloud units include `exchange-relay`, `partner-exchange`, `notification-service`
and the cloud instance of `workflow-host` for `hello-intake`. Exchange refusals and
screening holds emit the shared content-free OpenTelemetry security signal:
`cp.event` with the event type and outcome only. Dead-letter alerts use the same
fixed body with the event type only.

---

Reviewed and curated with the help of AI.
