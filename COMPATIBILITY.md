# Compatibility

The platform summary draws from the [facts ledger](creatio-knowledge-base/no-code/reference/facts.jsonl) and benchmark results.
Facts require an exact patch version in the ledger. Dates come from the latest recorded certification or benchmark pass for each patch.

| Platform | Verified fact IDs | Passed benchmark tasks | Latest dated evidence |
|---|---|---|---|
| 8.2.3 | P-A9, P-1.12, P-1.13, P-1.14, P-1.15, P-1.16, P-1.17, P-2.14, P-2.18, P-2.15, P-2.16, P-2.17, P-3.10, P-3.14, P-3.16, P-3.17, P-5.5, P-6.5, P-6.7, P-6.6, P-8.3, P-8.4, P-8.5, P-8.6, P-8.7, P-8.8, P-8.9, P-8.10, P-8.11, P-8.12, P-8.13, P-8.14, P-8.15, P-8.16, P-9.9, P-9.10, P-9.11 | 001, 002, 003, 004, 005, 006, 007, 008, 009, 010 | 2026-11-26 |
| 8.3.2 | P-1.16, P-2.24, P-2.25, P-2.26, P-2.27, P-2.28, P-2.19, P-2.20, P-2.21, P-2.22, P-2.23, P-3.15, P-3.18, P-5.6, P-6.6, P-8.17, P-8.18, P-8.19, P-8.20, P-8.21, P-8.22, P-8.23, P-9.12, P-9.13, P-9.14 | 001, 002, 003 | 2026-12-01 |

## Generator certification

Refresh this table with `certify.py render`. The initial records use the S55-T06 install and readback evidence with a source hash taken when the records were imported.

<!-- certification:start -->
| Build | Kind | Status | Scenario | Byte | Semantic | Install | Readback | Runtime | Date |
|---|---|---|---|---|---|---|---|---|---|
| 8.3.2 | object | certified | create | same | same | passed | UsrRtOrder: same (round trip of the disposable package, pushed, pulled back, removed) | none | 2026-12-06 |
| 8.3.2 | page-freedom | certified | complex (shared-cell) | same | same | passed | UsrCxShared_FormPage: same (push.py verify) | none | 2026-12-06 |
| 8.3.2 | page-classic | certified | create | same | same | passed | UsrRtOrderPage: same (round trip of the disposable package, pushed, pulled back, removed) | not proved | 2026-12-06 |
| 8.3.2 | process | certified | complex (script-task) | same | same | passed | UsrCxProcess: same (push.py verify) | none | 2026-12-06 |
| 8.3.2 | rule | certified | complex (replacing-rule-patch) | same | same | passed | UsrCxOrder_FormPageBusinessRule: same (push.py verify) | none | 2026-12-06 |
| 8.3.2 | usertask | certified | create | same | same | passed | UsrRtUserTask: same (round trip of the disposable package, pushed, pulled back, removed) | none | 2026-12-06 |
| 8.3.2 | dcm | certified | create | same | same | passed | UsrRtOrderCases: same (round trip of the disposable package, pushed, pulled back, removed) | none | 2026-12-06 |
| 8.3.2 | data | certified | create | same | same | passed | Data/UsrRtStatus: same (round trip of the disposable package, pushed, pulled back, removed) | none | 2026-12-06 |
| 8.3.2 | sql | certified | create | same | same | passed | SqlScripts/UsrRtProbePostgreSql: same (round trip of the disposable package, pushed, pulled back, removed) | none | 2026-12-06 |
| 8.3.2 | source | certified | create | same | same | passed | UsrRtService: same (round trip of the disposable package, pushed, pulled back, removed) | none | 2026-12-06 |
<!-- certification:end -->
