# UsrFilterProbe - the designer's record filters, as exported

A package folder (`descriptor.json`, `Schemas/`, `Resources/`) of five designer-made processes whose Read data and
signal elements carry every filter shape. The processes are the 8.3.2 platform's own, exported with `clio pull-pkg`
(`--unzip true`) from the test site, renamed to `Usr` names (schema name, schema UId, package UId); the bytes are
otherwise untouched, only the `en-US` resource is kept. The stock objects in them (`Activity`, `Account`, `Opportunity`,
`Lead`, `Case` ...) are platform objects.

How the designer spells a filter (one outer parameter `DataSourceFilters` of a Read data element, string in a string):

- the outer object `{"className":"Terrasoft.FilterGroup","serializedFilterEditData":"<the designer tree as a string>", ...}`
  with the runtime copy beside it (`dataSourceFilters`); a signal's filter is the same pair inside the signal's parameter.
- a group: `Terrasoft.FilterGroup`, `logicalOperation` 0 = AND, 1 = OR, `items` keyed by GUID, `rootSchemaName`, `filterType` 6;
  a nested group is an item with `filterType` 6.
- a condition: `Terrasoft.CompareFilter` (`filterType` 1, `comparisonType` 3 `=`, 4 `!=`, 5 `<`, 6 `<=`, 8 `>=`),
  `Terrasoft.IsNullFilter` (`filterType` 2, `comparisonType` 1 is null / 2 is not null), `Terrasoft.InFilter`
  (`filterType` 4, `comparisonType` 3, `rightExpressions` = a list, one `ParameterExpression` per value),
  `Terrasoft.ExistsFilter` (`filterType` 5, `comparisonType` 15 exists / 16 not exists, `columnPath`
  `[<Object>:<Column>].Id`, the sub-filter is a nested `FilterGroup` with its own `rootSchemaName`).
- `dataValueType` of the outer item: 7 for a DateTime, 10 lookup, 12 boolean, 0 Guid, 26 a parameter/element reference.

| Process | Element | Shapes |
|---|---|---|
| `UsrFilterProbeGroups_Process` | `ReadDataUserTask1` | AND group holding a nested OR group (parentheses); `exists` on a back reference (`[ActivityParticipant:Activity].Id`) with an `in` sub-filter; an `in` with one value (`Owner`); DateTime compares `>=` and `<=` against process parameters (`dataValueType` 7) |
| `UsrFilterProbeGroups_Process` | `ReadDataUserTask2` | `exists` through a two-hop back reference (`[City:TimeZone].[Contact:City].Id`) with a sub-filter on `Id` |
| `UsrFilterProbeIn_Process` | `ReadDataUserTask1` | `in (A, B, C)` on a lookup: three `rightExpressions` (`ActivityCategory`), plus an `in` on the reference to a parameter |
| `UsrFilterProbeExists_Process` | `ReadDataUserTask3` | `!=` on `Id`, an `in` on a lookup, `exists` whose sub-filter holds the column paths `Stage.Successful` and `Stage.End` (forward paths, two hops) |
| `UsrFilterProbeNotExists_Process` | `ReadDataUserTask3` | `not exists` (`comparisonType` 16) beside `exists`, DateTime `<` compare |
| `UsrFilterProbeNotExists_Process` | `ReadDataUserTask2` | a DateTime filter alone |
| `UsrFilterProbePath_Process` | `StartLeadStateUpdatedSignal` | the signal form: forward column path `QualifyStatus.IsFinal = true` and `is null` on a DateTime (`dataValueType` 7) |

Not in the export (the platform's processes do not use them; the designer offers them): `>` (7), `contains` /
`starts with` / `ends with` (11 / 9 / 13), `between`. The grammar card writes those from the `COMPARISON` table of
`creatio_schemas/filters.py`; a live export of them needs the designer's UI on the test site.
