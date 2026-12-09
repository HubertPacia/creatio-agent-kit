---
description: The project of a Creatio task - write the test framework's environment from project.json (sync), bootstrap the unit-test project (tests-init), and apply a project folder of dev DSL files (objects, rules, processes) to a package as one unit with one dry-run report, every unknown column and one push (apply).
---

# Project environment synchronization

`python no-code/tools/project.py sync <project.json> | --project <project.json> [--framework <folder>]`
copies `environment.url`, `login`, and `password` from the project into the test
framework's `Configuration/creatio.env.config.json`. The framework defaults to
`paths.testFramework`, relative to `project.json` when not absolute.

`Users` is merged by `Username` (S49-T03): the project's login is updated or added as the first user (the framework's
default), every other configured user is kept, so a task's test users survive a sync. `AllowDevOnly` is written both ways
(`true` when `environment.kind` is `dev`), `ClioEnvironment` is `environment.clioName` and is removed when the project has
none. The config is one file for every site: a run prints `site: <BaseUrl> (clio <ClioEnvironment>)` as its first line.

The tests layout (S51-T01): when `package.workspace` has a `tests/` folder, `sync` also writes `CasesFolders` = every
`<workspace>/tests/<Pkg>/e2e`, `ProcessCasesFolders` = every `.../integration`, `PagesFolders` = every `.../pages` (with
`--package <Pkg>` that package's only), replacing the three lists: the shared config then serves the project's tests, not the
kit's `Cases/`. `sync` creates the missing tier folders (`unit`, `integration`, `e2e`, `pages`) of an existing `tests/<Pkg>`
and prints `created <Pkg>/<tier>`; `--package` of a package with no
`tests/<Pkg>` is an error. A project without `package.workspace` or without `tests/` keeps the lists as they are. The
framework's `--package <Pkg>` (MCP `run(package=)`) then re-tests the package from those folders.

`paths.platform` (optional, S31-T09): the local platform install (its root, `Packages`, or `Terrasoft.Configuration/Pkg`);
`describe.py index` reads the base captions from it once (`describe/README.md`, "The platform captions").

Existing unrelated configuration and case folders are retained; new files use
`./Cases`. The command prints changed field names, never credentials. The project
file is the source of truth; do not copy credentials back from the framework.
When an existing file changes it is rewritten as JSON; its comments and formatting
are not retained.

## The unit-test project: `tests-init` (S46-T09)

`python no-code/tools/project.py tests-init <project.json>` makes `package.workspace` run the package's unit tests, each step
answering `exists` on a second run: a clio workspace (`clio create-workspace --empty`; `Packages` and `ApplicationVersion`
from `package.name` and `environment.platformVersion`), the package project `Files/<Pkg>.csproj` + `Directory.Build.targets`
(clio's template: `add-package` in a scratch workspace, its `Libs/*.dll` left out; `scaffold.py package` writes the same files), `clio new-test-project --package <Pkg>` (its files then moved into `tests/<Pkg>/unit/`, the S51 layout, and the empty folders `integration/`, `e2e/`, `pages/` beside it, the line `created tests/<Pkg>/{integration,e2e,pages}`, so the first `sync` writes all three lists: the project's
`../../` paths get one level more and the solution's entry follows; a project already directly in `tests/<Pkg>/` is used where
it is, with `test project: exists at the legacy location tests/<Pkg>/ - move it to unit/`),
the test binaries copied from `paths.unitTestBin` into clio's layout `.application/net-framework/core-bin` (+ the newest
`conf/bin/*/Terrasoft.Configuration.dll` into `.application/net-framework/bin`; a copy, not a link, so a clio refresh never
deletes inside an install), `app.config` beside the test project with a binding redirect for every `Terrasoft.*` / `Creatio.*` assembly
of those binaries (the clio test kit is built on 8.3.2.4166 / 8.3.3.1767; without it `FileLoadException` in `SetUp`), then
`paths.unitTests`, `paths.solution` and `commands.unitTests` into project.json and the line `run the unit tests: dotnet test
"<solution>" -c dev-nf`. No `paths.unitTestBin` and no binaries in the layout: the line says so and the exit is 1.

**Which binaries (the decision).** Two local installs serve two builds, and project.json is the only place their paths live:
`paths.platformBin` is the site version's `Terrasoft.WebApp/bin`, the one `push.py --build` compiles the package's dll against
for the push, and `paths.unitTestBin` is any local bin the clio test kit accepts (8.3.2 or newer), the one the unit tests run on.
A version is matched by prefix only where it matters, for the push: `Terrasoft.Core.dll`'s FileVersion of the bin must start
with `environment.platformVersion` (`8.2.3` matches `8.2.3.1351`), else the push stops at `build`; there is no version map
outside the project (`--bin` overrides `paths.platformBin` for one push).

## Commands

<!-- commands:start -->
```
python project.py apply <package> <folder> [--dry-run] [--project <project.json>] [--push -e <env>]  objects, rules, processes: one report, one push
```

| command | what it does |
| --- | --- |
| `sync` | write the framework environment from project.json |
| `tasks-from-csv` | one task folder per row of a tracker's CSV export |
| `tests-init` | make the workspace run the package's unit tests; write the run command into project.json |
| `apply` | apply a project folder (objects/, rules/, processes/, pages/) to a package: one report, one push |
<!-- commands:end -->

## Apply a project folder: `apply` (S65-T06)

`python no-code/tools/project.py apply <package> <folder> [--dry-run] [--project <project.json>] [--push -e <env>]` builds a
task's structure from a folder of dev DSL files in one command; the site sees one push.

### How it is stored

```
<folder>/objects/*.toon             objects and columns    (format: tools/objects README, "The dev DSL file")
<folder>/rules/*.rules.toon         one target's rules     (tools/rules README)
<folder>/processes/*.process.toon   processes, nested rows (tools/process README)
<folder>/pages/*.page.toon          a stop: pages.py has no apply yet
```

The order is objects, rules, processes, pages; inside `objects/` file name order, except that a file defining an object
another file uses as a lookup goes first (the S60 rule across files); two files using each other's objects are a stop (put
them in one file). Every file runs through its toolkit's `apply_file` - nothing of the format is implemented here.

### What the tool writes

- Every file applies in a scratch copy of the workspace (the packages without `Files/` and `Assemblies/`, and
  `.creatio-bases`), so the objects of `objects/` are known to `rules/` and `processes/` in the same run - the column
  resolver (`describe/columns_resolve.py`) sees them as it sees any object of the workspace.
- The report: per file its path and the lines `apply --dry-run` prints for it, then the stops of the whole folder
  (`stop: <kind>/<file>: ...`, every unknown column with its nearest names), then `stopped: N stop(s); nothing written`.
  A stop anywhere writes nothing anywhere; exit 1.
- No stop: the changed files of the scratch copy are copied into the workspace (`written: <n> in <Pkg>, ...`); `--dry-run`
  prints `dry run: nothing written; files that would change: ...` instead. The last lines are `describe.py brief` of the
  result (of the scratch copy on a dry run).
- Re-run is the per-file diff: add and change, never delete. An object, rules or process schema of the package that no file
  of the folder defines is a line `note <Schema> is in <Pkg> and in no file of the folder; nothing deleted`.
- `--push -e <env>`: `push.py <pkg> -e <env> --probe` (and `--skip-drift`, `--skip-sql-dates` when given) once per changed
  package, in DependsOn order - with `paths.architecture` the objects land in their structure package and the replacing
  copies in the package given, so the structure package is pushed first; no file changed: the package given. A failed push
  stops the rest. `--dry-run --push` prints the commands.
- `--project` gives the version stamp of new schemas (`environment.platformVersion`) and `paths.architecture`; `-e` also lets
  a process file read lookup rows from the site, as `proc.py apply -e` does.

### Verified

Offline: `tests/fixtures/UsrProject` (two objects and a lookup in two files, rules on both objects, a process with a
signal start, a nested filter, a gateway and a modify) on a fresh package: the dry run writes nothing, the apply writes six
schemas, the re-run prints only `=` lines and writes nothing. The live run on the 8.3.2 test site is the story's next step.

### Checks

`python no-code/tools/project/tests/test_project_tools.py` (the `test_apply_*` functions).
