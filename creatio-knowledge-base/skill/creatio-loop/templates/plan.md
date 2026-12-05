# 012 Plan

Written by the author after the answers, then built as written. The tester tests against the
acceptance criteria below and nothing else.

## Approach

An entity event listener on `UsrShipment` builds the label on insert and on every save while the
status is not Shipped; the format lives in one static method so the process and the listener
share it. The read-only rule is a page business rule on `UsrShipment_FormPage`. The process
`UsrShipmentLabel_Process` has one input (`ShipmentId`) and one output (`Label`).

## Artifacts

| Kind | Name | Change | Package (level) | How | Rights |
|---|---|---|---|---|---|
| object | `UsrShipment` | new column `UsrLabel` (Text 250) | `UsrObjects` (1) | `objects/objects.py column add` | inherits `UsrShipment` (existing object) |
| C# | `Files/cs/ShipmentLabel.cs`, `Files/cs/UsrShipmentEventListener.cs` | new | `UsrSourceCode` (3) | `recipe("get", "HowToUseEntityEventListener")`, `push/push.py` compile |
| unit tests | `tests/UsrPkg/ShipmentLabelTests.cs` | new | - | `code_style("get", "architecture")` 3.8 |
| process | `UsrShipmentLabel_SubProcess` | new | `UsrSourceCode` (3): it has a script task | `process/proc.py` (`script set`, parameters) |
| page | `UsrShipment_FormPage` | rule: `UsrLabel` read-only when status is Shipped | `UsrNoCode` (4) | by hand: no toolkit writes Freedom UI business rules yet (`report_gap missing` when the step runs) |

`Rights` is filled for every new object: `inherits <Parent>` or `operations: <role>: read, add, edit, delete` (what the dev binds as
`SysEntitySchemaOperationRight` data or the designer's default); each new object gets a `rights` row in the AC table.

`How` is the kit tool or toolkit command that builds the artifact, or `by hand: <reason>` (no tool for X, tool Y does
not support Z). The reason is decided here; when the step runs, the author records it with `report_gap`. A tool is named
by its path from `creatio-knowledge-base/no-code/tools/` (for example `objects/objects.py new ...`, `data/data.py new ...`,
`pages/pages.py from-schema ...`, `rules/rules.py new ...`, `process/proc.py new ...`).

## Impact

From `describe.py impact <workspace> UsrShipment UsrShipment_FormPage UsrShipmentLabel_Process --tasks <paths.tasks> --current 012 --md`:

| Schema | Dependents | Other active tasks |
|---|---|---|
| `UsrShipment` | page UsrShipment_ListPage (data-source), process UsrShipmentNotify_Process (signal: UsrStatus) | - |
| `UsrShipment_FormPage` | none typed | - |
| `UsrShipmentLabel_Process` | none typed | - |

## Preconditions

| Fact | Checked by |
|---|---|
| `UsrShipment_FormPage` has no copy in the customisation layer | `describe.py layers UsrShipment_FormPage -e dev` exits 0 |
| the environment's package is unchanged since the last commit | `push.py packages/UsrPkg -e dev --dry-run` reports no drift |
| the test package is installed | `describe.py package` of the environment's test package lists `UsrTests` |

## Acceptance criteria

| AC | Action | Expected result | Tier |
|---|---|---|---|
| AC-01 | push the package | `UsrShipment.UsrLabel` exists as Text 250 | probe |
| AC-02 | `ShipmentLabel.Build("Parcel", 7)` | `PARCEL-0007` | unit |
| AC-03 | insert a shipment of type Parcel with `UsrSeq` 7 over OData | the row's `UsrLabel` is `PARCEL-0007` | backend |
| AC-04 | update that shipment's `UsrSeq` to 8 while not shipped | `UsrLabel` becomes `PARCEL-0008` | backend |
| AC-05 | run `UsrShipmentLabel_Process` with the id of AC-03's row | output `Label` equals the row's label | process |
| AC-06 | open the shipment page, set the status to Shipped, save | the label field is read-only | ui |
| AC-07 | rights: a user without the role inserts a `UsrShipment`; a user with `UsrShipmentEditor` reads and inserts one | the first insert is refused, the second works | rights |
| AC-08 | performance | `UsrShipmentLabel_Process` for one shipment within 500 ms on the test site | process case with `within` |

The Tier column follows the class of the artifact (the table under "Acceptance criteria" in the loop skill); the author may raise
a tier, never lower it. The `performance` action is its own row kind: `AC-nn | performance | <what> within <n> ms on the test site |
process case with within`. The author freezes the table with `evidence.py freeze <task folder>` when the human approves the plan.

## Out of scope

Labels for shipments created before this change; printing.
