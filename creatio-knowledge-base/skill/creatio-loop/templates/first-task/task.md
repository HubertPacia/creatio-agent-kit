# 000 First task: disposable probe

We need a disposable list of probes with a name and a date, kept for one day, to prove the full
write-read-verify loop on a fresh installation before any real task runs.

Build a disposable package `UsrFirstTask` (replace the `Usr` prefix with `package.prefix` from
`project.json` when the project uses another prefix) holding one object `UsrFirstProbe` with two
columns: `UsrName` (Text, required) and `UsrTakenOn` (Date). Add one OData backend case that
inserts a `UsrFirstProbe` row with a name and a date, verifies the stored values, and deletes the
row so no test data remains.

## Acceptance criteria

| AC | Action | Expected result | Tier |
|---|---|---|---|
| AC-01 | push `UsrFirstTask` | `UsrFirstProbe` exists on the site with `UsrName` (Text, required) and `UsrTakenOn` (Date) | probe |
| AC-02 | insert a `UsrFirstProbe` row with `UsrName` and `UsrTakenOn` over OData, read it back, then delete it | the stored values match and zero test rows remain | backend |
| AC-03 | remove `UsrFirstTask` from the site | `SysPackage` holds no `UsrFirstTask` row | probe |

No C# code is added, so the `unit` tier has no rows.

## Last step (cleanup)

After the tester proves AC-01 and AC-02, remove `UsrFirstTask` from the site: unlock the
archive-installed package with `clio unlock-package UsrFirstTask -e <env>` (sets `InstallType`
from `1` to `0`), then delete it through `AppInstallerService.svc/DeletePackage` (body
`"UsrFirstTask"`) or `clio delete-package UsrFirstTask -e <env>`, and confirm `SysPackage` has no
`UsrFirstTask` row. Keep this task folder as the worked example for the installation.
