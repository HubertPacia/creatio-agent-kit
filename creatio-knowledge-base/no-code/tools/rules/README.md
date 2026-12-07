---
description: Freedom UI page business rules and object (entity) business rules of Creatio 8.x as package files - create, edit, disable, remove; required, read-only, show/hide, set values, filter lookup; replacing addons of base objects; proof through the platform rule engine.
---

# Business-rule tools

Scripts that create and change Creatio **business rules** (object level and Freedom UI page
level) as **package files**, then prove them on an environment through the platform's own rule
engine. Pure Python standard library.

| File | What it does |
| --- | --- |
| `rules.py` | CLI (the commands are listed under Commands) |
| [`../creatio_schemas/rules/`](../creatio_schemas/README.md) | the library behind it (`RuleSchema`, spec builder, action registry, both storage forms, `RuleEngine`); import it for anything the CLI does not cover |
| `tests/` | `python tests/test_rules_tools.py` - round trip and build checks on a real 8.2.3 export |

Verified on Creatio 8.2.3 (the test environment): rules built only with these scripts were pushed with
`clio push-pkg`, loaded by the rule designer's own service, executed by the platform's rule
engine with the expected actions, and pulled back byte-identical (only the descriptor date
loses its milliseconds). The metadata of 134 rule schemas from real packages (8.2, 8.3, 10.0)
round-trips byte-for-byte; so do their resources, except one third-party repo whose git
checkout had turned them into LF.

## Commands

<!-- commands:start -->
```
python rules.py inspect  <package> <Target>
python rules.py new      <package> <Target> [--parent-uid U] [--target-uid U --kind entity|page] [--version 8.3.2.4199]
python rules.py add      <package> <Target> --spec rule.json        (one rule or a list; see README for the spec)
python rules.py apply    <package> <file> [--dry-run] [--no-resolve] [--project <project.json>] [-e <env>]  (one target from a dev DSL file)
python rules.py replace  <package> <Target> <Rule> --spec rule.json (rebuild keeping UId, name and caption key)
python rules.py remove   <package> <Target> <Rule>
python rules.py enable   <package> <Target> <Rule> | disable <package> <Target> <Rule>
python rules.py remove-base <package> <Target> <BaseRuleUId>        (replacing addon only)
python rules.py caption  <package> <Target> <Rule> en-US=".." [ru-RU=".."]
python rules.py validate <package> <Target>
python rules.py probe    <package> <Target> Attr[:Type]=value .. (--env dev | --project <project.json>) [--trigger Attr ..] [--state Create]
                         entity: run the deployed rules in the platform engine; page: list the rules served to it
python rules.py to-case  <package> <Target> [--env <env>] [--page-file <file>] [--out <folder>]
                         write a UI test .act case from the folded rules over every add-on layer
```

| command | what it does |
| --- | --- |
| `new` | create the addon <Target>BusinessRule (own, or replacing with --parent-uid) |
| `inspect` | the rules, decoded, and the changes to base rules |
| `validate` | problems; exit code 1 on errors (warnings do not count) |
| `add` | add rules from a spec file |
| `apply` | apply one target's rules from a dev DSL file |
| `replace` | rebuild a rule from a spec keeping its UId, name and caption |
| `remove` | remove a rule with its generated rules |
| `enable` | enable a rule (a base rule by UId) |
| `disable` | disable a rule (a base rule by UId) |
| `remove-base` | replacing addon: delete a base rule by UId |
| `caption` | set a rule caption |
| `probe` | prove deployed rules on an environment |
| `to-case` | write an .act UI test case from the folded rules of the target |
<!-- commands:end -->

`new` reads `environment.platformVersion` from `--project` or from `project.json` in the workspace or its parent,
and warns when it falls back to the default version.

## Where rules live

One addon schema per target, `<Target>BusinessRule` (AddonSchemaManager, `AddonName`
`BusinessRule`):

```
Schemas/<Target>BusinessRule/{descriptor,metadata,properties}.json
Resources/<Target>BusinessRule.Addon/resource.<culture>.xml
```

`properties.json` binds it: `TargetSchemaManagerName` is `EntitySchemaManager` (object rules,
they apply on every page of the object) or `ClientUnitSchemaManager` (rules of one Freedom UI
page); `TargetSchemaUId` is the **base** schema's UId (for a replacing copy of `Contact`, the
UId of `Contact` itself).

`metadata.json` comes in two forms and the tools keep each as it is:

- **own addon** - full JSON, rules in `MetaData.Schema.AD4.BRS1`. Used when the target was
  created in the package, or a base target has no rules yet.
- **replacing addon** - when a base package already has `<Target>BusinessRule`, the copy in
  your package is a line diff: `+ MetaData.Schema.AD4.BRS1 {rule}` adds a rule,
  `+ MetaData.Schema.AD4.BRS1.["<uid>"].BR4 false` disables a base rule,
  `- MetaData.Schema.AD4.BRS1.["<uid>"]` deletes one, `~ MetaData.Schema.AD4.BRS1 [...]` is
  the order. No BOM, CRLF, no final newline.

Rule captions are `AddonConfig.Rules.<rule uid>.Caption`, en-US only (as the designer writes
them); the addon's `Caption` is in every culture of the target.

## The loop

```bash
clio pull-pkg UsrPkg -e dev --unzip true                      # or use the workspace copy
python rules.py inspect  UsrPkg UsrOrder                       # rules of the object, decoded
python rules.py add      UsrPkg UsrOrder --spec rule.json --dry-run
python rules.py add      UsrPkg UsrOrder --spec rule.json
clio push-pkg UsrPkg -e dev
python rules.py probe    UsrPkg UsrOrder UsrStatus=<guid> UsrAmount=0 --env dev --trigger UsrStatus
python rules.py probe    UsrPkg UsrOrder_FormPage --env dev   # page rules: what the page receives
```

`<Target>` is the object or page name; the addon name works too. A rule is addressed by its
name (`BusinessRule_1a2b3c4`), UId or caption.

## The spec

One JSON object per rule (a file may hold a list):

```json
{
  "caption": "Amount required for big orders",
  "logic": "and",
  "conditions": [
    {"left": "UsrStatus", "op": "equal", "value": "<status guid>"},
    {"left": "UsrAmount", "op": "filled"},
    {"left": "UsrOwner", "op": "not-equal", "sys": "CurrentUserContact"},
    {"left": "UsrManager", "op": "equal", "attr": "UsrOwner"}
  ],
  "actions": [
    {"type": "required", "items": ["UsrComment"]},
    {"type": "set", "values": {"UsrPriority": "<guid>", "UsrNote": "auto", "UsrOwner": {"sys": "CurrentUserContact"}, "UsrCity": null}}
  ]
}
```

- `when`: the conditions as text in the shared grammar ([creatio_schemas/expressions/README.md](../creatio_schemas/expressions/README.md)),
  `"when": "UsrAmount > 100; UsrOwner = sys:CurrentUserContact"`; added after `conditions`, so a spec may use either or both. An unquoted number or
  `true`/`false` is a number or a boolean, `attr:X` / `{Record:X}` an attribute, `sys:X` a system value, `setting:X` a setting.
  `op` of a `conditions` entry takes the same spellings as the text. `inspect` prints the `when` line in this grammar (`is null`, `is not null`, `=`).
  For a lookup column, a quoted row name (`"Cancelled"`) resolves to its Id from the package's data binding of the referenced object (`inspect` prints `<Name> (<Id>)`); a GUID works as before.
- `"conditions": []` (an empty list, no `when`) writes the designer's "always" case: a group condition with logic 1 and no conditions (S62-T08). A spec with no
  `conditions` key writes a case without a condition, as before.
- `op`: `filled`, `empty`, `equal`, `not-equal`, `contain`, `not-contain`; `greater`,
  `greater-or-equal`, `less`, `less-or-equal` only on 8.3+ (validate flags them on 8.2).
- right side: `value` (constant; `null` = empty lookup), `attr` (another column, `A.B` paths
  through lookups work), `sys` (`CurrentUser`, `CurrentUserContact`, `CurrentUserAccount`,
  `CurrentDate`, `CurrentDateTime`, `CurrentTime`), `setting` (a system setting code).
- types and lookup reference schemas are read from the workspace (entity columns, the page's
  `viewModelConfig` and data sources). For a target outside the workspace give `"type":
  "ShortText"` and, for lookups, `"ref": "Account"` in the condition.
- actions: `required`, `optional`, `readonly`, `editable` (both kinds); `show`, `hide` (pages
  only; items are **element names** of `viewConfigDiff`); `set` (objects only; `values` as
  above); `filter-lookup` (objects only):
  `{"type": "filter-lookup", "column": "City", "by": "Country", "source": "Country",
  "column_ref": "City", "source_ref": "Country", "populate": true, "clear": true}` = show in
  City only cities whose Country equals the record's Country; it adds the designer's two
  generated rules (clear City when Country changes, fill Country from the chosen City);
  `static-filter` (objects): `{"type": "static-filter", "column": "UsrType", "filter": <filter
  JSON of the designer>}`.
- page conditions name **attributes**; `PDS.Column` is accepted and mapped to the attribute
  bound to it. Element names and attribute names of a page are different things.
- optional: `name` (default `BusinessRule_<7 hex>`), `enabled: false`, `scope` (a list data
  source of a list page: writes `BRX2` / `BRT3`).
- triggers are derived: every attribute in the conditions (and the filter source) plus
  "data loaded".

## The dev DSL file

Run `rules.py apply <package> <file> [--dry-run] [--project <project.json>] [-e <env>]` for one target block.
The file uses CSV quoting and skips lines beginning with `#`. The target must resolve
to either an object or a Freedom UI page in the local workspace.

| Row | Cells, in order |
| --- | --- |
| Target | Target, Comment (starts with a task key such as `[PROJ-1]`) |
| Rule | Caption, When, Actions, Comment |

`When` uses the spec's condition grammar and may be empty. The spec has no rule
description field, so the optional rule comment stays in the DSL file.

```csv
UsrContract,[PROJ-1] contract rules
Amount required for big contracts,UsrAmount > 1000,required UsrOwner UsrStartDate
Owner defaults to me,UsrOwner is null,set UsrOwner=sys:CurrentUserContact
Closed contracts are read-only,UsrActive = false,readonly UsrAmount UsrStartDate | required UsrNumber
Filter the city,,filter UsrCity by UsrCountry via Country,[PROJ-1] the city belongs to the country
Filter active cities,,filter UsrCity where IsActive = true; UsrRegion = North
```

| Actions | Syntax |
| --- | --- |
| Object or page | `required`, `optional`, `readonly`, `editable`, followed by space-separated columns or page elements |
| Page | `show`, `hide`, followed by space-separated element names |
| Object | `set Col=value Col2=value`. Values include `sys:X`, `attr:X`, `setting:X`, numbers, booleans, `null`, and text. Quote a lookup row name containing spaces. |
| Object | `filter <Column> by <Column> [via <Column>]` filters the first lookup by the record's second lookup. Leave `When` empty. |
| Object | `filter <Column> where <condition>` applies a static filter to a lookup. The condition uses the lookup object's columns, the inherited ones of a stock parent included (`Name`, `Description` of a `BaseLookup` child), and accepts constants and bound lookup row names. |

Join actions with ` | `. Without `via`, apply derives the lookup object's comparison
column from the workspace or package base cache if exactly one column references
the same object as the second lookup. Use `via <Column>` to name that comparison
column directly. A static filter with `Country = sys:CurrentUserCountry` stops and asks for a constant or a lookup row name.
A `When` such as `UsrAmount between 1 and 2` stops and lists the designer's comparisons. Use `UsrAmount >= 1; UsrAmount <= 2`
on Creatio 8.3 or later for an inclusive range.
Apply matches rules by caption and prints `+`, `~`, or `=` for new, updated, or
identical rules. Updates retain the rule UId. Page rules appear in file order, including two rows that act on the same element.
For example, swapping `Show city,,show UsrCity` and `Hide city,UsrActive = false,hide UsrCity` prints
`~ rule order: Hide city, Show city`. For Classic page targets, apply directs you to `pages.py rules` (S28).
Rules missing from the file are
reported and kept. Dry runs print the same changes. A stop exits with code 1
before writing the add-on. Every stop of the file is printed at once. Every column the rules name (`when`, action columns,
`set` keys and `attr:` values, `filter` columns) must be on the target object: a misspelt one stops with the nearest names
(`UsrContract has no column UsrAmuont: did you mean UsrAmount`); on a page only the `when` attributes are checked, and a
target the workspace does not see whole is not checked. `--no-resolve` skips the check and prints `note columns not checked`.
An indented row stops (`row N: indented rows have no meaning in a rules file`). For a new add-on, apply takes the version from `--project`
or from `project.json` in the workspace or its parent. With no project and `-e` supplied,
it reads the version from the site. With neither, it uses the default version.

## Proving a rule: `probe` and `to-case`

Object rules run on the server: `ServiceModel/BusinessRulesEngineService.svc/Execute` is what
every Freedom UI page calls, so `probe` sends a record state and prints the actions:

```
BusinessRule_8c9965d: crt.SetValue UsrComment = "filled by rule"
BusinessRule_eb9103a: crt.SetReadonlyPropertyActionApplier UsrDate = true  (reset)
```

`(reset)` means the condition is false and the property returns to default. Give
`--trigger <Attr>` for "the user changed Attr" (default: the record was loaded) and
`--state Create` for a new record: **set-values are skipped when an existing record loads**,
they fire on a change or on a new record. Values: JSON literals or text; `Name:Type=value`
sets the type when the object is not in the workspace (a `null` without a type breaks the
engine with a NullReference). The probe state must include every column read by a
`>` or `<` comparison (for example, `UsrAmount:Float2=<n>`), or the engine returns "Cannot compare values".
A filter-lookup probe needs the source column set to an existing record ID to avoid an error in the platform's rule service.

Page rules execute in the browser. The two commands form a pair around a merge:

- **`probe`** (backend tier): for a page, calls `BusinessRulesManagerService.svc/GetBusinessRules`
  and lists the rules the server delivers to the page (run before and after a merge to confirm no
  rule was dropped); for an entity, runs the server rule engine directly.
- **`to-case`** (browser tier): folds `<Target>BusinessRule` over every add-on layer (workspace,
  and the site with `--env`) and writes an `.act` UI test case with one block per enabled rule
  (positive setup and assertions, then the condition made false and opposite assertions for
  `required`/`readonly`/`show`/`hide` and reset checks for `set`), using `--page-file` or the
  folded page file from `pages.py from-schema`. Disabled rules become `# skipped` lines; filter
  rules, `sys:` conditions and columns missing from the page become `# stop:` lines.

Replacing add-on layers across packages collapse into one layer through `describe.py merge` and `merge-package` (`creatio_schemas/rules/merge.py`; see [Merge of a rules add-on](../describe/README.md#merge-of-a-rules-add-on)).

```bash
python rules.py to-case UsrPkg UsrOrder_FormPage --env dev --out tests/UsrPkg/e2e
```

The designer's view of the same rules: `AddonSchemaDesignerService.svc/GetSchema` with
`{"addonName":"BusinessRule","targetSchemaUId":"<uid>","targetSchemaManagerName":"EntitySchemaManager","useFullHierarchy":true}`
(the hierarchy flag merges base rules with your overrides - that is where base rule UIds come
from).

## Traps (verified on 8.2.3)

- **A designer- or clio-saved addon is "modified locally"** (`SysSchema.IsChanged` and
  `IsLocked` true) and `push-pkg` skips it. Either keep editing it through the designer/clio,
  or pull it first, then clear the two flags for that schema and push the files. Never push
  an addon you did not pull after the last designer save: the push replaces it whole.
- **Base targets.** When a base package has `<Target>BusinessRule`, create a replacing addon:
  `rules.py new <pkg> Contact --parent-uid <base addon UId> --target-uid <Contact UId> --kind entity`
  (`select "UId", "Name", "ExtendParent" from "SysSchema" where "Name" in ('ContactBusinessRule', 'Contact')`).
  Without a base addon create an own one with `--target-uid` only. The package must depend on
  the base addon's package.
- **Comparisons 5-8 (greater, less ...) do not exist on 8.2** (`BusinessRuleExpressionComparisonType`
  of 8.2.3 stops at 0-3, 11, 12). The 8.2 designer shows such a rule with an empty condition.
- **Show/hide and set-values are split by kind**: show/hide only in page rules, set-values and
  filters only in object rules (the 8.x designers offer them that way).
- **Filter lookup brings two generated rules** (`Autogenerated_<parent>_ClearValue` /
  `_PopulateValue`, `BR5` parent rule, `BR6` the filter action). Disabling "populate" is
  `BR4 false` on the generated rule; removing the parent removes them.
- **Page rules point at elements and attributes by name.** Renaming a field on the page breaks
  them silently; `validate` warns about names it cannot find (also for names that come from a
  parent template - those are fine).
- Rule captions in other cultures are optional; the designer itself writes en-US only.

## Not covered

Formula expressions (`BusinessRuleFormulaExpression`, 8.3 designer) and system-setting
operands are passed through when present but not built from the spec beyond `setting`;
Classic UI (7.x) `businessRules` in page JS are a different mechanism (none in the corpus).
