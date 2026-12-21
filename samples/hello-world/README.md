# Hello-world sample

The hello-world sample demonstrates the framework end to end. It contains no use-case logic. It is built milestone by milestone ([implementation plan](../../docs/15-implementation-plan.md#156-hello-world-flow)); the sample connector, the sample system of record and the committer script are available.

| Element | Purpose |
| --- | --- |
| `hello-intake` agent | Cloud-zone R0 intake; screens partner messages before extracting references and a neutral note |
| `hello-explorer` agent | Local zone, R1: reads a sample record, searches a sample guidance index, nominates options, explains the ranking |
| `hello-limits` rule set | Checks a value against a limit: pass, warning, fail or not assessed |
| Sample connector | Table-backed read connector with change feed and a read-back that returns commit time, author and versions |
| Sample action adapter | Independent table-backed non-binding action with fixed expiry, cancellation and status by key, deduplication, and test switches for lost requests and responses |
| Sample message types | The proposal step produces outbound `org.example.exchange.notification-request.v1`. The framework provides outbound `org.example.exchange.partner-request.v1` under its release contract, but the hello-world flow does not produce one. Inbound types are `org.example.exchange.candidate-event.v1` and `org.example.exchange.partner-report.v1` (partner answers, final states and periodic reports). The workflow host takes candidate events; `boundary-gateway` processes cloud reports. |
| `hello-decision` decision type | Routing, validity, hand-off and read-back configuration |
| `hello-request` workflow definitions | Version 1 is the rules-only definition of the frozen baseline; version 2 names `hello-explorer` and binds the same trigger, reference and sender check, `list_hello_options`, `hello-limits` and `hello-decision` |
| `list_hello_options` candidate provider | Lists the options of the sample catalogue for the rules-only flow and the fallback |
| Sample guidance index | Approved `sample-guidance` documents in the `hello-v1` evaluation inputs, with `title` and `text` fields; `search_guidance` retrieves them and `estimate_effort` calculates effort for selected options |
| `hello-v1` evaluation set | Four synthetic case families with expected and forbidden outcomes, including a mandatory stop ([basic tests](../../docs/15-implementation-plan.md#157-basic-tests)) |
| Frozen rules-only baseline | `samples/hello-world/evaluation/hello-v1.rules-only.report.json`, compared by `test_hello_v1::test_rules_only_report_matches_frozen_baseline` |
| Agent evaluation report | `samples/hello-world/evaluation/hello-v1.hello-explorer.report.json`, compared with the frozen baseline by `scripts/evaluate-agents.sh` |
| Use-case canvas | The canvas of the sample; its applicability record states that the sample uses synthetic data only and makes no compliance claim |

## Sample reference record

The sample record stores these fields in its `fields` object:

| Field | Shape and purpose |
| --- | --- |
| `plannedEffort` | Integer hours, changed by the hand-off |
| `asOf` | UTC time at which the record was last confirmed |
| `reporters` | Senders permitted to report on the record |
| `options` | Sample catalogue entries with `optionId` and integer `effortHours` |

```yaml
fields:
  plannedEffort: 5
  asOf: "2026-01-01T00:00:00+00:00"
  reporters: [partner-017]
  options:
    - optionId: OPT-1
      effortHours: 6
    - optionId: OPT-2
      effortHours: 9
```

A script stands for the system of record's own interface when a person commits the approved change; it never runs under a workload identity.
The known sample write and commit interfaces are listed in
`config/connectors/sample-commit-interfaces.yaml` for the provisioning boundary check.

`commit_sample_change.py` is a person-operated stand-in for the system's interface, not a
workload component. Provision a SQL identity for each person who operates the script
and make it a member of the database role `sample-committer`; never add a workload
identity to this role. For the
command line, set `SAMPLE_ADMIN_CONNECTION_STRING` in the person's environment or supply
`--connection-string`; use Entra authentication without embedding credentials. For example:

```shell
python samples/hello-world/commit_sample_change.py \
  --handoff-id sample-handoff \
  --changes '{"sample-record:R-17":{"plannedEffort":6},"sample-record:R-18":{"plannedEffort":9}}'
```

For tests, load the module with `importlib.util.spec_from_file_location` and call
`commit_sample_change` with a fresh, dedicated non-autocommit connection, `changes` mapping
record IDs to changed fields; `handoff_id` and `commit_ref` are optional. The
function returns the shared commit reference. It commits all changes and feed entries in one
transaction and rolls back on failure, so do not pass a connection with pending work. Its
transaction lock orders feed positions by commit, including across simultaneous changes.

The script records the login of the committing person as the author and the database
time within the commit transaction as the commit time. Because the role
`sample-committer` can also write the sample tables directly, the sample is not
evidence of who committed or when; a real system of record records author and commit
time itself. The sample uses synthetic data only.

### Test-only committer on the Tier A site

The cloud Tier A test site provides the SQL login `tier-a-committer` only for test
runs. The node generates its password for the run and stores it in the
`tier-a-sample-committer` Secret. Provisioning uses the Secret in `local-data` and
removes that copy after creating the login; the copy in `tier-a-tests` remains until
the run is removed. The login belongs to the `sample-committer` database role and is
never a workload identity.

The suspended `sample-commit` CronJob is used as a template for an individual Job.
Its runner loads this document's `commit_sample_change` function and commits using
the test login, not a workload identity. It refuses to run unless
`DEPLOYMENT_ENVIRONMENT` is exactly `tier-a`. The `prepare` mode sets the sample
record's `reporters` from the partner partitions, its documented `options`, and
`asOf` to the start of the current UTC day, without creating a hand-off;
`hello-limits` assesses a record confirmed at most 30 days earlier, so a fixed
date would leave every option not assessed. It leaves the record unchanged when
those fields already match. The `commit` mode reads the approved hand-off and
commits its changes with the hand-off ID. It reads the hand-off with a test token of
the committer role at clearance DC2: the partner's candidate message is DC2, and a
proposal carries the highest class of its inputs, so a lower clearance would receive
the hand-off values withheld, which the job reports as `handoff-withheld`.

---

Reviewed and curated with the help of AI.
