---
description: Creatio business processes of 8.x as package files - create a process, add parameters, elements (read/add/modify/delete data, formula, script, gateways, sub-process, timers, signals, user tasks), flows and conditions, captions per culture; rename a schema across a workspace (refactor.py rename-schema); test a process - start it with parameters, assert its result parameters and the records it left (process cases of the UI test utility, proc.py test-config).
---

# Business-process tools and schema rename

Scripts that change Creatio business processes as **package files**, so an agent can build
and refactor processes without the designer and without clio's process tools (which need
CrtProcessBuilder and do not work on Creatio 8.x). Pure Python standard library.

| File | What it does |
| --- | --- |
| `proc.py` | CLI (the commands are listed under Commands) |
| `refactor.py` | `rename-schema`: rename any schema across a workspace and fix every reference |
| [`../creatio_schemas/process/`](../creatio_schemas/README.md) | the library behind both (`ProcessSchema`, element kinds, expression codec); import it for anything the CLI does not cover |
| `../creatio_schemas/process/assets/keymap.json` | the 569 obfuscated metadata keys (`BK4` = FlowElements, `CI2` = TargetRefUId ...) |
| `../creatio_schemas/process/assets/user_tasks.json` | 18 designer user tasks of 8.2.3: parameters, types, defaults, captions in 28 cultures |
| `tests/` | `python tests/test_process_tools.py` - round-trip and build checks on two real processes |

Verified on Creatio 8.2.3 (the test environment): processes built only with these scripts were pushed with
`clio push-pkg` and executed by the platform - a formula (`Counter + 41` → 42), a gateway
branching on an input (`Counter=-100` → "small"), a Read data task counting a table (→ 1),
and a schema rename that kept its UId. 235 designer-made processes (8.2.3 and 8.3.x)
round-trip through the library byte-for-byte.

## Reading a process

`describe_item <package> <Process> "script <Element>"` prints the decoded C# body of a script task (read it there, not as the escaped string
in `metadata.json`); `"elements"`, `"element <Name>"`, `"params"`, `"flows"` are the other process topics. A lookup row in a filter or in an
Add / Modify data value prints with its name (`UsrStatus = Done`) when the workspace's data bindings hold the row.
`proc.py filter` given a caption (`UsrStatus = Done`) writes the row Id as the value and the caption as `displayValue`, so the designer
shows the name; a caption no binding of the workspace holds is an error (give the Id). `find` searches the decoded text of every process.
It prints each hit as it is found and stops after `--offset` + `--limit` (a tail line names the next offset). A lookup Id
is matched as written; the workspace's data bindings are read only to caption a printed hit that holds one, and
`--captions` matches the captions too (it reads every binding first). On a cold disk the bindings were most of the
time: the 61 processes of the stock CrtBase package took 273 s before (230 s of them the bindings), 47 s after (S48-T13).

On the local six-process fixture, a default no-match search took about 0.3 seconds per 100 processes
when extrapolated from repeated scans with a warm disk cache. The search reuses one workspace index
per packages folder. Cold storage, larger process bodies, and loading bindings for captions can
increase that time.

A lookup row the workspace holds no binding for (a base package's status or stage, a row filled by hand on the site) is named from the site with `env=` (S33-T10):
`describe.py schema <package> <Process> --env dev` (MCP `describe_schema(..., env="dev")`) and `describe.py item <package> <Process> "element ReadOrders env=dev"`
(MCP `describe_item` with `env=dev` inside the query; `element` then also prints the decoded `filter:` / `values:` line) print `UsrStatus = Cancelled (0042909f-...)`
where the bindings alone leave `UsrStatus = 0042909f-...`. The lookup table of a GUID is the reference of the column the filter or the Modify / Add data element
writes; every table is read once per call (`select "Id", "Name" from "<Table>" where "Id" in (...)`, read-only, through `Environment.sql`). A row the site
does not know, or a table without a `Name`, stays bare; when the site cannot answer at all, one line `(site names not read: ...)` says why. Without `env=` the output
is the one above, unchanged.

## Commands

<!-- commands:start -->
```
python proc.py inspect   <package> <Process>
python proc.py find      <workspace|package> "<text|regex>" [--limit N] [--offset N] [--captions]   the decoded text of every process: scripts, conditions, filters, values
python proc.py new       <package> <Process> --caption "..." [--cultures en-US ru-RU]
python proc.py new-version <package> <Process> [--activate]   the next version of the family, copied from its latest, into <package>
python proc.py apply     <package> <file> [--dry-run] [--no-resolve] [-e <env>] [--project <project.json>]
python proc.py caption   <package> <Process> <target> en-US="..." [ru-RU="..."]   target: Process | Element | Element.Param | Parameter:Name
python proc.py captions  <package> <Process> [--missing] [--from en-US]
python proc.py fill-captions <package> <Process> [--from en-US]
python proc.py param     <package> <Process> add <Name> --type Text [--direction In|Out|Variable] [--caption ..] [--default ..] [--ref-schema Contact]
python proc.py param     <package> <Process> rename <Old> <New> | remove <Name>
python proc.py element   <package> <Process> add <Name> --kind readData --after X [--before Y] [--caption ..] [--entity UsrOrder [--env dev]] [--set Param=value ..]
python proc.py element   <package> <Process> add <Name> --kind startTimer --cron "0 0 0 * * ? *"   a timer start; the CRON expression
python proc.py element   <package> <Process> add <Name> --kind readData --entity UsrOrder --collection [N]   read a collection (the first N records)
python proc.py element   <package> <Process> add <Name> --kind foreach --collection "{Element:Read.Parameter:ResultCompositeObjectList}" --calls <Process>
python proc.py element   <package> <Process> retarget <Name> --calls <Process>   a sub-process or for-each calls another process
python proc.py element   <package> <Process> background <Name> on|off   run in background (IL3)
python proc.py element   <package> <Process> rename <Old> <New> | remove <Name> | set <Name> Param=value .. [--expr] [--env dev]
python proc.py element   <package> <Process> formula <Name> "<expression>" --result <ProcessParam>
python proc.py element   <package> <Process> values <Name> Column=value .. [--expr]     Add / Modify data: the columns it writes
python proc.py element   <package> <Process> map <Name> Param=value .. [--expr]        sub-process: the called process's parameters
python proc.py element   <package> <Process> filter <Name> "<Column> = {Parameter:X} and (<A> in (X, Y) or <Lookup>.<Column> > 1)" [-e dev]   Read / Modify / Delete data
python proc.py element   <package> <Process> count <Name> [--into <IntegerParam>]   Read data: count the records, ResultCount into a parameter (a formula task)
python proc.py element   <package> <Process> buttons <Name> add <Code> --caption "Save" [--to <Next>] [--style ..] | remove <Code>   page tasks
python proc.py element   <package> <Process> signal <Name> [--entity ..] [--on ..] [--columns A,B] [--filter "<Column> = ..; .."] [--env dev]   start / catch signal
python proc.py element   <package> <Process> retask <Name> --task <UserTask> [--env dev]   another user task schema; parameters matched by name
python proc.py flow      <package> <Process> add <Src> <Dst> [--condition "{Parameter:X} > 0"] [--name ..] [--caption ..]
python proc.py flow      <package> <Process> remove <Name> | condition <Name> "<expr>"
python proc.py script    <package> <Process> get <Element> [--out file] | set <Element> --file body.cs
python proc.py validate  <package> <Process>
```

| command | what it does |
| --- | --- |
| `new` | create a process: one lane, start -> terminate |
| `new-version` | the next version of a process family in <package>: a copy of the latest version |
| `apply` | apply processes from a dev DSL file |
| `inspect` | elements, parameters, flows and problems, with decoded names |
| `validate` | problems only; exit code 1 when there are any |
| `test-config` | write the process's parameters as a Configuration/processes file of the UI test utility |
| `caption` | set a caption: Process | Element | Element.Param | Parameter:Name | a raw key |
| `captions` | list captions of a culture, or those missing in the others |
| `fill-captions` | copy captions missing in a culture from --from |
| `param` | process parameters |
| `element` | process elements |
| `find` | the decoded text of every process (scripts, flow conditions, filters with lookup captions, values) |
| `flow` | sequence and conditional flows |
| `script` | script task bodies |
<!-- commands:end -->

## The dev DSL file

`proc.py apply <package> <file> [--dry-run] [-e <env>] [--project <project.json>]` builds or updates a process from CSV rows (`--project` stamps the platform version of a new process, as `new` does).
Blank lines separate process blocks and lines beginning with `#` are comments. Quote a CSV cell
that contains a comma or a double quote, doubling embedded double quotes.
See [the contract approval fixture](tests/fixtures/UsrContractApproval.process.toon) for a complete example.

An element's parameters may instead be rows indented under the element row (S65-T02); the `Params` cell is then left
out, and both at once stop (`element X: parameters twice`). The flat `Params` cell stays the form for simple elements.
An indented row is `name,value`: the names and the value spellings are the `Params` keys below, a value with commas
(a signal's `columns`) takes the rest of the row, and `collection,` is the empty value (read all). Only `filter`, `map`
and `values` written with no value cell open a table, whose rows are indented one step deeper: `filter` rows are
`Column,Op,Value` joined with `and` into the record filter grammar (an `or` or a group stays a one-cell `filter,<text>`; a
lookup row given by its Name in any filter, a start signal's too, is written as its row Id, a GUID passes through, a name with no
binding row is a stop, and `--no-resolve` keeps the text and notes it);
`map` rows are `Param,Value` (a user task's, a sub-process's or a for-each's parameters); `values` rows are
`Column,Value` (the columns of `add` / `modify`). References are not quoted. The file below applies to the same
metadata as its flat twin ([the fixture](tests/fixtures/UsrDslPilot3_Process.process.toon)):

```text
ReadContract,read,Read the contract,Decide
  entity,UsrDslPilotContract
  filter
    Id,=,{Element:Start.Parameter:RecordId}
    UsrAmount,>,1000
    UsrState,=,Draft
Approve,task,Approve the contract,ReadItems
  task,performTask
  map
    OwnerId,{Element:ReadContract.Parameter:ResultEntity.EntityColumn:UsrOwner}
    Recommendation,Big contract: check the account
ReadItems,read,Read the line items,Recalc
  entity,UsrDslPilotItem
  collection,
```

- The head is `Code,Caption,Comment,Flags`. Begin the comment with a task key such as `[PROJ-1]` or `[S62-T07]`.
  Leave flags empty.
- Parameters use `param,Name,Type,Direction,Default` and the types and directions of `param add`. A default is stored as
  `param add --default` stores it (see "Parameter defaults"): a reference such as `{Element:Read.Parameter:ResultRowsCount}`
  is an expression and may name an element of a later row; a text constant goes to the resources.
- Elements use `Code,Kind,Caption,Next,Params`. Write `Next` as a target code or as
  `A?<condition> | B`, where the final branch is the default. A parallel gateway uses unconditional targets joined by
  ` | `. A join has several incoming branches and one target in its own `Next`. Leave `Next` empty on `end` and `finish` rows.
  The condition is C#. Use `==`, `!=`, `<`, `>`, `&&`, `||`, `!` and put strings in double quotes.
  For example, `Title?{Element:ReadRequest.Parameter:ResultEntity.EntityColumn:UsrUrgent} == true || {Element:ReadRequest.Parameter:ResultEntity.EntityColumn:UsrAmount} > 50000 | MarkSmall`.
  Both terminal kinds default to the caption `End`. Use `finish` for a plain end event and `end` to terminate the process.
- Separate `Params` assignments with semicolons. Quote values containing semicolons.
  Use toolkit references such as `{Element:Start.Parameter:RecordId}` and
  `{Element:ReadContract.Parameter:ResultEntity.EntityColumn:UsrAmount}`. Captions are constant text.

| Kind | Params |
| --- | --- |
| `start`, `if`, `end` | None |
| `parallel`, `inclusive`, `finish` | None |
| `wait` | `signal=<Message>`, `timer=<StartOffset>` (the value used by `element add --kind catchTimer --set StartOffset=<value>`), or `entity=<Object>` with optional `on`, `columns`, `filter`. A record-change wait stops at dry-run unless the file declares a signal start on that same object. The wait binds its `RecordId` to the signal start's `RecordId`. |
| `throw` | `signal=<Message>` emits the named signal for a `wait signal=` row. |
| `signal` | `entity`, `on`, `columns`, `filter` |
| `timer` | `cron` |
| `read`, `delete` | `entity`, `filter`; `read` also `collection=N` (read a collection, the first N records; `collection=` reads all) |
| `add`, `modify` | `entity` and column assignments. `modify` also accepts `filter`. |
| `formula` | `expr`, `result` |
| `task` | `task` and user task parameter assignments |
| `sub` | `calls` and called process parameter assignments |
| `foreach` | `collection`, `calls` and the per-item values of the called process's parameters, e.g. `Loop,foreach,For each item,Next,collection={Element:Read.Parameter:ResultCompositeObjectList};calls=UsrChild_Process;Name={Element:Read.Parameter:ResultCompositeObjectList.Parameter:UsrName}` over a `read` row with `collection=N` |
| `script` | `file`, relative to the DSL file |

```text
Split,parallel,,WaitSignal | WaitTimer
WaitSignal,wait,,Join,signal=UsrOrderReady
WaitTimer,wait,,Join,timer=5
Join,parallel,,Decide
Decide,inclusive,,WaitRecord?{Parameter:UsrNeedsReview} == true | Done
WaitRecord,wait,,Done,entity=UsrOrder;on=modified
Done,finish
```

Use the process designer for `onevent` (Event sub-process), `email` (Send email), `webservice` (Call web service),
and `lane` (lane). The file reports the corresponding designer step when it encounters these kinds.

For `add` and `modify` on a stock object outside the workspace, use the package's base cache
from `objects.py base <package> Activity --env dev` or pass `-e dev` to fetch and cache its columns.
A `task` row accepts only parameters declared by the user task. `task=` names either a custom user
task in the workspace (create a waiting one with `usertask.py new ... --interactive`, which sets
`FK4: true` and returns `false` from `InternalExecute`; complete the waiting step with
`ProcessEngineService.svc/CompleteExecuting` passing `{"processElementUId": "<element id>"}`) or a
stock user task / alias such as `task=performTask` (`ActivityUserTask`, which creates an `Activity`
and a notification-panel item for `OwnerId` and waits until that activity completes). On an
interactive task (`FK4: true` or a stock interactive task), the element clears `IL3`
(`UseBackgroundMode`) and keeps `BO2: true` (`SerializeToDB`).
To include a quoted string in a formula, double each embedded quote inside the quoted CSV cell,
as in `"expr=""Review request "" + {Element:ReadRequest.Parameter:ResultEntity.EntityColumn:UsrNumber};result=ActivityTitle"`.

The output marks additions with `+`, updates with `~`, and matching rows with `=`.
Existing elements omitted from the file are reported as notes. For each listed element, `Next`
sets its outgoing flows. Use `--dry-run` to review the
changes before writing. A stop exits with status 1 and leaves package files untouched.

Every stop of the file is printed at once (`stop:` lines, one per row), not the first. A column no object has stops with the
nearest known names (`UsrOrder has no column UsrClinet: did you mean UsrClient, UsrClientType`) in `filter`, a signal's
`columns` and `filter`, and the `values` of `add` / `modify`; the object's columns come from the workspace, then the base
cache (`-e` fetches it once). A lookup column in `values` takes the record's Name as a filter does (`UsrState=Approved`); a
name with no row in the workspace's bindings is a stop that names the lookup. A defect in another process file the file calls
(`calls=`) is reported with that file's name. `--no-resolve` turns a column stop into a `note columns not checked` line.

## The loop

```bash
clio pull-pkg UsrPkg -e dev --unzip true        # into a scratch folder, or use the workspace copy
python proc.py inspect UsrPkg UsrOrder_Process    # what is there, with decoded names
python proc.py element UsrPkg UsrOrder_Process add ... --dry-run   # see the diff
python proc.py element UsrPkg UsrOrder_Process add ...             # write
clio push-pkg UsrPkg -e dev                       # install
clio call-service -e dev --method GET --service-path "ServiceModel/ProcessEngineService.svc/UsrOrder_Process/Execute?ResultParameterName=Total"
```

`push-pkg` reports designer-edited schemas as "modified locally" and skips them; the
scripted ones install. Run the result through `ProcessEngineService.svc/<Name>/Execute`
(inputs as query parameters, one output via `ResultParameterName`): clio's `run-process` and
`get-process-signature` fail with "FromJson" on any non-trivial schema because clio's own
reader, not the platform, cannot parse it. The run log is `SysProcessLog` /
`SysProcessElementLog` (`ErrorDescription` holds the stack trace).

## Element kinds, expressions and rename

`--kind`: events `start startSignal startTimer startMessage end terminate catchTimer
catchMessage catchSignal throwMessage throwSignal`; gateways `exclusiveGateway
inclusiveGateway parallelGateway`; `formula script subProcess eventSubProcess`; the data
tasks `readData changeData addData deleteData`; `performTask sendEmail openEditPage
preconfiguredPage approval changeAccessRights callWebService userQuestion`; or
`userTask:<SchemaName>` for any of the 18 bundled task definitions. `--entity` binds a data
task or a record-signal start to an object (by name or UId; one the workspace does not hold, such as `Contact`, takes
`--env <env>`: its name and UId come from that site's `SysSchema`, one select), `--calls` names the process a sub-process
calls, `--message` names the message of a message/signal event.

Every kind was put into one process (`UsrShowcase_Process`: 38 nodes, 37 flows, 18 user
tasks, three alternative starts, a called sub-process, an event sub-process) and read back
through the designer's own `ProcessSchemaRequest` service with every type recognised.

`--after X --before Y` inserts the element between two connected ones (the X→Y flow is
re-pointed to X→new, and new→Y is added); `--after X` alone just adds X→new.

Expressions (conditions, formulas, `--set --expr`) use `{Parameter:Name}` for a process
parameter, `{Element:El.Parameter:P}` for an element output and
`{Element:El.Parameter:P.EntityColumn:<Column or uid>}` for a column of the record an element
read (the column name resolves through the parameter's entity in the workspace) and
`{SysVariable.<Name>}` for a system variable, stored as the designer's macro `[#SysVariable.<Name>#]`
(`OwnerId={SysVariable.CurrentUserContact}` on a page task; a value with one is an expression without `--expr`); the rest is
passed through. A `{...}` reference in any other form is refused, never written: the platform
reads an unencoded one as "Expression expected" at run time. `validate` checks every stored
expression the same way - flow conditions, formulas, parameter values of the expression kind -
and flags a reference left as text or a meta path to an element or parameter the process does
not have. `inspect` shows the stored meta paths in the same notation.

A page task's buttons (`preconfiguredPage`, `userTask:AutoGeneratedPageUserTask`): `element <pkg> <Process> <El>
buttons add SaveButton --caption "Save" --to AddOrder` writes the button item in the designer's form (a pre-configured
page: the `Buttons` parameter, the caption `Save | SaveButton` under `BaseElements.<El>.Parameters.Buttons.Value.<ItemUId>.Caption`
in every culture; an auto-generated page: the list in the resource `BaseElements.<El>.Parameters.Buttons.Value` of
every culture, with `--style`) and makes the flow `<El> -> AddOrder` wait for it (`GV2`; a plain flow between the two is
promoted, a second button joins the same flow). `buttons remove <Code>` takes the item, its caption and a flow that waits
for it alone. `inspect` lists the buttons with their flows. The page itself: `pages.py new <pkg> <Page> --template mini`.

Another user task for an element (S48-T13): `element <pkg> <Process> retask <El> --task <UserTask>` points the element at
the new task schema (`J6`, `BL7`), its parameters' owner (`A3`/`A4`) and every mapping row (`GT4` the task, `GT5` the
task's parameter, matched by name). Values stay; a parameter the new task lacks is removed with its mapping and captions
and named in the output line, one the element lacks is added with the task's default. The task is a catalogue name (an
alias such as `readData` too), a workspace user task, or - with `--env <env>` - one read from the site's `SysSchema.MetaData`.
`validate` runs after the save; an expression that read a removed parameter is flagged there.

`rename-schema <workspace-or-package> <Old> <New> [--apply]` moves the schema and resource
folders, rewrites the name in descriptor and metadata, and replaces whole-word occurrences
in every text file under the root (page JS, C#, data). Dry run by default.

## Conditions

A filter written as text (a signal's or a data element's, `--filter`) follows the shared grammar, and so does the
meta-path codec behind `{Parameter:X}` in a formula:
[creatio_schemas/expressions/README.md](../creatio_schemas/expressions/README.md). Every spelling of an operator works
(`=` / `==` / `equal`, `is not null` / `filled`, `not contains`); the codec is `expressions.metapath`, and
`ExpressionCodec` is its `Names` for one process.

A stored filter's `comparisonType` is the platform's `FilterComparisonType`: 1 is null, 2 is not null, 3 =, 4 !=, 5 <,
6 <=, 7 >, 8 >=, 15 exists, 16 not exists. Before S40-T07 the toolkit wrote `>` as 5 and read 5 back as `>` (and the null
pair as 15 / 16): a signal or data filter it wrote with `>` or `<` runs the other way on the site. Re-write such a filter
(`proc.py element ... filter` again) after updating; describe shows the stored operator truthfully now.

### Record filter grammar (S62-T01)

`element filter`, `--filter`, the dev DSL's `filter=` cell and `describe` speak one text (`filters.parse_filter` /
`filters.summarize`); every filter shape of the designer's export (`process/tests/fixtures/UsrFilterProbe/`, its README)
reads back to this text and builds again to the same JSON (equal but for the item keys, captions and display values each
build makes afresh). Example: `UsrState in (Open, Paid) and UsrClient.UsrRegion = {Parameter:Region} and exists
UsrOrderItem where (UsrOrderItem.UsrOrder = Id and UsrOrderItem.UsrDone = false)`.

| Text | Stored (designer form) | Source |
|---|---|---|
| `a and b`, `a; b` / `a or b` | one `Terrasoft.FilterGroup`, `logicalOperation` 0 / 1; `and` binds first: `a or b and c` is `a or (b and c)` | export |
| `( ... )` | a nested `FilterGroup` item (`filterType` 6, `key` = its item key) | export |
| `C = v`, `!=`, `<`, `<=`, `>=` | `CompareFilter`, `filterType` 1, `comparisonType` 3, 4, 5, 6, 8 | export |
| `C > v` | `CompareFilter`, `comparisonType` 7 | derived, proved by the live step |
| `C contains v`, `C starts with v`, `C ends with v` (`not contains`) | `CompareFilter`, `comparisonType` 11, 9, 13 (12) | derived, proved by the live step |
| `C between a and b` | `Terrasoft.BetweenFilter`, `filterType` 3, `comparisonType` 0, `rightLessExpression` / `rightGreaterExpression` | derived, proved by the live step |
| `C is null`, `C is not null` | `IsNullFilter`, `filterType` 2, `comparisonType` 1 / 2, `isNull` | export |
| `C in (A, B, C)`, `C not in (A)` | `InFilter`, `filterType` 4, `comparisonType` 3 / 4, `rightExpressions` a list; a lookup row by name (the bindings, `workspace.lookup_value`) or Id is `{"Name","Id","value","displayValue"}` (runtime: the bare Id); a parameter item carries its own `Id` | export |
| `A.B.C = v` | a forward path: `columnPath` `A.B.C`, the type and `referenceSchemaName` of the last column; each hop's object from the workspace, the base cache (`objects.py base`) or `-e`; a hop none knows stops, naming it (`UsrClient (hop 2) has no column UsrNope`) | export |
| `exists O where (O.L = Id and <conditions>)`, `not exists ...` | `ExistsFilter`, `filterType` 5, `comparisonType` 15 / 16, `columnPath` `[O:L].Id`, `isAggregative` true, `dataValueType` 0, `subFilters` a `FilterGroup` on `O`; `O.L1.L2 = Id` is the two-hop back reference `[X:L2].[O:L1].Id`; the conditions name `O.<Column>` (stored bare); the link is required. Without parentheses the sub-filter runs to the end of the enclosing group | export |
| `{Parameter:X}`, `{Element:E.Parameter:P[.EntityColumn:C]}` on the right | `dataValueType` 26, `{"value": <meta path>, "displayValue": X}` (runtime: `{"value": ...}`) | export |
| a DateTime / Date column | the outer `dataValueType` 7 / 8 (the column's); an ISO constant `2026-01-31[T10:00]` is stored `"\"2026-01-31T10:00:00.000\""` (Terrasoft.encodeDate) | parameter: export; constant: derived, proved by the live step |
| `... (date only)` / `... (disabled)` after a condition | `trimDateTimeParameterToDate` true / `isEnabled` false | export |

A value holding `,` `;` ` and ` ` or ` or a leading quote is quoted (`"a, b"`); a value with the words `and` / `or`
must be quoted now (before S62-T01 only `;` separated). The derived codes are the client's `Terrasoft.ComparisonType` /
`Terrasoft.FilterType` and `Terrasoft.BetweenFilter` (`Resources/ui/Terrasoft/core/enums/sysenums.js`,
`data/filters/betweenfilter.js` of the 8.3.2 install), no stock process holds them. `describe item <pkg> <Process>
"element <Name>"` prints `DataSourceFilters = <the text>` whole; `detail=true` prints the stored JSON uncut.

## Formula functions

What a formula element (and a `--expr` value) may call besides arithmetic: the static members of
`Terrasoft.Common.DateTimeUtilities` and `Terrasoft.Common.FormulaUtilities`, read by reflection from the local 8.3.2
`Terrasoft.Common.dll` (S42-T01); the names are the formula's, e.g. `DateTimeUtilities.DayOfWeek({Parameter:UsrDate})`.

| class | member | answers |
|---|---|---|
| `DateTimeUtilities` | `Day(DateTime)`, `Month(DateTime)`, `DayOfWeek(DateTime)`, `GetQuarter(DateTime)` | int |
| | `Time(DateTime)`, `Time(string)`, `DateTimeToShortTime(DateTime, int)` | TimeSpan |
| | `StartOfWeek / StartOfMonth / StartOfQuarter / StartOfHalfYear / StartOfYear / StartOfHour(DateTime, int)` | DateTime |
| | `DateTimeToDate(DateTime, int, bool)`, `GetDateTimeTillMinutes / TillSeconds / TillMillisecond(DateTime)` | DateTime |
| | `IsDate(DateTime)`, `DayInRange(DateTime, DateTime, int, int)` | bool |
| | `ToUnixTimeSeconds(DateTime)` | long |
| `FormulaUtilities` | `Min(...)`, `Max(...)` over int, long, float, double, decimal or DateTime arguments | the argument type |
| | `Avg(...)` over int, long, double or decimal | double / decimal |
| | `Mod(a, b)` for int, long, float, double, decimal | the argument type |

The meaning of the `int` argument of `StartOf...` and `DateTimeToShortTime` is not read here (a name, not its
documentation); check it once on a site before a case depends on it.

## Signals

Two kinds of signal share the start and catch elements; the keys below are what `metadata.json`
stores (`assets/keymap.json` names them).

- **Record signal** - the process starts (or a catch element resumes) when a record of an
  object is added, modified or deleted. `FC2` (`CA6` on a catch) the entity UId; `DZ5` (`CA5`)
  `EntitySignal`, a bit mask: added 1, modified 2, deleted 4; `DZ12` (`CA11`)
  `EntityChangedColumns`, a JSON list of column UIds that must change for `modified`, with
  `DZ11` (`CA7`) `HasEntityColumnChange`; `DZ13` (`CA13`) `EntityFilters`, the conditions the
  record must meet, with `DZ8` (`CA8`) `HasEntityFilters`; `DZ3` (`CA3`) `WaitingEntitySignal`
  true. The event carries one parameter, `RecordId`, read in a script as
  `Get<Guid>("<Element>.RecordId")`.
- **Named signal** - `DZ1` (`CA1`) the name, `DZ2` (`CA2`) `WaitingRandomSignal` true, `DZ3`
  (`CA3`) false. Thrown by a `throwSignal` element (`CC1` the name) or by C#
  (`ProcessEngine.ThrowSignal`), so one process can wake another.

The filter is one object holding two serialisations of the same `Terrasoft.FilterGroup`: the
designer's (`serializedFilterEditData`, class names and captions on every node) and the
runtime's (`dataSourceFilters`, the bare tree). `creatio_schemas/filters.py` builds both from
`Column op value` conditions (`=`, `!=`, `>`, `>=`, `<`, `<=`, `starts with`, `contains`,
`ends with`, `is null`, `is not null`; `;` between conditions means AND; values are typed by
the column: Boolean, Integer, Money/Float, a lookup takes the record id) and summarises either
back into one line (`UsrOrder where UsrAmount > 100`), the same line DCM cases use.

```bash
python proc.py element UsrPkg UsrOrder_Process add OnBigAmount --kind startSignal --entity UsrOrder \
    --on modified --columns UsrAmount --filter "UsrAmount > 100; UsrStatus is not null"
python proc.py element UsrPkg UsrOrder_Process signal OnBigAmount --on added,modified     # change later
python proc.py element UsrPkg UsrOrder_Process signal OnBigAmount --filter "UsrAmountNet > 100"   # a new filter, the rest kept
python proc.py element UsrPkg UsrOrder_Process add WaitClosed --kind catchSignal --message OrderClosed --after X
```

`signal` on an existing element changes only what it is given and prints the signal as `inspect` shows it
(`OnBigAmount: record signal: UsrOrder modified (columns: UsrAmount); when UsrOrder where UsrAmountNet > 100`). On 8.3.2
the pushed filter is the `ConditionData` of the process's `SysEntityPrcStartEvent` row (S48-T13).

Verified on 8.2.3: a process with a `modified` signal on an order object (one column, one
condition) and a script that writes a mark into the record was pushed, published with
`clio compile-configuration` (see the trap below) and fired by an OData update above the
threshold: one run in `SysProcessLog`, no error, the mark written. An update below the
threshold started nothing, and the script's own save did not re-fire the signal because the
watched column did not change.
The rule, settled by twelve timed updates (S40-T07, P-1.13): a "modified" signal with a filter starts on every update
after which the record meets the filter - the new values, whatever the old ones were - and an insert does not start it.
The "opposite side" seen on 2026-11-23 was the toolkit writing `>` as the platform's Less (fixed in `filters.py`, see
Conditions); the run above was read with the same inverted describe, so its direction is not evidence either way.

## Values and mappings

**Add data / Modify data** write the columns of one record. The list is one parameter,
`RecordDefValues` (Add) or `RecordColumnValues` (Modify), of type `EntityColumnMappingCollection`;
its `GS2` is a compact JSON `LocalizableParameterValuesList`:
`{"$type": ..., "$values": [{ItemUId, columnMetaPath {value: column UId}, schemaUId {value: object UId},
value {value}, displayValue {value}, parameterValue {value: a JSON ProcessSchemaParameterValue}}]}`.
The designer writes almost every value as a formula (`parameterValue.Source` 3): a number as is,
a string as a quoted literal, `[#BooleanValue.True#]`, a lookup constant as
`[#Lookup.<lookup object UId>.<record id>#]`, `[#SysVariable.CurrentUserContact#]`, or meta paths.
`element values` writes the same; the object must be set first (`--entity`), its columns come from
the workspace (inherited BaseEntity / BaseLookup columns included). A date constant and a
localizable text constant (the designer keeps those in the resources) are not written - pass an
expression.

**Sub-process** (`CK4` the called process): the element carries a copy of each parameter of the
called process (`A3` = the called UId) and one mapping per copy (`GT5` the called parameter,
`GT4` the called process); the value sits in the copy's `L8`. `element map` adds the copies the
element lacks, as the designer does on choosing the process, and sets the values. `element retarget <Name> --calls
<Other>` re-points it: the copies of the old callee's parameters and their mappings go (the next `map` copies the new
ones); whatever referred to the old outputs is then reported by `validate`.

**For-each sub-process** (S62-T07; `UsrSurgeryForEach_Process.SubProcess1` of `tests/fixtures/UsrSurgeryProbe`): a
sub-process whose `BP6` (MultiInstanceOptions) names five parameters of its `BP2` - `JE2` `InputRecordCollection`
(`L12` 0, `L1` the collection type, `L8` an expression naming the collection), `JE3` `OutputRecordCollection` and the
counters `JE5` `CompletedIterationsCount`, `JE6` `TerminatedIterationsCount`, `JE7` `TotalIterationsCount` (`L12` 1, `L8`
empty). The called process's parameters are the items: nested in `InputRecordCollection.L18` (`A3` = the callee), each with
a mapping row; the per-item value sits in the item's `L8` and the mapping row keeps the designer's empty `GT1`.
`element add <Name> --kind foreach --collection <reference> --calls <Process>` builds it; `map` sets item values as on a
plain call; `retarget` replaces the items with the new callee's (unmapped). A field of a collection *parameter* is
`{Parameter:<Collection>.Parameter:<Field>}` (the designer's `[Parameter:{field}]`), as `inspect` prints it:
`for each of {Parameter:Contacts}: calls UsrChild_Process with Name = {Parameter:Contacts.Parameter:Name}`.

**Read data in collection mode** (S62-T13; `UsrSurgeryReadEach_Process` of the fixture, designer-made): a for-each over a
Read data needs the Read to read a collection, or the platform cannot generate the process (`Value for argument "name" must
be specified`, the install fails). `element add <Read> --kind readData --entity X --collection [N]` (DSL `collection=N`)
writes `ResultType` 2 and, with N, `ReadSomeTopRecords` true and `NumberOfRecords` N. Each column read is a nested parameter
in `ResultCompositeObjectList.L18` (`UId` and `L17` = the column's UId, `A2` its name, `A3`/`A4` the process, `IL2` the Read,
`L1` its type, `L9` the referenced object of a lookup, `L12` 1) listed in `EntityColumnMetaPathes` (the column UIds joined
by `;`) and captioned `BaseElements.<Read>.Parameters.ResultCompositeObjectList.<Column>.Caption`. The per-item value of a
column is `{Element:Read.Parameter:ResultCompositeObjectList.Parameter:<Column>}`, stored as the designer stores it,
`[Element:{read}].[Parameter:{column}]` (`GS1` 3); naming a column the Read does not list yet adds its nested parameter. The
`.EntityColumn:` form on `ResultCompositeObjectList` is refused (the platform does not read it), and any `{Element:..}` /
`{Parameter:..}` text `map` cannot encode stops instead of being stored as a constant.

```bash
python proc.py element UsrPkg UsrOrder_Process add ReadItems --kind readData --after Start --entity UsrItem --collection 50
python proc.py element UsrPkg UsrOrder_Process add Loop --kind foreach --after ReadItems --calls UsrChild_Process     --collection "{Element:ReadItems.Parameter:ResultCompositeObjectList}"
python proc.py element UsrPkg UsrOrder_Process map Loop "Name={Element:ReadItems.Parameter:ResultCompositeObjectList.Parameter:UsrName}"
python proc.py element UsrPkg UsrOrder_Process retarget Loop --calls UsrOtherChild_Process
```

```bash
python proc.py element UsrPkg UsrOrder_Process add AddTask --kind addData --entity UsrTask --after StartEvent1
python proc.py element UsrPkg UsrOrder_Process values AddTask UsrTitle="Call back" UsrPriority=3 UsrOrder={Parameter:OrderId}
python proc.py element UsrPkg UsrOrder_Process add CallChild --kind subProcess --calls UsrChild_Process --after AddTask
python proc.py element UsrPkg UsrOrder_Process map CallChild RecordId={Parameter:OrderId}
```

`inspect` prints them as `values: UsrTitle = "Call back", UsrPriority = 3, UsrOrder = {Parameter:OrderId}`
and `calls UsrChild_Process with RecordId = {Parameter:OrderId}`; `validate` flags a value for a
column the object no longer has (when the workspace holds the whole object). Read from 259 real
processes: 434 Add / Modify elements with 1065 values, 87 sub-process calls; every value list
re-serialises byte for byte. Not yet run on an environment.

**Record filters** of Read data, Modify data and Delete data are the `DataSourceFilters` parameter: the same outer
filter object a signal stores (designer form + runtime form, compact JSON). `element filter` writes it from the record filter grammar
(see "Record filter grammar" above) over the element's object (`--entity` first); a right side that is one `{Parameter:X}` or
`{Element:E.Parameter:P[.EntityColumn:C]}` reference becomes the designer's parameter form - `dataValueType` 26, the
value `{"value": "<meta path without [# #]>", "displayValue": "X"}` (runtime form: `{"value": ...}` only), as 1200 of
1200 designer-written filters of the local workspaces hold it. Modify data also gets `IsMatchConditions` true (318 of
318 designer ones have it). `inspect` prints `filter: UsrOrder where Id = {Parameter:OrderId} and UsrAmount > 100`.

**Read data counts rows** with `ResultType` 1 (Function) and `FunctionType` 0 (Count); the count lands in `ResultCount` (platform fact P-1.16).

`element count <Name> [--into <Param>]` sets the two values on a Read data element; with `--into` it adds a formula task `<Name>Into` after it that copies `ResultCount` into that process parameter
(created as Integer when missing; the element's own `ResultCount` mapping is not an output mapping - a run left the parameter 0); a gateway reads the count as `{Parameter:<Param>}` or `{Element:<Name>.Parameter:ResultCount}`.

```bash
python proc.py element UsrPkg UsrOrder_Process filter ReadOrder "Id = {Parameter:OrderId}; UsrStatus is not null"
```

**Value and mapping agree.** An element parameter's value (`L8`) and its mapping row (`BK15`, matched by `GT3` = the
parameter UId) hold the same source; the runtime reads the mapping. Every command here writes both. `validate` reports
`element <El> parameter <P>: value and mapping differ (the platform reads the mapping)` when both carry a value and the
values differ - a filter or a value edited by hand in `L8` only. One side empty is the designer's own form and is not
reported (a localizable text lives in the mapping only; a mapping row without a value; the text of a localizable item in
a value list is in the mapping only, and is ignored in the comparison). Over the 244 processes of the local workspaces
the rule finds 9 parameters, in 2 processes, whose value is `false` and mapping `true`.

## Testing a process

A process is tested by the **process cases** of the UI test utility
(`automatic-creatio-tests`, `ProcessCases/*.act`): the backend tier, kept apart from the page
cases, with the same DSL, validation and report, and no browser. Three commands:

```
use Supervisor
start UsrOrder_Process with Amount=500;Contact=0c48c818-08f0-4f70-9b58-be512227f3bf
check-result Verdict eq "big"                      # an output or variable parameter
check-result Total ge "5"                          # numbers compare as numbers
check-record UsrOrder UsrName=Order 1 exists       # a side effect, read over OData
check-record UsrOrderLog UsrOrder=<guid> not exists
```

`start` and `check-result` are validated against a description of the process - its
parameters, their types and directions - which this toolkit writes from the package:

```bash
python proc.py test-config packages/UsrPkg UsrOrder_Process --out <tests>/Configuration/processes/UsrOrder_Process.json
```

So a process built as files describes itself for its tests, and a wrong parameter, an output
passed in or a value of the wrong type fails before anything is started.

**Process as a test**: when a backend rule is easiest to prove from inside the platform, build a
process whose input parameters are the case and whose result parameters are the verdict (a
formula or a script task sets them), and assert them with `check-result`. The engine runs the
process synchronously and returns the result parameters in the same call
(`ProcessEngineService.svc/RunProcess`, verified on 8.2.3: a formula, a gateway and a Read data
task; a variable parameter can be passed in and read back).

Trap: a process with a script task pushed as files answers "Publish the process before starting
it" (`SysProcessLog.ErrorDescription`) although the push compiled with 0 errors: such a process
has a compiled model, and the push's build does not publish it. `clio compile-configuration -e
<env>` (3-4 minutes on 8.2.3) does - the next start ran clean. Formula, gateway, read-data and
add-data processes run straight after `push-pkg`: a new process whose only task is Add data, pushed
with a bare `clio push-pkg` and no compile, completed and wrote its row on 8.2.3 (S40-T05, P-1.12).
An earlier note here counted add / modify data among the processes that need the publish; for
add data that does not hold on 8.2.3. Modify data alone was not re-checked. On 8.3.2 an assembly
package needs no `compile-configuration` at all: `push.py` (push-pkg, then `compile-package`) left a
script-task process that ran clean at once (P-2.28); the trap stands for 8.2.3 and non-assembly packages.

## Parameter defaults

`param add --default <value>` (and the `Default` cell of a `param` row) stores what the designer stores (S62-T07,
`tests/fixtures/UsrSurgeryProbe`):

- a text with a `{Parameter:X}` / `{Element:E.Parameter:P[.EntityColumn:C]}` reference: an expression, `L8 {"GS1": 3, "GS2":
  <meta paths>, "GS5": <process UId>}` (the designer also writes a readable `Parameters.<Name>.DisplayValue`; the toolkit does not);
- a constant of a text type (`Text`, `ShortText`, `MediumText`, `LongText`, `MaxSizeText`): `L8 {"GS1": 1, "GS5": <process UId>}`
  with no value, the text in the resources `Parameters.<Name>.Value` and `.DisplayValue` of every culture of the process
  (the runtime ignores a value in the metadata copy); `inspect` prints it as `default=Const: <text>`;
- any other constant: `L8 {"GS1": 1, "GS2": <value>, "GS5": <process UId>}`.

## Run in background

`element background <Name> on|off`: `IL3` (UseBackgroundMode) `true` written right after `IL2`, as the designer places it
(`UsrSurgeryBackground_Process.SubProcess1`), or removed - the designer leaves the key out when the flag is off.

## Versions of a process

`new-version <package> <Process> [--activate]` (S62-T07) copies the latest version of the family of `<Process>` (the root
or any version, found in the workspace) into `<package>` with the designer's spelling of a version
(`UsrSurgeryFamily_Process` and `UsrSurgeryFamilyV2_Process` of `tests/fixtures/UsrSurgeryProbe`): a new UId and the name
`<Root>V<n+1>_Process`; `descriptor.json` `"Parent": {"UId": <root>, "Name": <root>}`; `properties.json` `Version` n (the
root is 0) and `IsActiveVersion`; `metadata.json` `BK8` (ParentSchemaUId) = the root, `IJ9` (Version) = n, `B6` = the
package, `IJ7` / `IJ8` left out; the old UId replaced wherever the copy repeats it (`A3` / `A4` / `GS5` ...); element UIds
and the resources kept. `--activate` sets `IsActiveVersion` `True` on the copy and `False` on every other version of the
family; without it the copy is `False`. The package depends on the root's (in the export `UsrSurgeryNext` on `UsrSurgeryBase`). `push.py` does nothing of its own with
the active version: it pushes the files as they are, so which version the site runs after the push is the install's answer
to `properties.json` (the T07 live proof checks it).

## Keep the schema UId

Never delete and re-create a process to change it: `new` mints a fresh UId, and pushing a
schema whose UId changed makes the platform replace its `SysSchema` row - the localizable
values imported by that same push are deleted with the old row, so every element shows an
empty caption until the next push (verified: 0 rows after the rebuild, 1136 after a
re-push of identical files). Edit the existing files; the UId then stays and captions
survive every push.

## Traps the scripts already handle (do not undo them)

- **Every node must precede every flow in `BK4`.** The platform resolves a flow's
  `TargetRefUId` while reading the array; a node that comes later raises
  `ItemNotFoundException` in `GetBaseElementByUId`. `add_element` inserts before the
  first flow.
- **`descriptor.json` dates are WCF literals** `"\/Date(1762330000000)\/"`; a plain string
  fails the push with "Invalid descriptor: Specified cast is not valid".
- **Filter JSON must be compact.** `ProcessUserTaskUtilities` recognises the data-contract
  filter by its text; the same JSON with spaces after `:` and `,` falls into the legacy
  converter and dies with a NullReference inside the task.
- **Read data keeps its entity in `ResultEntity.L9`**, not in an `EntitySchemaId`
  parameter like Add/Modify/Delete data. `--entity` handles both.
- Element parameters get **new UIds** (never the task schema's), and each gets a `BK15`
  mapping that mirrors its value; `set` keeps the two in sync.
- Element captions go to **en-US only**, parameter captions to **every culture** the
  package has (from the task's own translations), exactly as the designer does. The
  descriptor caption follows en-US.
- `metadata.json` is CRLF, 2-space, no BOM, non-ASCII unescaped; resources are
  BOM + CRLF + tabs, items sorted by key.
- **A conditional flow's formula (`CI3`) must be a meta path.** `[#[IsOwnerSchema:false].[IsSchema:false].[Element:{uid}].[Parameter:{uid}]#] == 1`;
  the readable `{Element:El.Parameter:P}` or `[Element:El]` outside a `[#...#]` macro reaches the engine as text and fails on every run with
  `Expression expected (at index 0)`. `validate` says `error: flow <Name>: formula is not a meta path (...)`; the writers encode for you.
- **A script task is generated into `Terrasoft.Core.Process` with only the process's own usings** (`B3` of the schema). A configuration class written by
  its short name without `using Terrasoft.Configuration` fails to compile (`CS0103`) and every start then says the process must be published.
  `validate` warns `script <Element>: Terrasoft.Configuration is not among the usings` when the script names a class of the workspace (a source code
  schema or a `Files/cs` file of the package); write `Terrasoft.Configuration.<Class>` in full, or add the using.

## Columns of a related object (E14, S48-T13)

A formula or mapping reads one level of a Read data result: `{Element:ReadItem.Parameter:ResultEntity.EntityColumn:UsrCode}`.
Two levels (`...[EntityColumn:{UsrContact}].[EntityColumn:{Name}]#]`, written by hand) were tried on 8.3.2 and answered an
empty string, both with the default column fetch and with `EntityColumnMetaPathes` set to `<UsrContact uid>;<UsrContact uid>.<Name uid>`
(the task's ESQ does accept a dotted meta path there - `GetSchemaColumnPathByMetaPath` in the 8.3.2 binaries - but the
value does not reach the expression); the one-level column in the same run answered `stuck`. So `--columns` takes no paths.
The no-code way is a second Read data on the related object, filtered by the first one's lookup:
`element filter ReadContact "Id = {Element:ReadItem.Parameter:ResultEntity.EntityColumn:UsrContact}"`, then the one-level
column of `ReadContact` (unproved live here); the code way is a script task with an ESQ over the column path (`script set`;
the ESQ recipes: `search_recipes("EntitySchemaQuery")`).

## Not covered yet

Date and localizable-text constants in Add/Modify data values, OR groups and nested groups in signal and data element filters (only
ANDed conditions are built; any filter is read), script tasks on an environment whose
configuration does not compile, lanes beyond the first, diagram layout (positions are a
plain left-to-right row; the designer re-arranges on save). Each is a `set` with a raw
value today.

## Regenerating the assets

`creatio_schemas/process/assets/keymap.json` comes from the `DesignModeProperty` attributes and serializer code of
the platform assemblies; `user_tasks.json` next to it from `SysSchema.MetaData` and
`SysLocalizableValue` of a Creatio 8.2.3 site (package CrtProcessDesigner). Re-export them
from the target version when element parameters differ; the tests pin the 8.2.3 shapes.
