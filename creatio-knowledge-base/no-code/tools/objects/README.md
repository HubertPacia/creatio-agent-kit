---
description: Creatio objects (entity schemas) of 8.x as package files - create objects, lookups and replacing objects of base objects (Contact, Account), change base (inherited) columns, add, change and remove columns (types, lookups, required, default, index, cascade, weak reference...), object flags (virtual, rights, change log, deactivation), captions in every culture; push applies the table; probe compares metadata with the database.
---

# Object and column tools

Scripts that create and change Creatio **objects** (entity schemas) as **package files**, the
route that avoids clio's object commands and their 8.2 traps (no date-only column, no
Decimal0, captions in en-US only). Pure Python standard library.

| File | What it does |
| --- | --- |
| `objects.py` | CLI (the commands are listed under Commands) |
| [`../creatio_schemas/entity/`](../creatio_schemas/README.md) | the library (`EntitySchema`, flag catalog, parents and designer templates of 8.2.3, `database.check`) |
| `tests/` | `python tests/test_objects_tools.py` - round trip and edit checks on a real 8.2.3 export |

Verified on Creatio 8.2.3 (the test environment): an object changed only with these scripts (virtual and DB-view
flags off, three columns added, a foreign key switched from weak to cascade) and a new object
plus a new lookup were pushed with `clio push-pkg`; the platform built the tables - columns,
indexes, foreign keys with the right delete rule, the `Sys<Object>Right` table, `RecordInactive`
- `probe` matched every item, a date-only column came back as Date through DataService, and a
pull returned the same bytes. All 344 objects of the real packages in the workspaces (8.1-10.0,
own and replacing) round-trip byte-for-byte.

## Commands

<!-- commands:start -->
```
python objects.py inspect  <package> <Object>
python objects.py new      <package> <Object> --caption "Order" [--description "<text>"] [--parent BaseEntity|BaseLookup|<Object>] [--dry-run]
                                               parent: empty/BaseEntity, lookup/BaseLookup, or an own object of the package or workspace
python objects.py base     <package> <Object> --env dev                                fetch the base (replacing objects, other parents)
python objects.py new      <package> <Object> --replace [--dry-run]                    a replacing copy of a base object (after `base`)
python objects.py column   <package> <Object> add <Name> --type ShortText [--ref Contact] [--caption ..] [--default ..] [--on required indexed ..] [--off ..]
                                               [--refresh --env dev]                  fetch the base first
python objects.py column   <package> <Object> ref <Name> Account [--env dev]           a lookup added here points at another object
python objects.py column   <package> <Object> set <Name> [--on flag ..] [--off flag ..]
python objects.py column   <package> <Object> default <Name> <value | now | user | ->
python objects.py column   <package> <Object> type <Name> MediumText                  widen a text column only
python objects.py column   <package> <Object> caption <Name> en-US=".." [uk-UA=".."]
python objects.py column   <package> <Object> remove <Name>
python objects.py set      <package> <Object> [--on flag ..] [--off flag ..]          object flags
python objects.py caption  <package> <Object> en-US=".." [uk-UA=".."] | *=".."       (* = every culture)
python objects.py display  <package> <Object> <Column>
python objects.py validate <package> <Object>
python objects.py probe    <package> <Object> --env dev                                metadata vs the table (PostgreSQL)
python objects.py apply    <package> <file> [--dry-run] [--project ..] [--workspace ..] [--version ..] [--push -e <env> [--probe]]  objects and columns from a dev DSL file
```

| command | what it does |
| --- | --- |
| `new` | create an object (no columns yet) the way the 8.2.3 designer does |
| `base` | fetch the base of an object from an environment and cache it |
| `inspect` | flags, columns and problems |
| `validate` | problems; exit code 1 on errors (warnings do not count) |
| `column` | columns |
| `set` | change object flags |
| `caption` | set the object caption |
| `display` | set the display (primary) column |
| `probe` | compare the metadata with the table on an environment (PostgreSQL) |
| `apply` | create or update objects and columns from a dev DSL file |
<!-- commands:end -->

## The loop

```bash
python objects.py inspect UsrPkg UsrOrder                       # flags, columns, problems
python objects.py column  UsrPkg UsrOrder add UsrAmount --type Money --caption Amount --dry-run
python objects.py column  UsrPkg UsrOrder add UsrAmount --type Money --caption Amount
python objects.py column  UsrPkg UsrOrder add UsrManager --type Lookup --ref Contact --caption Manager --on required
clio push-pkg UsrPkg -e dev                                      # the platform updates the table
python objects.py probe   UsrPkg UsrOrder --env dev              # metadata vs the table
```

For a new object or a set of columns, start with the [dev DSL file example](#the-dev-dsl-file) and run
`objects.py apply UsrPkg UsrContract.toon`. For a single change, use `objects.py column` or `objects.py display`;
`objects.py new` creates one empty object. Use `--parent File` to inherit the stock File schema from the bundled metadata.
Other parents can come from the workspace or a cached base. Pass `--env dev` to fetch and cache a parent whose metadata
is unavailable locally.
The `new --description` option writes the schema?s `Description` resource and accepts text without a task key.

No second column (S31-T12): `column ... add` reads the site columns the last `describe.py index <ws> -e <env>` stored. A column
of that name in another package stops it with exit 1 - `UsrRegion exists on the site (dev, 2026-11-21) in package UsrOtherPkg:
reuse it (add that package to the workspace or reference the column); --force adds it anyway`; a physical column with no package
is a warning (it cannot be referenced). `new` stops the same way on a site-only schema of that name. Without a pass both say
`no site pass yet - run index --env <name>` and go on. The scaffold (`scaffold.py`) does not ask; `describe.py precommit` stops
its objects at commit time.

Stale caches: a column the cached base (`.creatio-bases`) lists is refused with its date -
`column Phone exists in the base cached 2026-11-06 from dev; objects.py base ... fetches it again`. `column ... add --refresh
--env dev` fetches the base first and checks a stopping site-pass row against the table on the site (`information_schema`): a
column the table no longer has is a note, not a stop. `base` itself always fetches.

A lookup that points at the wrong object: `column UsrPkg UsrOrder ref UsrContact Account` changes `S4` of a column this package
adds in place - same column UId, caption and flags (the target from the workspace, the stock catalogue or `--env`). The push
rebuilds the foreign key; values already stored must exist in the new table. An inherited lookup is refused.

## The dev DSL file

`objects.py apply <package> <file> [--dry-run] [--project ..] [--workspace ..] [--version ..]` creates or updates objects
and columns from a comma-separated `.toon` file: one block per object separated by a blank line, `#` comments, double-quoted
cells when a value holds a comma, rows positional (a row may stop early), everything off by default.
Add `--push -e <env> [--probe]` to push the target package after a successful apply and optionally run probes,
or combine it with `--dry-run` to print the push command without running it.

```text
# object:  Code,Caption,Comment,Parent,Flags
# column:  Code,Caption,Type,Comment,Flags,Default
UsrContractType,Contract type,[PROJ-1] contract kinds,lookup

UsrContract,Contract,[PROJ-1] contracts register,,t
UsrNumber,Number,text,,rip
UsrType,Type,UsrContractType,,i
UsrAccount,Account,Account,,i
UsrOwner,Owner,Contact
UsrStartDate,Start date,date
UsrAmount,Amount,dec2,,,0
UsrActive,Active,bool,,,true
```

| Row | Columns (positional) | Rules |
| --- | --- | --- |
| Object (head row) | `Code,Caption,Comment,Parent,Flags` | `Comment` starts with a task key (`[PROJ-1] ...`) and is written to the schema's `Description` resource item. `Parent`: empty = `BaseEntity`, `lookup` = `BaseLookup`, or an own object of the package, its workspace (must be in `DependsOn` when in another package), or an earlier block of the same file; other stock parents stop. |
| Column (item rows) | `Code,Caption,Type,Comment,Flags,Default` | Empty `Comment` inherits the object's comment; Creatio 8.2.3 entity resources carry no column description item, so column comments are not written to resources. `Default`: constant literal (booleans `true`/`false` written as `True`/`False`), or system variable: `now` on `datetime` (Current Time and Date) or `date` (Current Date), `user` on `Contact` (Current user contact) or `SysAdminUnit` (Current user); any other pair stops. |

Types: lower-case aliases (`text` ShortText, `mtext` MediumText, `ltext` LongText, `maxtext` MaxSizeText, `int` Integer,
`float` Float, `dec1`..`dec4` Float1..Float4, `dec8` Float8, `money` Money, `bool` Boolean, `date` Date, `datetime` DateTime,
`time` Time, `guid` Guid, `blob` Binary, `rich` RichText, `phone` PhoneText, `email` EmailText, `web` WebText, `secure`
SecureText, `color` Color; 8.3 only: `dec0` Float0, `money0`/`money1`/`money3`, `file` File, `image` Image), any exact
platform type name (`ShortText`), or a capitalised object name = `Lookup` to that object (from the package, the workspace,
the stock catalogue, or an earlier block of the same file).

| Column flag | Meaning | Object flag | Meaning |
| --- | --- | --- | --- |
| `r` | required | `v` | virtual |
| `i` | indexed | `V` | db-view |
| `s` | simple-lookup | `t` | track-changes |
| `w` | weak-reference | `o` | admin-operations |
| `c` | cascade | `c` | admin-columns |
| `t` | track-changes | `r` | admin-records |
| `x` | sensitive | `n` | deny-rights |
| `m` | multiline | `a` | deactivation |
| `l` | localizable | `s` | ssp |
| `k` | masked | `e` | live-editing |
| `f` | format-validated | | |
| `d` | copy-on-duplicate | | |
| `p` | display column | | |

Re-running `apply` diffs against the package: missing columns are added; flags, defaults, captions and widening
text types are updated; a different parent, non-text type change or lookup target stops; columns present in the package
but absent from the file produce a `note` line and are never removed. Every block is parsed and checked before any file is
written, so a stop writes nothing; `--dry-run` prints the same lines without touching the package.

**Package levels:** when `--project` names a `project.json` with `paths.architecture`, `apply` resolves the level-1
structure package through `architecture.place(config, "object", code)` (pass `--workspace` when `<package>`'s parent folder
is not the workspace). When the structure package differs from `<package>`, the object definition, every column and its
structure flags (`i s w c t x m l k f d p`) go to the structure package, while `r` (required) and non-empty defaults go to
a replacing object in `<package>` (created only when at least one column carries `r` or a default, with the same task-key
description). The replacing object's base is built from the workspace files without a site (`hierarchy.base_from_workspace`)
and cached under `.creatio-bases/`; `<package>` gains a `DependsOn` entry to the structure package when missing; output
lines name the package (`+ column UsrObjects/UsrContract.UsrNumber ...`, `~ replacing UsrNoCode/UsrContract.UsrNumber required`).
When `--project` has no `paths.architecture` or the structure package is `<package>`, everything lands in `<package>`.

## Replacing objects and base columns

A replacing object (your package's `Contact`, `Account`) is a diff against the **merged base**:
every copy of the object in the packages your package depends on, merged in the platform's order.
That base is not in the workspace, so fetch it once:

```bash
python objects.py base     UsrPkg Contact --env dev          # -> <workspace>/.creatio-bases/UsrPkg/Contact.json
python objects.py new      UsrPkg Contact --replace          # the replacing copy, as the designer writes it
python objects.py column   UsrPkg Contact set Phone --on indexed
python objects.py column   UsrPkg Contact type Zip MediumText
python objects.py column   UsrPkg Contact default DoNotUseSms True
python objects.py column   UsrPkg Contact caption Dear en-US="Salutation"
python objects.py column   UsrPkg Contact add UsrLoyalty --type Integer
clio push-pkg UsrPkg -e dev && python objects.py probe UsrPkg Contact --env dev
```

`base` calls the platform's own `tsp_GetSysSchemaParentsInPackageHierarchyByPackage` and merges
the copies farthest first (SchemaLevel, PackageLevel), copies on one level in the order the
function returns them - the same order the designer uses (its `EG1.BK8` names the events
process of the copy merged last; a sort by name or by `HierarchyLevel` gets it wrong). The
cache is valid until the platform or the packages below yours change; fetch again then. Every
command that touches an inherited column or an object flag says so when the base is missing.

What a base column takes, and how it is written:

| Change | Line | Allowed |
| --- | --- | --- |
| a flag (required, indexed, cascade ...) | `+ / = / - D2.["uid"].<key>` against the base value | yes |
| default (constant or `now`/`user`) | `= / + D2.["uid"].E12 {...}` | yes |
| caption | `Columns.<Name>.Caption` in the package's resources (en-US or any culture) | yes |
| type | `= D2.["uid"].S2 "<type>"` | only a text column growing: ShortText > MediumText > LongText > MaxSizeText |
| remove, rename, any other type change | - | refused: the column and its data belong to the base |

## How an object is stored

`Schemas/<Object>/metadata.json` is a **diff against the parent schema** - for an own object
the parent is `BaseEntity` or `BaseLookup`, for a replacing one the base object:

```
+ MetaData.Schema.D2 {column}                 a column this package adds (edited in place)
~ MetaData.Schema.D2 [uids]                   the column order
= MetaData.Schema.D2.["uid"].E6 false         an inherited column's property differs from the parent
+ MetaData.Schema.D10 true                    a key the parent does not have (IsDBView)
- MetaData.Schema.D1                          a parent key removed: BaseEntity is virtual, "- D1" makes a real table
```

So a change is written as `=`, `+` or `-` depending on the parent's value; the tools compute
the effective schema (parent + diff) and write the line the platform would. `BaseEntity` and
`BaseLookup` ship as assets (exported from 8.2.3); a parent that is an own object of the
workspace is read from it. With an unknown parent (a replacing `Contact`, say) the tools still
add, change and remove the columns this package adds; inherited columns and object flags need
the parent and are refused.

`properties.json` repeats some object flags (`IsVirtual`, `IsTrackChangesInDB`,
`AdministratedBy*`, `IsSSPAvailable`, `UseLiveEditing`); `set` keeps both in step and `validate`
reports a mismatch. Column captions are `Columns.<Name>.Caption` (en-US, as the designer writes);
the object caption goes to **every culture of the package** - a culture without it shows the
parent's caption ("Base object").

## Flags

| Column (`--on` / `--off`) | Key | Object (`set --on / --off`) | Key |
| --- | --- | --- | --- |
| required | E2 | virtual | D1 |
| indexed | E6 | db-view | D10 |
| simple-lookup | E20 | track-changes | D24 |
| weak-reference (no foreign key) | E8 | admin-operations / -columns / -records | D15 / D16 / D17 |
| cascade (ON DELETE CASCADE) | E9 | deny-rights | D26 |
| track-changes | E16 | deactivation (adds RecordInactive) | D32 |
| sensitive | E23 | ssp (portal) | D33 |
| multiline, localizable, masked, format-validated | E19, E21, E22, E25 | live-editing | D38 |
| copy-on-duplicate (on by default) | E5 | | |

A new lookup column is indexed and a simple list, as the designer makes it; `--off` either.
A default: `--default <value>` (constant, booleans `True` / `False`; or `now` on `DateTime`/`Date`, `user` on `Contact`/`SysAdminUnit`).

## Traps (verified on 8.2.3)

- **"Required" and a constant default are application-level.** A required lookup stays
  nullable in the table, and a base Boolean whose default became True keeps `DEFAULT false` in
  the database; the platform applies both when it saves through the entity layer. A direct SQL
  insert does not see them.
- **The designer writes noise into a replacing object**: `- D2.["uid"].E16` followed by
  `+ D2.["uid"].E16 false` for every column, and edits of the events process (`EG1.BK4...`). The
  tools keep such lines and do not produce them; the platform accepts a replacing object
  without them.

- **A virtual or DB-view object keeps its table as it is.** The designer's "virtual" removes
  `- D1`, and then a push changes nothing in the database - no new indexes, no foreign key
  changes, no rights table. `validate` warns, `probe` says so.
- **A designer-saved object is "modified locally"** (`SysSchema.IsChanged` / `IsLocked`) and
  `push-pkg` skips it, like any designer-saved schema. Pull it, clear the two flags for that
  schema, then push the files.
- **Weak reference + cascade together** is contradictory (no foreign key, so nothing to
  cascade); `validate` warns.
- **Float0, Money0, Money1, Money3 exist only from 8.3**; `add` refuses them for an 8.2 schema.
  Date-only columns work (`--type Date`), unlike through clio.
- Removing a column or changing its type affects data in the table; the tools remove only
  columns this package added and never change a type.

## Not covered

Indexes over several columns (`D6`), other system-value defaults (`FB1: 3` beyond `now`/`user`) and autonumbers
(`FB1: 4`) are kept when present but not built; inherited columns need the fetched base;
`probe` does not report an index the metadata no longer asks for (8.2.3 dropped it); `probe` reads
PostgreSQL only; the embedded events process (`EG1`) is passed through untouched.
