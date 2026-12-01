# Tool template

Copy `tool.py` into the `tool-gateway` service and replace the example name, description,
schemas and implementation. Register the resulting `Tool` in
`tool_gateway.sample_tools.REGISTRY`.

## Contract

- Give the tool a stable **name** and describe what its result does and does not
  establish.
- Choose a permitted **category**: read, retrieval, calculation, rule pre-check or
  drafting.
- Define a strict **argument schema** with `additionalProperties: false`. Do not accept
  access scope, free-form paths, URLs, queries, methods or identities in arguments.
- Define a **result schema**. Every record carries `source`, `sourceId`, `sourceVersion`,
  `retrievedAt`, `dataClass` and `restrictions`, as well as the record fields. Keep
  restrictions as the access label for that record.
- Take **scope** only from the verified run token passed to the implementation. Apply it
  on every read through `connector-host`; never widen it from arguments.
- Return only the documented **outcome codes** for errors: `source-unavailable`,
  `source-refused`, `not-found`, `budget-exhausted` or `invalid-arguments`.
- Set a bounded **timeout** and maximum result size.
- Keep system-of-record reads in `tool-gateway` and use `connector-host` for the
  credentialled read.

## Required tests

Bind `test_tool.py` to `invoke`, `in_scope_arguments`, `out_of_scope_arguments` and
`unavailable_source` fixtures. Invoke through the tool route with a real run token.
Check that an extra argument and a wrongly typed argument return validation and record
`tool.refused`; no object outside the run scope is returned; every record has provenance
and its data-class and restriction label; and an unavailable source returns
`source-unavailable`.

Approval: design authority.

---

Reviewed and curated with the help of AI.
