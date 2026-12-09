# Generators certified by round trip

Written by `dev/measure/roundtrip.py` (S55-T06): each generator's artifact is built by its toolkit into a disposable
package `UsrRoundTrip`, pushed to the 8.3.2 test site, pulled back (`clio pull-pkg`), compared byte for byte and in schema
terms (`describe.py diff` of the sent folder against the read-back one), then the package is removed. A kind is
`certified` when the schema-terms diff is empty; `byte` names the files the site rewrote and how. `readback` is
`push.py verify` (the site's metadata and served body against the working copy) and, for the object, `objects.py probe`
(the table).

| kind | generator | items | byte | semantic | readback | platform | date | status |
|---|---|---|---|---|---|---|---|---|
| object | scaffold entity (objects) | UsrRtOrder | same | same | UsrRtOrder: same; table: 15 ok, 0 not matching (use --all to list the ok ones) | 8.3.2 | 2026-12-01 | certified |
| page-freedom | scaffold entity --pages (pages) | UsrRtOrder_FormPage, UsrRtOrder_ListPage | same | same | UsrRtOrder_FormPage: same, served (2 of 2 members); UsrRtOrder_ListPage: same | 8.3.2 | 2026-12-01 | certified |
| page-classic | classicui new | UsrRtOrderPage | same | same | UsrRtOrderPage: same | 8.3.2 | 2026-12-01 | certified |
| process | proc.py new + param | UsrRtProcess | same | same | UsrRtProcess: same | 8.3.2 | 2026-12-01 | certified |
| rule | rules.py new + add | UsrRtOrder_FormPageBusinessRule | same | same | UsrRtOrder_FormPageBusinessRule: same | 8.3.2 | 2026-12-01 | certified |
| usertask | usertask.py new | UsrRtUserTask | same | same | UsrRtUserTask: same | 8.3.2 | 2026-12-01 | certified |
| dcm | dcm.py new | UsrRtOrderCases | same | same | UsrRtOrderCases: same | 8.3.2 | 2026-12-01 | certified |
| data | scaffold entity --lookup (data) | Data/UsrRtStatus | differs (UsrRtStatus/descriptor.json: list order only) | same | Data/UsrRtStatus: rows: 2 | 8.3.2 | 2026-12-01 | certified |
| sql | sqlscripts.py new | SqlScripts/UsrRtProbePostgreSql | same | same | SqlScripts/UsrRtProbePostgreSql: probe: engine 2, install 1, needs install false, changed false, body equals the file True | 8.3.2 | 2026-12-01 | certified |
| source | scaffold source | UsrRtService | same | same | UsrRtService: same | 8.3.2 | 2026-12-01 | certified |

## Notes

- push: clio: 8.1.0.158 | drift: skipped | package schemas: ok | stale bin: n/a (not an assembly package) | bindings: ok | dependencies: ok (no git: not compared) | foreign files: skipped | sql dates: skipped (no git) | process dates: not needed | clear IsChanged: ok (SysSchema, SysPackageSchemaData, SysPackageSqlScript, SysLocalizableValue of the package's schemas) | push-pkg: ok | script compile: not needed | compilation log: ok | compile-package: not needed | baseline: skipped | pushed UsrRoundTrip to dev in 781 s
- remove: unlock-package: Done | delete-pkg-remote: empty response from the server | SysPackage rows: 0; SysSchema rows UsrRt*: 0; left: the tables UsrRtOrder (0 rows) and UsrRtStatus (2 rows) - a package delete does not drop tables
- the classic page: the 8.3.2 test site has no Classic shell, but BasePageV2 is still in CrtUIPlatform7x; the schema installed, its metadata and body read back the same and `push.py verify` says same (rendering was not tried)
- the data binding: the site lists the key column `Id` last in `descriptor.json` Columns; the rows and the schema terms are the same (gap recorded)

Use [certify.py](tools/certify/README.md) to check whether the source and declared platform build still match the recorded evidence. The generated certificate table in [COMPATIBILITY.md](../../COMPATIBILITY.md) includes the byte, semantic, install, readback and runtime results. These original rows record the create scenario.
