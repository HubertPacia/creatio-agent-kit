---
name: creatio-architecture
description: Package-layer architecture for Creatio workspaces - the five-layer principle and its goals (rollback without data loss, no cycles, ownership), which level and package every kind of artifact goes to, the rules per level, architecture.json, rules and debt baseline, artifact placement with arch-place, the layer gate in precommit and CI, and aligning a workspace with arch-split. Read for "architecture", "which package does X go to", "which level", "align the packages", "the layer gate", or "the debt baseline".
version: 2
---

# Package architecture

Use this skill when deciding which level and package a new artifact belongs to (the author does it for every row of
the plan's artifacts table), configuring or enforcing the layer gate, or aligning an existing workspace into layers.
The naming and build rules inside a layer are [creatio-standards](../creatio-standards/SKILL.md).

## The principle and its goals

Each package is an architectural layer, dependencies point downward only, and the dependency graph is acyclic. Four
goals decide every placement:

- **Safe rollback.** Level-4 business logic can be rolled back while level 1 - and the data users already entered in
  its new columns - stays in place. Technically: the object in level 1 holds the structure, a replacing object in
  level 4 holds the behaviour (defaults, required flags, filters, rules).
- **No cycles and no bridge packages.** A bridge package exists only to hold logic that spans two others (Sales and
  Service) because neither may depend on the other; bridges multiply and blur ownership. Shared logic goes into a common
  package the domains depend on, or domains depend in one direction only.
- **Clear ownership.** Hard-code and no-code developers work in separate layers; the data model has one owner (the
  architect or a senior analyst), so no junk columns, no objects with default names.
- **Predictable deployment.** It is always known which package holds which kind of change and what has to be compiled:
  level 3 compiles, the others do not.

| Level | Package (the standard's names) | Holds | Depends on |
|---|---|---|---|
| 1 | `UsrObjects` | objects and their columns only - no filters, defaults or required flags; columns added to shared base objects (`Contact`, `Account`) too | platform packages |
| 2 | `UsrData` | data bindings (system settings, lookup values, roles) and SQL scripts | 1 |
| 3 | `UsrSourceCode` (plus `UsrIntegration` on larger projects) | C#, event listeners, services, processes with script or user tasks, client modules, Angular remote modules | 1-2 |
| 4 | `UsrNoCode`, or one package per domain (`UsrSales`, `UsrService`) | object replacements without columns (defaults, required flags, business rules), pages with their bindings (`SysModule`, `SysModuleEdit`, section, detail and case bindings), page and section overrides, processes without script tasks, cases, campaigns, no-code web services, add-ons | 1-3 |
| 5 | `UsrBatch` (optional) | one-off mass-update processes, removable after use | 1-4 |

An existing `DependsOn` between two level-4 domain packages is kept and listed (`kept UsrSales -> UsrService
(cross-domain)`). Any dependency cycle or upward dependency is refused.

## Which level for which artifact

The author writes the level and the package into the plan's artifacts table (`Package` column); with `architecture.json`
the package is `describe.py arch-place <config> <kind> <name>`'s answer, without it the level comes from this table and
the package names are a question to the human (the standard's names above are the assumption).

| You are adding | Level | `arch-place` kind | Note |
|---|---|---|---|
| an object, a column (on your own or a platform object) | 1 | `object`, `column` | the only place a column is created |
| a lookup object | 1 | `object` | its rows are level 2 |
| lookup rows, a system setting with its value, a role | 2 | `binding` | `data/data.py` |
| a SQL script | 2 | `sql` | backward compatible: the gate's `sql-backward-compatible` |
| C#, a service, an event listener, a remote module | 3 | `source` | compiles; unit tests beside it |
| a process with a script task or a user task | 3 | `process-script` | called from level 4 as a subprocess |
| a page (Freedom UI or Classic), a section, a detail, their bindings | 4 | `page`, `page-binding` | the binding travels with its page, never in level 2 |
| a default value, a required flag, a filter, a business rule | 4 | `rule` | on the replacing object or the page |
| a process without a script task, a case, a campaign, a no-code web service, an add-on | 4 | `process` | one package or the domain's |
| a one-off mass update | 5 | `process` | removed after it ran |

## The rules per level

- **Level 1 - governance of the shared data model.** One data model for every stream (stream-specific models end in
  cycles). Every object has an owning stream that approves its changes; changes are additive and backward compatible
  (a deletion or a type change goes through the standard's deprecation step); every column carries the task key; the
  shared package deploys first - structure without behaviour is safe to deploy early.
- **Level 2.** Data bindings move values between environments in both directions (new lookup rows DEV -> PROD, rows
  made on PROD back to DEV). A page binding never: it depends on its page and would survive a level-4 rollback pointing
  at nothing.
- **Level 3 never references level 4.** A process with a script task does not open a level-4 page or call a level-4
  process: the dependency would point upward. Pattern: the level-3 process is a subprocess called from level 4,
  parameters passed explicitly, errors returned to the caller; a small script is better a C# service in level 3 called
  from a level-4 process, which keeps the process entirely in level 4. Integrations get `UsrIntegration` (level 3,
  depends on level 2; level 4 depends on it) so an external change touches one package.
- **Level 4 is the interface layer.** Pages, rules and processes say how the system behaves and call level 3. Option
  1, one package `UsrNoCode`: small and medium projects. Option 2, domain packages with the same inner structure, shared
  logic in a common no-code package below them. A page or section override that needs more than a few lines calls a
  level-3 module.
- **General.** No cycle between project packages; every schema belongs to exactly one layer by its kind and content;
  the `Custom` package is never used and never transferred; a package the designer generated on its own (the feature
  `Feature-UseSchemaDesignPackageUIdByHierarchy` was on) is a defect: its content moves to the right layer, the package is
  removed.
- **Several streams or applications.** Levels 1-2 and shared code live in one repository and deploy on their own;
  stream packages in a repository per stream, each stream on its own branch and environment, merged per schema into the
  release branch. Anything in the lower layers that runs by itself (a listener, a timer) ships behind a feature toggle.
  Several applications: one hierarchy each, shared objects in a common base hierarchy every application depends on -
  agreed with DevOps first.
- **Rollback.** A defect in business logic: restore the previous version of the level-4 (and, if needed, level-3)
  packages; level 1 stays, the data survives. The procedure belongs to the project's CI/CD.

## The config (`architecture.json`)

Committed at `<workspace>/architecture.json` and referenced by `paths.architecture` in `project.json`:

```json
{
  "levels": [
    {"level": 1, "package": "UsrModel", "dependsOn": ["CrtBase"]},
    {"level": 4, "packages": ["UsrSales", "UsrService"]}
  ],
  "exceptions": [
    {"schema": "UsrLegacy", "package": "UsrSales", "why": "retired next release"}
  ],
  "rules": [
    {"id": "no-domain-to-data", "kind": "deny-edge", "from": 4, "to": "UsrData*", "source": "architect 2026-12-01"},
    {"id": "sales-api", "kind": "contract", "domain": "UsrSales", "exposes": ["UsrOrder", "UsrQuote*"]},
    {"id": "budget", "kind": "budget", "max-depends-on": 12, "max-cross-domain-refs": 40, "max-layers-per-object": 3}
  ]
}
```

A new project starts from the standard's five packages: levels 1 to 5 as `UsrObjects`, `UsrData`, `UsrSourceCode`,
`UsrNoCode`, `UsrBatch`, each `dependsOn` the one below, plus a `prefix` rule with the project's prefix.

Level 4 also accepts a domain glob map (`"packages": {"UsrSales": ["UsrOrder*", "UsrQuote*"], "UsrService": ["UsrCase*"], "*": "UsrApp"}`) so `arch-place` picks the domain package by schema name (`*` is the default).

**Built-in checks and declared rules:** `level-1` (objects and new columns outside level 1), `levels` (upward `DependsOn`), and `cycle` (any `DependsOn` cycle) always run. Declared rule kinds in `rules` are `deny-edge`, `contract`, `budget`, `sibling-replacement`, `prefix`, `sql-backward-compatible`, `initial-installation-binding`, and `kinds-per-level`.

**Debt baseline (`arch-baseline.json`):** committed beside `architecture.json` to adopt the gate on a brownfield workspace. Running `arch-check --baseline write` records the observed budget maxima into `architecture.json` and writes every current violation (`{rule, source, target}`) to `arch-baseline.json`. Listed violations are grandfathered (counted, not printed, not blocking); only new violations fail. The ratchet only goes down: a later `--baseline write` drops resolved violations and never adopts new ones.

## The commands

Run CLI commands from `creatio-knowledge-base/no-code/tools` (on Windows use `py -3` instead of `python`).

- **Check the workspace and rules:**
  `python describe/describe.py arch-check <workspace> --config <file> [--json] [--baseline write]`
  Prints one line per finding (`object  UsrThing defined in UsrDomain: move to UsrModel (1 own columns)`, `columns Account in UsrDomain: 2 new (UsrRating*=, UsrNote): split to UsrModel`), `keep` / `kept` lines, and one `rule <id>: <source> -> <target> via <via> [<confidence>] fix: <fix>` line per rule violation; ends with totals and grandfathered count. Exits 1 on any un-grandfathered violation. `--json` prints `{status, configHash, violations, grandfathered, counts, kept}`.
- **Split objects and columns into level 1:**
  `python describe/describe.py arch-split <workspace> [<Schema> ...] --config <file> [--apply]`
  Without `--apply`, prints the move/split plan, package creation, and `DependsOn` changes and ends with `(dry run; --apply writes)`. With `--apply`, moves object definitions (keeping schema UId, rewriting package UId `B6`) and new columns (keeping column UId and captions; leaving required flag `E2` and default `E12` in the domain layer), deletes domain layers left with nothing of their own, and updates `DependsOn`. Exits 1 on a stop (cycle through a lookup, column name conflict, missing dependency UId) without writing.
- **Place a new artifact:**
  `python describe/describe.py arch-place <config> <kind> <name>`
  Prints the target package name for `kind` in `object`, `column` (level 1); `binding`, `sql` (level 2); `process-script` (including user tasks), `source` (level 3); `page`, `page-binding`, `rule`, `process` (level 4). Exits 2 on an unknown kind or unconfigured level.
- **MCP gates:**
  - `ci("check", packages, architecture="<file>", json=False)` runs `pipeline.py check --architecture <file>` (package rules plus the layer gate; `json=True` returns the architecture JSON report).
  - `precommit_check(workspace, project="<project.json>")` runs staged-file checks, enterprise lint, and the layer gate using `paths.architecture` from `project.json` (or `<workspace>/architecture.json`); prints `arch: <line>` problems and `exit code 1` on any violation.

## Procedure: aligning a workspace

1. **Backup.** Archive the whole `<workspace>/packages` folder outside the repository before changing any file (`backup/packages-<date>.zip`).
2. **Check.** Run `python describe/describe.py arch-check <workspace> --config <file>` and read the output whole: every object definition, column split, `kept` cross-domain link, and rule violation.
3. **Dry run.** Run `python describe/describe.py arch-split <workspace> [<Schema> ...] --config <file>` without `--apply` and read every move, `depends` change, and stop line. If a lookup causes a cycle, move the lookup object first (or in the same run).
4. **Snapshot before.** For every affected object run `python describe/describe.py snapshot <Obj> --workspace <workspace> --out <before>/<Obj>.snapshot`.
5. **Apply.** Run `python describe/describe.py arch-split <workspace> [<Schema> ...] --config <file> --apply` (files only; push level 1 first when deploying, then the packages that gained `DependsOn` level 1).
6. **Verify.** Run `snapshot` again into `<after>/<Obj>.snapshot` and `python describe/describe.py compare <before>/<Obj>.snapshot <after>/<Obj>.snapshot`: only the `layers:` line may differ (`--ignore-layers` prints `same`, exit 0). Run `python describe/describe.py merge-plan <workspace> <Obj>` to confirm 0 replacing layers remain to merge, plus `objects/objects.py validate` and `ci("check", packages, architecture="<file>")`.
7. **Baseline what stays.** For legacy violations that remain deferred, run `python describe/describe.py arch-check <workspace> --config <file> --baseline write` and commit `arch-baseline.json` beside `architecture.json`.

## Never

- Never run `arch-split --apply` without a full package backup and a dry run read whole first.
- Never edit a layer's metadata or schema files by hand to settle a conflict or a `stop` line.
- Never put a column, a default or a page binding into a level the table above does not name for it to "save a package": the gate refuses it and a rollback would lose data or leave dangling bindings.
