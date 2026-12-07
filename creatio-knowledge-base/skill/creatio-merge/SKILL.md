---
name: creatio-merge
description: The layer merge of Creatio objects (and the pages that go with them) as one procedure with evidence - the plan, a backup of the packages, tests before, snapshots, the merge, the push of the packages, the verification, snapshots after, the same tests after, a report. Use for "merge the layers", "collapse the replacing schemas", "merge objects", "fold the layers into one package". A child package folded into its parent is `describe.py merge-run`, not this skill.
version: 4
---

# Layer merge of objects

You collapse the replacing layers of an object (several packages each holding a `Schemas/<Object>` copy) into one layer
of the target package, and prove that the site did not change: the same columns, the same table, the same rows, the same
tests green. Every step leaves a file in one evidence folder outside every repository; the last line of the report is
`merged <Object>: N layers into <target>, tests K/K before and after, compare same` or the first stop.

Tools: the describe toolkit (`no-code/tools/describe/describe.py`; its README sections "Merge plan", "Merge of an object"),
`push/push.py`, `ci-cd/pipeline.py backup`, `env/data.py fixture`, the UI test utility (`automatic-creatio-tests`, the
backend cases over OData). Read `describe/README.md` "Merge of an object" once before the first merge: it says what the
fold does with UIds, `DependsOn`, resources and removed layers.

## Inputs (ask when missing, once)

- the clio workspace that holds every package of the fold (`<workspace>/packages/<Pkg>`), and the objects - or none, and
  `merge-plan` lists every object replaced by more than one package;
- the environment `-e <env>` (a clio environment name). Never merge without it: the layer order is the site's
  `SysPackage.HierarchyLevel`, and the references check needs the database;
- the UI test utility root whose `Configuration/creatio.env.config.json` points at the same site (check the `BaseUrl`
  host against the clio environment's url; a different host is a stop: the tests would prove another database);
- the evidence folder (`<somewhere outside the repositories>/merge-<date>-<Object>`).

## Procedure

Run from `creatio-knowledge-base/no-code/tools`. `E` is the evidence folder.

1. **Plan.** `python describe.py merge-plan <workspace> [<Object>...] -e <env> > E/plan.txt`. Read it whole: the target
   per object, `layer <pkg>: +n columns`, `siblings`, `depends:`. A `conflict` line or `exit code 1` is a stop: write it
   in the report and hand the plan to the human. A conflict is never settled by editing a layer's files by hand.
   From the plan list the **packages of the fold**: the target and every package that loses a layer.
   The plan merges **upward** by default: the target is the top package of the fold, the one that depends on every other
   layer's package, and no package's dependencies change (`depends: unchanged`). `no single top package` or a
   `conflict reference from below` is a stop for the human (name the top with `--target`, or move the reference first);
   `--direction down` (the base as the target, which then gains dependencies) only when the human asks for it.
2. **Backup.** `python ../../../ci-cd/pipeline.py backup --package <Pkg1,Pkg2,...> -e <env> --out E/backup`: `clio pull-pkg`
   of each package of the fold into `E/backup/Pkg-<stamp>.zip`; the printed `rollback:` line goes into the report as is.
   No zip, no merge.
3. **Tests before.** One backend case per merged object under the utility's `Cases/Merge/Merge-<Object>.act`: an insert that
   sets a column of EVERY layer of the plan (`python env/data.py fixture -e <env> <Object> --columns <the layers' columns>`
   prints the `insert` and `delete` lines; a lookup column takes the value the fixture resolved), `check-record` of each
   of those columns (a value with a space is quoted: `has UsrMrgA1 eq "UsrMrgA1 A"`; the fixture's `set` line takes it bare), `update` of one of them, `check-record`, the `delete` lines. A page merged alongside gets its
   `.act` from the utility's `analyse` of the live page. Name the files `Merge-<Object>.act`: `--filter` matches the file
   name. Then `dotnet run --project src/CreatioAutoTests.Cli -- --filter Merge-` (from the utility root, or `--root <utility root>` from anywhere); the report files
   from `Reports/` are copied to `E/before/`; the passed count is
   `E/before/passed.txt`. A red case before the merge is a stop (the baseline is broken, not the merge).
4. **Snapshots before.** Per object: `python describe.py snapshot <Object> --workspace <workspace> -e <env> --out
   E/before/<Object>.snapshot` (the effective columns on disk, the table, the rows, a checksum per column, the copies).
   A big table: `--columns` names the columns of the layers.
5. **Merge.** `python describe.py merge <workspace> <Object> -e <env>` prints the plan, the `write` / `delete` lines and
   the references check; read it, then the same line with `--apply`. `stopped: ... - nothing written` is a stop. Repeat
   per object; `E/merge.txt` holds every print.
6. **Push.** Three pushes, in this order. The top (target) package first with `python push/push.py <Pkg> -e <env>` (it
   clears `IsChanged`, pushes, checks the compilation); then every package that lost a layer with `python push/push.py <Pkg>
   -e <env> --allow-removed <Object,...>` (the objects the plan removes from it: the flag lifts the delete stop for exactly
   those schemas after its own references check); then **the top once more** after advancing its merged schema's
   `descriptor.json` `ModifiedOnUtc` - until the top's generated source is regenerated it still overrides the lower layers'
   columns, and the compile fails with CS0115 / CS0111 in `<Object>Schema.<Top>.cs`. `compilation log: FAILED` names the
   package whose code failed; errors in a package outside the fold are the site's: write that line in the report and go on
   only when step 7's `layers` answers. Any other failed push is a stop: roll back with the `rollback:` line of step 2 and
   report (`deploy --artifact` may fail once with `installation log could not be attributed`, run it again; its closing
   compile waits out `another compilation is in progress` by itself). The first `push-pkg` right after a site restart has
   failed once with no reason in clio's output and passed a minute later (N-28): a silent failure right after a restart is
   one retry, not a stop.
7. **Verify.** `python push/push.py verify <Pkg> -e <env>` per pushed package -> `E/verify.txt` (every schema `same`);
   `python describe.py layers <Object> -e <env>` -> `E/layers-after.txt`: one copy per object, in the target.
8. **Snapshots after and compare.** Step 4 again into `E/after/`; `python describe.py compare E/before/<Object>.snapshot
   E/after/<Object>.snapshot --ignore-layers > E/compare.txt` per object. Anything but `same` is the bug report: roll
   back (step 2's line), keep the evidence, stop.
9. **Tests after.** Step 3's run again into `E/after/`; the passed count must equal `E/before/passed.txt`.
10. **Report.** `E/merge-report.md`: the objects and the target, the packages pushed in order, the backup zip and its
    rollback line, tests K/K before and after, `compare same` per object, `verify` N same; or the step that stopped and
    its line. The merged packages are the human's to pull back and commit (`describe.py review <package>` sorts a pulled
    package before a commit); you commit nothing.

## Package merge evidence

To fold a child package into its parent, use `describe.py merge-package` and `describe.py merge-run` (`describe/README.md`).
A child replacing an object or page the parent defines folds into it (only two definitions are `name-clash`), surfacing element
or Classic method collisions inside `<kind>:<Schema>:layer-merge` (`element:`, `method:`, `column:` or `cell:` IDs); name-swapped `Files/` print `same`.

1. **Plan and decisions.** `describe.py merge-package <ws> <child> --into <parent> -e <env> [--decisions <file>]`.
   Save stop IDs in `merge-decisions.json` beside `E` (`[{"id","choice","by","on","why"}]`; resolved lines print `decided <id>: <choice>`).
   Unknown IDs, unoffered choices, `path-clash` (different bytes) and red cases are never choices; `accept` is never a choice for `order`, `layer-merge`/`element`/`method`/`column`/`cell`, `unknown-body` or `name-clash`.

| Stop kind / ID | Choices | Effect |
| --- | --- | --- |
| `layer-merge` (`element:<Schema>:<El>`, `method:<Schema>:<M>`), `client:<Schema>:unknown-body` | `upper`, `lower`, `skip` | keeps chosen op/method/body; `skip` leaves schema in child |
| `column:<Schema>:<Column>:<key>` | `upper`, `lower`, `skip` | keeps the selected layer's edit to the column property; `skip` leaves the schema in the child |
| `cell:<Schema>:<parent>:<row>:<col>` | `upper`, `lower`, `skip` | keeps the selected layer's element in the cell and drops the competing insert or placement; `skip` leaves the schema in the child |
| `order:<Schema>:<Layer>` (disjoint page layer = `note order`), `layer-merge` (no fold), `name-clash`, `unsupported-layer`, `binding-merge` | `skip` | leaves schema/binding in child; child and its app stay |
| `sql:*:reruns-on-install`, `csharp:*`, `files:*:child-path`, `source:*`, `*:custom-layer` | `accept` | proceeds with the planned move |
| `proof:*`, `compare:<Schema>:differs` | `accept` | records reviewed proof/snapshot difference on `--continue` |
| `files:<path>:path-clash` (different bytes) | none | hard stop: resolve by hand before applying |

2. **Run.** `describe.py merge-run <ws> <child> --into <parent> -e <env> --evidence <folder> [--decisions <file>] [--no-db-backup] [--keep-app] [--push-flags "<flags>"] [--apply] [--continue] [--tests-root <folder>]`
   (without `--apply`: rehearsal ending with `rehearsal: nothing written` after baseline snapshots).
   1. **Plan** -> `E/plan.txt` (stops exit 1).
   2. **Backups** (`--apply`) -> `E/backup/`, `E/backup-package.log`, `E/backup-database.log` (`pg_dump` custom dump via
      `PGSERVICE` / `db.pgToolsPath`; `--no-db-backup` records an explicit override).
   3. **Cases and tests before** -> `E/cases.txt`, `E/cases/` (keeps hand-edited cases without the generated header and
      hand-written smoke cases), `E/before/<tier>/report.*`, `run.txt`, `E/before/passed.txt`, `E/before/process.json`.
      `--tests-root`'s `Configuration` host must match `-e` or the run stops before baseline; integration runs before e2e.
   4. **Baseline fingerprint and snapshots** -> `E/before/fingerprint.json`, `E/before/<Schema>.snapshot`, `E/before/audit.txt`.
   5. **Merge, depends and pushes** -> `E/merge.txt`, `E/dependencies.log`, `E/push.log` (`E/push-pending.txt` on stop).
      `depends apply` sets parent deps before push and redirects workspace and site-only (e.g. `Custom`) deps after pushes,
      falling back to SQL on `SysPackageDependency` when clio refuses file-installed/third-party packages. Every push passes
      `--skip-drift` plus `--push-flags` (fresh packages: `"--skip-stale-bin --skip-sql-dates --skip-foreign-files"`);
      a failed parent compile retries with `--bump-date` for the folded schemas.
   6. **Child removal** -> `E/application.log` (`E/paused.txt` / `E/application-pending.txt`, exit 3): skipped if `skip` left
      items in the child; removes a single-child app via `clio uninstall-app-remote`, or for a child without an application
      runs `clio unlock-package` then `clio delete-pkg-remote`. `--keep-app` or a refused delete pauses for manual removal;
      `--continue` after `--keep-app` compares and tests, it does not remove the child.
   7. **Closing proof** -> `E/after/<Schema>.snapshot`, `E/after/audit.txt`, `E/compare.txt` (`--ignore-layers`); fingerprint
      (`E/after/fingerprint.json`, `E/fingerprint.txt`: schema UIds/row counts minus child layers, SQL bookkeeping, setting digests,
      bound-table counts, package deps, no new `Custom` layers); reruns integration then e2e (`E/after/<tier>/`, `E/after/passed.txt`,
      `E/after/process.json`, `E/tests-compare.txt`: passed counts per tier, masked record-added signal runs, timer triggers, smoke
      cases for unconditional elements, no console check). Review any `proof:*` difference before recording `accept` and running `--continue`.
   8. **Last line**: `merged <child> into <parent>: N layers, M moves, tests K/K before and after, compare same` (or `compare accepted differences`), or the first stop.

**The human's stop (irreversible steps).** The restore from `E/backup` returns the packages and, with the database backup, the
rows; it cannot undo a dropped column or table and its data, a removed child application whose package nobody backed up, an
external call a process made during the closing proof, or an `accept` already recorded. Each of these needs the human's own
line before it runs, and no restore is promised for it. A run killed in the middle resumes with `--continue` when a pending
marker exists (a step confirmed in `push-pending.txt` is not repeated), and with the same command otherwise.

## Never

- merge without `-e`, without the backup zip, or with the test utility pointed at another site;
- settle a `conflict` or a `stopped:` by editing schema files by hand, or by removing a layer that is not in the plan;
- skip the tests before because "nothing changed yet": they are what makes the tests after a proof;
- push the removed layers' packages before the target;
- touch processes, DCM or rule addons: the toolkit refuses them (`merge writes objects and pages only`); they stay as they are;
- read or copy a client's record values into a case: the fixture's values are made up; `records("sample")` is for looking;
- apply a `layer ... merge` line without deciding every collision (`element:`, `method:`, `column:` or `cell:`) in `merge-decisions.json`;
- pass `--no-db-backup` on a client's environment without the human's approval line in the report;
- explain away a red baseline case (fix the baseline or stop; `accept` is never a choice for a red case);
- commit, branch or push to git.

No tool answers a step? Call `report_gap(kind="missing"|"misbehaved"|"by-hand", need, instead, script=<the file you wrote>, text=<a one-line query or command with no file>, task=)`
before going on; a merge step done by hand that is not recorded does not become a tool.
