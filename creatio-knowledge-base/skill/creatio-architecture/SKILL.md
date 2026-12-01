---
name: creatio-architecture
description: Package-layer architecture for Creatio workspaces - the five-layer principle, architecture.json config, rules and debt baseline, artifact placement with arch-place, the layer gate in precommit and CI, and aligning a workspace with arch-split. Read for "architecture", "which package does X go to", "align the packages", "the layer gate", or "the debt baseline".
version: 1
---

# Package architecture

Use this skill when deciding which package a new artifact belongs to, configuring or enforcing the layer gate, or aligning an existing workspace into architectural layers.

## The principle

Each package is an architectural layer, dependencies point downward only, and the dependency graph is acyclic so a rollback of level-4 business logic keeps level-1 user data intact:

1. **Data model (level 1):** objects and their columns only (no filters, defaults, or required flags), including columns added to shared base objects (`Contact`, `Account`); depends on platform packages only.
2. **Data and SQL (level 2):** data bindings (system settings, lookup values, roles) and SQL scripts; depends on level 1.
3. **Source code (level 3):** processes with script or user tasks, C#, Angular remote modules, and JS modules; depends on levels 1 and 2.
4. **No-code logic (level 4):** object replacements without columns (defaults, required flags, business rules), pages with their bindings (`SysModule`, `SysModuleEdit`, section and case bindings), rules, processes without script tasks, add-ons, cases, campaigns, and no-code web services - one package, or one per domain (`UsrSales`, `UsrService`); depends on levels 1-3.
5. **Batch (level 5, optional):** one-off mass-update processes; depends on levels 1-4.

An existing `DependsOn` between two level-4 domain packages is kept and listed (`kept UsrSales -> UsrService (cross-domain)`). Any dependency cycle or upward dependency is refused.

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
- Never `--force` past a `cycle` violation: drop a `DependsOn` or move the referenced object down to level 1 first.
- Never treat a `grandfathered` violation in `arch-baseline.json` as a licence to add a new violation or raise a budget.
