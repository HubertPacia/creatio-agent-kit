# 012 Non-functional requirements

One `section.key: value` line per requirement. `trace.py <task folder> --compile` turns a line of a known shape into an
acceptance row; a line of any other shape becomes an `undecided` row the author must resolve before the plan is frozen.

Known shapes: `performance.request_p95_ms: <n>` (a process case with `within <n>ms over 20 warm 2 p95`; it needs the load description
`performance.load_records: <n>` and `performance.load_concurrency: <c>` - without them the row is `inconclusive` and cannot pass; the
runner has no parallel step, so a concurrency above 1 is `inconclusive` too), `security.roles: <role>, <role>` (a rights case
per role), `audit.required_events: <event>, <event>` (a backend case that reads the change log).

performance.request_p95_ms: 500
performance.load_records: 10000
performance.load_concurrency: 1
security.roles: UsrWarehouse, Supervisor
audit.required_events: Insert, Update

Facts that have no compiled shape yet (expected records and peak rate, batch size, sensitive fields, retry policy and failure
mode, timeout, idempotency, ordering) are written as `section.key: value` lines too, for example `integration.idempotency: ...`:
each is listed as `undecided` by `--compile` until the author turns it into an acceptance row by hand and deletes the line.
