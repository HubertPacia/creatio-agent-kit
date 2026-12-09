---
description: Creatio 8.3 platform facts verified in work (PostgreSQL): processes and their runtime, publish and compile, SysSchema and layers, push-pkg and IsChanged, roles, OData 4, services and CSRF, Classic UI DOM, Freedom UI remote modules, clio quirks, Windows tooling; each with how it was seen and which tool, test or skill carries it; a closing list of what is not verified. Search phrases - process must be published, column at path not found, Custom layer, IsChanged, ModifiedOnUtc, SysAdminUnitInRole, filter path Column/Id, BPMCSRF, DataSourceFilters, BK15, meta path, ServerChannel, MessageBox.
---
# Creatio platform facts: must be published, replacing layers and Custom, IsChanged and ModifiedOnUtc on push-pkg, SysAdminUnitInRole, BPMCSRF, SysProcessLog, clio quirks

Verified facts about Creatio 8.3 on PostgreSQL, collected in work on client sites and anonymised: every name here
is `Usr`, "the site" or "the client package". Each fact has an id, how it was seen (`source`: platform source code;
`sql`: a database query; `run`: an execution on a site; `build`: a compiler or an install) and `used by`: the tool,
test, recipe or skill that carries it (`-` when nothing does yet). Facts not verified are at the end and must not
become recipes as they stand. An 8.3.2 test site exists (S48); a fact checked there carries `8.3.2`, the older ones were
checked on 8.2.3.

Add an `attach: env_sql, push_package` line to a fact paragraph to override the tools inferred from its `used by:` list.

## Processes

**P-A1 `MsgChannelUtilities.PostMessage` reaches the process user's channel only.** It finds the channel by
`CurrentUser.Id`; an offline user gets a log line `Channel not found for user`. `PostMessageToAll` reaches
everyone. A process started from a Quartz job or `ProcessExecutor` runs as the job user (Supervisor), so a popup
posted that way goes to Supervisor. To reach one user: `SysAdminUnit` by `ContactId`, then
`MsgChannelManager.Instance.FindItemByUId(sysAdminUnitId)` and `channel.PostMessage(new SimpleMessage {...})`
with `Header.Sender`. 8.3, source + run. used by: `who_reads_message` (S33-T02), `HowToPostMessageToCurrentUser`.

**P-A2 Compiling against `MsgChannelManager` / `SimpleMessage` outside the site** needs `Terrasoft.Messaging.Common.dll`,
`Terrasoft.Messaging.Common.Standard.dll` (type forwarding) and `netstandard`; otherwise CS1069 and CS0103. 8.3,
build. used by: `push` script compile reference list (S29-T02), `HowToPostMessageToCurrentUser`.

**P-A3 A script task is generated into `namespace Terrasoft.Core.Process` with the process's own `using` list.**
`using Terrasoft.Configuration` may be absent, then a configuration class fails with CS0103. Write the full name
`Terrasoft.Configuration.<Class>`. 8.3, source + build. used by: `HowToWorkWithScriptTaskParameters`, the C# style guide, `push` compile.

**P-A4 A process whose script did not compile fails at start with "the process must be published before it is
started".** No `SysProcessLog` row, the returned id is `Guid.Empty`. `clio compile-package` prints only
`Start/End rebuild ... Done`, `compile-configuration` shows other packages' errors only; the error surfaced only in
a build run outside clio. 8.3, run. used by: `push` script compile step (S29-T02), `run_process` message.

**P-A5 A process without script tasks has no `SysSchemaSource` row;** the row appears when a script task is added and
the package installed, with `ModifiedOn` = install time. 8.3, sql. used by: `push` script compile step.

**P-A6 A raw newline inside a JSON string of process metadata installs fine; Python's `json.loads` rejects it.**
Keep `\r\n` escapes in the files; read with `strict=False`. 8.3, run. used by: `clio.py`, `Environment.sql`
(S25).

**P-A7 Who a process runs as.** Signal-started: `SysProcessLog.OwnerId` is the user who saved the record and the
records it creates have that `CreatedById`. From a Quartz job (a process started by a timer): the job user, so a timer-started process runs as the job user. Quartz tables are lower-case on
PostgreSQL (`qrtz_job_details`), `job_data` is binary with `UserName` and `IsSystemUser`. 8.3, sql. used by:
`process_timers` (S33-T06).

**P-A8 Logs of a finished process.** `SysProcessElementLog` per `SysProcessId`: `Caption`, `StartDate`,
`CompleteDate`, `ErrorDescription`. `SysProcessData.PropertiesData` is bytea, parameter values of a finished run
cannot be read by SQL. Two copies of one process with the same signal both run on each change, their element logs
interleave within milliseconds. 8.3, sql. used by: `process_runs`, `process_error`, `process_runs steps=`
(S33-T06), `check-process` (S34-T07).

**P-A9 A process is off when `SysProcessDisabled` holds its `SysSchema.Id` (or its parent's) - read once, when the
site starts.** `VwProcessLib.Enabled` = no row with `SysSchemaId` in (`Id`, `ParentId`). The library's Deactivate
(`ProcessEngineService.svc/DisableProcess?sysSchemaId=`) writes exactly that row (`Name` '', `ProcessListeners` 0),
nothing in `SysSchema`, and refreshes the engine at once: the signal no longer starts it, `Execute` is refused ("The
process is not active"). A row inserted by SQL turns `Enabled` false but both starts go on until `clio restart-web-app`; after
the restart both stop (S40-T06's "a row does not stop a process" was the unrestarted half). `EnableProcess`
deletes the row. A process with only a signal start refuses `Execute` / `RunProcess` ("only contains automatic
start events"). 8.2.3, run (S45-T04). used by: `code/Backend/SQL/HowToDisableAProcessFromAPackage_PostgreSQL.sql`. The kit: `env/site.py -e <env> process-off|process-on <Process>` (the service, read back from the table) and `restart`.

**P-1.1 The runtime reads element parameter values from the schema mappings, not from the element.** The value is
stored twice: `BK4[].BP2[].L8` in the element and `BK15[]` in the mappings (`GT2 = [Element:{uid}].[Parameter:{uid}]`,
value in `GT1.GS2`); `BK15` is what runs. A filter changed only in `L8` stays old at runtime and the platform's
validation does not complain. 8.3, run. used by: `proc.py validate` mapping agreement (S22-T03).

**P-1.2 A conditional flow formula (`CI3`) is a meta path**, not the readable form:
`[#[IsOwnerSchema:false].[IsSchema:false].[Element:{uid}].[Parameter:{uid}].[EntityColumn:{uid}]#]`. The readable
`{Element:Name.Parameter:...}` makes every run fail with `InvalidOperationException ... Expression expected (at
index 0)` from `DynamicExpresso.Parsing.Parser`: macros are substituted before DynamicExpresso parses. 8.3, run.
used by: `expressions` module, `proc.py` flow conditions.

**P-1.3 A data-step result column in formulas and filters** is `[Element:{uid}].[Parameter:{ResultEntity}].[EntityColumn:{uid}]`;
in a filter parameter `dataValueType` is 26. 8.3, run. used by: `proc.py filter`.

**P-1.4 `DataSourceFilters` is JSON inside a JSON string** (`serializedFilterEditData`, `dataSourceFilters`); the
right side that names a process parameter is a `ParameterExpression` (`expressionType` 2) with `value.value` = the
meta path. 8.3, source. used by: `proc.py filter`, `find_text(kind="process")` (S33-T02).

**P-1.5 The columns ReadData reads** are one parameter, column UIds joined by `;`, order irrelevant (the designer
re-saves them in another order). 8.3, source. used by: `proc.py` data steps.

**P-1.6 Renaming a schema keeps its UId.** One process may live under different names on different sites; a push
from git restores the old name. 8.3, run. used by: `resolve_uid`, `process_runs` by UId.

**P-1.7 The "record changed" start signal** holds the object, the trigger columns (UIds) and the record filter as
one unit edited together in the designer. 8.3, source. used by: `proc.py` signal elements.

**P-1.8 Publish.** See P-A3 and P-A4: a script compile error leaves the process unpublished, `compile-package`
does not show it. used by: `push` (S29-T02).

**P-1.9 Runs are `SysProcessLog`** (`SysSchemaId` -> `SysSchema.Id`, `StatusId` -> `SysProcessStatus`,
`ErrorDescription` with the stack); steps are `SysProcessElementLog`. Find every run of a process by
`SysSchema.UId`: names and package copies differ. 8.3, sql. used by: `process_runs`, `process_error`.

**P-1.10 A timer process with a "every minute" cron fills `SysProcessLog` with a run per minute**; filter them
out when reading. 8.3, sql. used by: `process_runs` noise filter.

**P-1.11 `SysSchema.Caption` of a process stayed old after a push** although the resource file had the new caption.
8.3, run. Not reproduced on 8.2.3 (S40-T06): a process caption changed in its resource file and pushed (descriptor
date advanced by `proc.py`) reached `SysSchema.Caption` with that push. The likely cause of the old sighting is an
unchanged descriptor date (P-2.4); not proved. N-10 deleted.

**P-1.12 A process whose only task is Add data runs straight after `push-pkg`, with no `compile-configuration`.**
A new process pushed with a bare `clio push-pkg`, started through `ProcessEngineService.svc/<Process>/Execute`:
`SysProcessLog` Completed, the row written. Only a script task needs the publish (P-A4). 8.2.3, run (S40-T05).
used by: `tools/process/README.md` (Testing a process). `push` still publishes for any user task (wider than needed). A second process with only Read data, Modify data and an exclusive gateway also ran right after the push, and that push ran its publish step too; the whole push of a package with processes took 800 s - plan a long push. 8.2.3, run (S46-T11, the pilot).

**P-1.13 A "record modified" signal with a filter starts on every modification after which the record meets the
filter - the NEW values; the old ones do not matter - and never on an insert.** The signal element of the test process
(modified, changed column the amount, filter `comparisonType` 5 = Less than 100): twelve updates, each read after two
minutes, six on one record and the same six on a fresh record each, gave the same answer per pair: 800 -> 50, 600 -> 50
and 50 -> 60 started it (within 2 s), 50 -> 800, 500 -> 600 and 150 -> 160 did not; an insert that already met the
filter started nothing (T06). So not "on entering the condition" (50 -> 60 starts), not on the old values (50 -> 800
does not), not blocked by a run of the same process for the same record (50 -> 60 right after 600 -> 50 starts). The
"wrong side" T06 saw was the kit's: `filters.py` wrote `>` as 5 (Less) - fixed, see the process README. 8.2.3, run +
sql (S40-T06, S40-T07). used by: `tools/process/README.md` (Signals), `filters.py` (`COMPARISON`, `OP_CODE`).

**P-1.14 Runs of a per-minute timer overlap:** a new run starts while the previous one is still running. The
platform's own per-minute timer process on the test site: 276 of 11467 runs started before an earlier, later
completed run had finished (runs up to 89 s). 8.2.3, sql (S40-T06; N-9 settled). used by: `process_runs` readers -
count a timer's runs by start, not as a sequence.

**P-1.15 `SysProcessLog.StartDate` / `CompleteDate` are UTC on the test site:** the newest run's `StartDate` equals
`now() at time zone 'UTC'` of the database to the second (the server clock is UTC+2), like `CreatedOn` of records
(P-3.9). clio's "can be the user's local time marked Z" was not seen. 8.2.3, sql (S40-T06; N-18 deleted). used by:
`process_runs` `time_zone`.

**P-1.16 A Read data task counts rows with `ResultType` 1 (Function) and `FunctionType` 0 (Count); the count lands in
`ResultCount`.** The enum values by reflection on the 8.3.2 binaries: `ProcessReadDataResultType` Entity=0, Function=1,
EntityCollection=2; `AggregationTypeStrict` Count=0, Sum=1, Avg=2, Min=3, Max=4, TopOne=5. A wrong `FunctionType`
silently computes a sum or a minimum. Run on 8.2.3: a gateway on `ResultCount == 0` closed the parent only after the last
child row changed. 8.2.3 run + 8.3.2 source (S46-T11, the pilot). used by: `tools/process/README.md` (Read data).

**P-1.17 Two record-signal start events in one process, each with its own changed column and filter** (`modified`, column
`UsrStatus`, filter `UsrStatus = <row Id>`), each start only their own branch: one process holds several status
transitions with no gateway after the start. 8.2.3, run (S46-T11, three process cases). used by: -.

## Schemas, packages, layers

**P-2.1 Replacing layers apply in package-dependency order, the `Custom` package last.** A copy in `Custom` (never in
git) overrides every package edit and cannot be deleted by the tools ("installed from an archive"). Look at every
copy of a schema in `SysSchema` before changing a page or an object. 8.3, run + source. used by: `schema_layers`,
`layers.py`, `merge-plan`, the author skill.

**P-2.2 `SysSchema` on PostgreSQL:** the package is `SysPackageId` (no `PackageUId`), `MetaData` is bytea
(`convert_from("MetaData", 'UTF8')`), `IsChanged` also exists on `SysPackageSchemaData` and `SysPackageSqlScript`.
8.3, sql. used by: `layers.py`, `push.py`, `integrity.py`.

**P-2.3 `IsChanged` is set by edits on the site** (designer, wizards) and a push conflicts with it; reset it in all
three tables before `push-pkg`. 8.3, run. used by: `push` step 1.

**P-2.4 A package SQL script reinstalls on `push-pkg` only when its `descriptor.json` `ModifiedOnUtc` changed;**
otherwise the old body stays and the log says installed. 8.3, build. used by: `push` `sql dates`; the same for
process metadata in S33-T01.

**P-2.5 An assembly package (Type 1):** when the configuration build fails on other packages' errors, `push-pkg` does
not rebuild the dll (new services 404, tests not found); `clio compile-package <Pkg>` fixes it; an old dll shows as
"Could not load type". 8.3, build. used by: `push` compile step.

**P-2.6 An assembly package does not see part of the configuration** (for example `Terrasoft.Mail.Sender`,
`MacrosHelperV2`); reflection or own code. 8.3, build. used by: the C# recipes (S29-T09).

**P-2.7 A data binding overwrites the site's value on install - in its force-update columns.** A `SysSettingsValue`
binding set a production setting back to its package value right after a deploy; system setting values in bindings
are dangerous. 8.3, run. The cause is `IsForceUpdate`: on 8.2.3 (S40-T05) the same `SysSettingsValue` binding pushed
over a value changed on the site kept the site's value with `IsForceUpdate` false on `TextValue` and wrote the
package value back with `true`; the designer-saved setting binding read for this marks its value columns `true`; 8.2.3, run (S40-T05). used by: `push` binding check (S33-T01 narrows it to force-update columns), `sys_setting workspace=`.

**P-2.8 A package pulled from a site differs from git** in line endings (LF for CRLF) on almost every file, in
`descriptor.json` and `.csproj` dependencies (the site's, packages missing there disappear), and keeps resource
folders without schemas. 8.3, run. used by: `review_download`, `schema_diff`.

**P-2.9 Real packages hold empty `Data/*/data.json`, `Data` folders without a descriptor, `.cs` in cp1251;**
indexers must survive them. source. used by: `index.py`, `bindings_of` (S25).

**P-2.10 Classic page metadata:** the designer-written sections are marked `/**SCHEMA_DETAILS*/`,
`/**SCHEMA_BUSINESS_RULES*/`, `/**SCHEMA_DIFF*/`; attributes, methods and messages are hand-written. source.
used by: `classicui` writers.

**P-2.11 Freedom page rules live in the addon `<Page>BusinessRule`**, metadata in the diff form (`= + - ~`).
source. used by: `rules` toolkit, `about` topic.

**P-2.12 Object metadata is the diff form** (`+ MetaData.Schema.D2 {...}`), a column's name is `A2` with its UId
beside it. source. used by: `entity/schema.py`.

**P-2.13 A data binding is installed by `push-pkg` only when its descriptor `ModifiedOnUtc` differs from the
site's `SysPackageSchemaData.ModifiedOn`** (an older date counts too); a changed `data.json` under an unchanged
date is not applied. Applied, it rewrites the force-update columns of an existing row and keeps the site's
value in the others; `SysPackageSchemaData.ModifiedOn` follows the descriptor. 8.3, run (S33-T01, five pushes
of the test package). used by: `push` bindings check and binding dates.

**P-2.14 `push-pkg` inserts a bound row the site lacks** when the binding is installed (its descriptor date
changed, P-2.13): a row of a lookup binding deleted on the site was back after the next push. 8.2.3, run
(S40-T05; N-12 and N-25 settled - the N-12 sighting is explained by an unchanged date). used by: `tools/data/README.md`.

**P-2.18 A package pushed without its `Data/` folder loses its bindings on the site; the rows they installed stay.** A probe
package with a setting binding pair: installed with `Data/` -> 2 `SysPackageSchemaData` rows of the package, the setting
and its value on the site; the value changed on the site; the same package pushed from a copy without `Data/` -> 0
`SysPackageSchemaData` rows, the setting and the site's value untouched. So skipping a binding is not "leave it as it is":
the package on the site no longer carries it (a pull loses it, the next full push installs it again as new). `push.py` has
no `--without-bindings`; its force-update stop names `push.py page` for a one-page change. 8.2.3, run + sql (S44-T03).
used by: `push` (the bindings stop), `push/README.md`.

**P-2.15 `push-pkg` sets a process's `SysSchema.ModifiedOn` to its descriptor's `ModifiedOnUtc`, and leaves an
object's and a page's `ModifiedOn` alone even when their body changed** (an object whose layer md5 changed and a page
pushed six times kept their old dates). `ModifiedOn` says nothing about a push: compare the body (`push.py verify`).
8.2.3, sql (S40-T06; N-6 settled). used by: `verify_pushed`.

**P-2.16 A new object's OData endpoint answers 404 for a few seconds after `push-pkg`:** `/0/odata/<Entity>` was 404
10 s after the push ended and 200 at 31 s - wait and retry, do not compile or restart. clio's "1-2 minutes" is the
upper bound it names; the test site took half a minute. 8.2.3, run (S40-T06; N-13 settled). used by: the backend tier
(a case right after a push that adds an object).

**P-2.17 A package push stores a non-Latin `en-US` caption:** a column caption in Cyrillic under `en-US` was installed
into `SysLocalizableValue` with no message. clio's "rejected" is its own tools' check, not the platform's; the en-US
text being English stays a convention of the kit, not something the push enforces. 8.2.3, run (S40-T06; N-17 deleted).
used by: -.

**P-2.24 A replacing process version is its own `SysSchema` row** (another Name, its own UId) whose `ParentId` is the Id of the
replaced schema; the descriptor's `Parent` makes the link and the replaced row keeps `ParentId` null. `SysProcessLog` rows
carry the replacing schema, and `start` of the base name starts the replacing version. 8.3.2, sql + run (S48-T10). used by:
the DSL `check-process`.

**P-2.25 The served body of a client schema holds the base copy first, then every replacing copy ordered by `SysPackage.HierarchyLevel` (then name), packages outside the customisation hierarchy included.** Checked on 8.3.2 against the served `CasePage` (8 copies) and `ActivityMiniPage` (8): the base copy's own lines come first, the replacing copies follow in ascending level. `tsp_GetSysSchemaParentsInPackageHierarchyByPackage` returned 1 of 8 copies for `CasePage` and levelled a base after replacing copies - `schema_layers` sorts by this rule now (S48-T08). 8.3.2, run.

**P-2.26 A new object's OData endpoint needs no `compile-configuration` on 8.3.2; it is 404 for under a minute after `push-pkg` and then 200:** two packages
pushed with a new object each (517 s and 448 s, `publish: not needed`): `GET /0/odata/<Entity>?$top=1` answered 200 at 15 s after the first push
ended, and 404 at 13-34 s and 200 at 46 s after the second. Nothing was compiled or restarted. The 13-minute 404 of S49-T03 is not reproduced
(wait up to a minute and retry before blaming the push; P-2.16 is the 8.2.3 twin). 8.3.2, run (S50-T01). used by: `push.py` (no
`compile-configuration` step at all since S52).

**P-2.27 A timer-start process (`ProcessSchemaStartTimerEvent`, CRON) is armed by `push-pkg` alone:** with no script task, no user task and no
`compile-configuration`, `qrtz_triggers` held the CRON trigger `WAITING` (`0 0 0 1 1 ? *`) right after the push; `fire_timer` (delay 20) moved
it, the run `Completed` 50 s after the due time, and the trigger went back to its yearly date. 8.3.2, run (S50-T01). used by: `push.py`
(no `compile-configuration` step at all since S52).

**P-2.28 A script-task process in an assembly package runs after `push-pkg` and `compile-package`, with no `compile-configuration`:**
a process with one script task setting an Out parameter, pushed by `push.py` (push-pkg, the compilation log, `compile-package`; 623 s, nothing
else), answered `ProcessEngineService.svc/RunProcess` with `processStatus 2` and the parameter's value, and `<Name>/Execute?ResultParameterName=`
with the same value - no "Publish the process before starting it" (the 8.2.3 trap of the process README; a non-assembly package is not
re-checked). `clio call-service` 8.1.0.158 reports both answers as failed by its own reader; a logged-in HTTP call sees 200. 8.3.2, run
(S52-T10). used by: `push.py` (the publish step removed).

**P-2.19 `push-pkg` ignores a changed `DependsOn` while the package descriptor's `ModifiedOnUtc` is unchanged** (the
`SysPackageDependency` rows stay as they were); with a new date they follow. A client schema whose descriptor date did not
move is skipped the same way (its body is not installed). 8.3.2, run (S48-T03: the dependency half live; the body half is the
field report the stamp was written for). used by: `push.py` (the process-dates step).

**P-2.20 A removed user task is still referenced by two NO ACTION keys the install itself clears:** `SysLocalizableValue.SysSchemaId`
and `SysPackageResourceChecksum.SysSchemaId` (the schema's own rows). 8.3.2, sql (S48-T03). used by: `describe merge` references,
`push.py --allow-removed`.

**P-2.21 `SysProcessDisabled` is per site, keyed by that site's `SysSchema.Id`; a disabled process does not travel in a package.**
The metadata flag `BK36` is ignored on install, and the row's key differs on every site. Disable it on the site (P-A9).
8.3.2, run (S48-T15, from the field report). used by: `env/site.py process-off`.

**P-2.22 The base Classic client schemas keep their UIds on 8.3.2:** `BaseGridDetailV2` 01eb38ee-668a-42f0-999d-c2534f979089,
`BasePageV2` d3cc497c-f286-4f13-99c1-751c468733c0, `BaseModulePageV2` d62293c0-7f14-44b1-b547-735fb40499cd (the same as the
8.2.3 fixture). 8.3.2, sql (S48-T06). used by: `classicui.py new` (`PLATFORM_PARENTS`).

**P-2.23 A grid detail's `Caption` is the string 8f7c31a4-b656-47c9-a503-a72d0b3dd077 of `BaseDetailV2`;** the designer rebinds
it with the override form `= MetaData.Schema.B2.["<uid>"].A4 / .A5`, and `add-string` writes that form for an inherited key.
8.3.2, run (S48-T06). used by: `classicui.py add-string`.

**P-2.29 A SQL script moved to another package with its UId and `ModifiedOnUtc` unchanged runs again on the next `push-pkg` of the receiving package.** The script is bookkept per package (`SysPackageSqlScript`, one row per package and UId): the receiving package got a new row, the body ran once more (counter 1 to 2), and the old package's row stayed until that package was pushed. 8.2.3, run on PostgreSQL (S59-T07: evidence/T07 after-move-a-b-pushed). used by: `describe merge-package` plan, the SQL script policy of S59-T08.

**P-2.30 Pushing the package a SQL script moved out of removes its `SysPackageSqlScript` row and runs nothing.** The counter did not move after the source package was pushed with the script gone (twice: before and after the move back), the script's object in the database stays. 8.2.3, run on PostgreSQL (S59-T07: evidence/T07 after-move-a-then-a-pushed, variant-d-source-pushed-alone). used by: the SQL script policy of S59-T08.

**P-2.31 A SQL script with a new UId runs again on `push-pkg`, even with the same body and the same `ModifiedOnUtc`;** the row of the old UId is replaced, not kept beside it. 8.2.3, run on PostgreSQL (S59-T07: evidence/T07 variant-b-new-uid; counter 2 to 3). used by: the SQL script policy of S59-T08.

**P-2.32 A SQL script moved to another package with an advanced `ModifiedOnUtc` runs again** (the same as with the date unchanged, P-2.29): a new row in the receiving package with a new `Id` and the advanced `ModifiedOn`; the date makes no difference to a move. 8.2.3, run on PostgreSQL (S59-T07: evidence/T07 variant-c-moved-date-advanced; counter 3 to 4). used by: the SQL script policy of S59-T08.

## Data, rights, settings

**P-3.1 Role membership:** `SysUserInRole` holds direct members only; the closure (nested roles, org structure) is
`SysAdminUnitInRole` (`SysAdminUnitId`, `SysAdminUnitRoleId`); users are `SysAdminUnit` with
`SysAdminUnitTypeValue = 4`. 8.3, sql + source. used by: `role_members`, `user_roles`, `role_diff`.

**P-3.2 There is no `SysFuncRoleId` column** on this version; the columns of `SysFuncRoleInOrgRole` are `FuncRoleId`
and `OrgRoleId`. 8.3, sql. used by: `access.py` (S25).

**P-3.3 `SysSettings.GetValue` in C# is written with its full name** `Terrasoft.Core.Configuration.SysSettings`: an
entity of the same name exists in `Terrasoft.Configuration`. build. used by: the C# style guide, `HowToReadAndWriteSysSettings`.

**P-3.4 Licensed objects refuse a write from an unlicensed user** (`LicException`); a write through
`SystemUserConnection` passes; the standard "Add data" step did not check the licence. 8.3, run. used by: `HowToUseSystemUserConnection`.

**P-3.5 `SetColumnValue` for a lookup takes `<Name>Id`**, otherwise the value is not saved. build. used by:
`HowToUpdateRecordWithESQ`, the C# style guide.

**P-3.6 `Contact.Email` may be empty while `ContactCommunication` holds a primary email.** 8.3, sql. used by: -.

**P-3.7 A new boolean column gets the database default (false) on existing rows**, not a value from logic. 8.3,
run. used by: `objects` add-column note.

**P-3.8 Approvals are `SysApproval`** (`EntityId`, `IsCanceled`, a status lookup); a client's own approval tables
exist beside it and processes cancel them independently. 8.3, sql + source. used by: -.

**P-3.10 An entity listener refuses a save with `entity.Validating` + `EntityValidationMessage`, no exception.**
Subscribed in `OnSaving`, the handler runs after it, in the same pass as the platform's required-column check; a
message aborts the insert or the update. OData answers 500 with the text in `error.innererror.message`; DataService
(the Freedom UI save) answers `success: false`, `responseStatus.ErrorCode` "ValidateException", the text in
`Message`; the page shows the text in a toast and stays unsaved. A throw in `OnSaving` gives the same answers with
the exception's class as `ErrorCode`, and comes before the required-column check. 8.2.3, run (S40-T05, a UI case
and OData / DataService calls). used by: `HowToPreventRecordSaveWithEventListener`, the Tests recipe, CS 4.2.

**P-3.12 Every record-right row carries a source, and the API grant replaces the row of the same unit and operation.**
`SysEntitySchemaRecRightSource` is a lookup of four sources (`Author`, `Owner`, `Default`, `Manual`), not a row per
detail; `Sys<Entity>Right` rows point at one through `SourceId`. A Contact created over OData got nine rows from the
platform itself (Author and Owner: read, edit, delete; Default for "All employees": the rest); then
`DBSecurityEngine.SetEntitySchemaRecordRightLevel(unit, schema, record, Read, Allow, <Manual source id>, false)` for
"All employees" left nine rows - its read row now with source Manual and the level the call gave. Rights a detail
grants go through that call, not through inserted rows. 8.2.3, run + sql (S42-T01). used by: `HowToManageRecordAccessRights`.

**P-3.13 `UseAdminRights = true` (the default of EntitySchemaQuery and Entity) CHECKS the caller's rights; `false` lifts
them.** Read from the platform's code (Terrasoft.Core 8.2.3 and 8.3.2 decompiled): `EntitySchemaQuery.AddRightCondition`
returns at once when `!UseAdminRights`, `CreateSelect` reads the schema only when `!UseAdminRights` or reading is allowed,
and `Entity`'s insert / update / delete check the operation and column rights only when `UseAdminRights`. A user in System
administrators gets no rights condition either way: a probe service counted a Contact with all its right rows deleted as
1 for Supervisor with true and with false, and the SQL text of both was the same plain select. So test a rights path as an
ordinary user. source + run (S42-T01 N-27 settled). used by: `HowToControlAdminRights` (corrected: it said true bypasses),
`HowToEvaluateStoredUiFilterAgainstRecord`, `HowToOverrideFileUploader`, `HowToAggregateWithESQ`, the creatio-kb skill.

**P-3.11 An ESQ filter on a lookup takes the column name, not `<Name>Id`.** `CreateFilterWithParameters(Equal,
"UsrStatus", guid)` compiles to `"UsrStatusId" = @P1`; the path `"UsrStatusId"` throws `ItemNotFoundException`
"Column by path UsrStatusId not found in schema". (`SetColumnValue` is the other way round, P-3.5.) 8.2.3, run
(S40-T05, both forms in one service call). used by: `HowToReadRecordsWithESQ`, `HowToFilterWithOrGroupInESQ`, CS 10.

**P-3.9 `ModifiedOn` of records and `SysProcessLog.StartDate` share one zone and agree to the second;** the user
sees their own zone, so a search window must be converted or the log looks empty. 8.3, sql. used by:
`records.local_time`, `process_runs` `time_zone`.

**P-3.14 A lookup column's constant default (a row Id written by the object toolkit) is applied on an OData insert that
omits the column:** "new records get status X" needs no code. 8.2.3, run on PostgreSQL (S46-T11, the pilot). used by:
`objects.py column ... default`.

**P-3.15 `StoringObjectState` (`entity.StoringState == StoringObjectState.New`) is in `Terrasoft.Core.Configuration`.**
With only `using Terrasoft.Core` and `using Terrasoft.Common` the compile gives CS0103; adding the using fixed it. 8.3.2
binaries, build (S46-T11, the pilot). used by: CS code style (Platform facts), `HowToUseEntityEventListener`.

**P-3.16 A listener's `OnSaving` can number a new row from a `Select` with `Func.IsNull(Func.Max(col), Column.Const(0))`
over the same table (filtered by the parent), and a number the client sent is overwritten.** A second child sent with
number 99 and a typed label was saved as 2 and `<parent label>/2`. 8.2.3, run (S46-T11, the pilot). used by: -.

**P-3.17 A record created before the record-permissions flag of its object was turned on has no `Sys<Object>Right` rows:** a user other than the admin is refused it, so a rights case grants the user and creates its records after the flag. A rights-denied PATCH may answer a validation message and leave the record unchanged. 8.2.3, run + sql (a benchmark task).

**P-3.18 An OData insert into an object with operation permissions on, by a user whose highest matching row has no create, is refused with `Insufficient permissions to add record in object "<Object>".`** (the OData message is `An error has occurred. | <that text>`); `rights_case` matches the part before the object name. A user who holds no "Access to OData" system operation (`CanUseODataService`) is refused earlier with `Current user does not have sufficient permissions to use OData.`, which is not the object's denial: the rights case needs that operation granted to both users (All employees, for the run). The rows of the object are a priority list and the highest matching row decides, so the role's row goes above the All employees row and the All employees row keeps read only. 8.3.2, run (S55-T10). used by: `rights_case`.

**P-3.19 Column permissions are rows of `SysEntitySchemaColumnRight` (object root UId, column UId, role, `RightLevel` 0/1/2, `Position` 0 = highest); an open column is one row All employees / 2 / 0, and the platform writes it.** Installing an object with `AdministratedByColumns` on (metadata `D16`, then `SysSchemaProperty`) wrote that row for every column, and one more for a column added later; the designer lists only the columns with other rows and reads the table directly. The table has no entity schema (a binding needs the view `VwSysEntitySchemaColumnRight`, whose insert fails on `RightLevel`), no foreign keys, `Id` from its default. A package SQL script that rewrites the rows of the listed columns installs `after-data` and reruns only when its body changes. 8.3.4, run + sql. used by: `code/Backend/SQL/HowToSetColumnPermissionsFromAPackage_PostgreSQL.sql`.

**P-3.20 Default record rules are rows of `SysEntitySchemaRecordDefRight` (object root UId, author, grantee, `Operation` 0/1/2, `RightLevel` 1/2, `Position`); the install of an object writes none.** Rows written by a package SQL script show in the designer as written. 8.3.4, run + sql. used by: `code/Backend/SQL/HowToSetDefaultRecordRightsFromAPackage_PostgreSQL.sql`.

**P-B1 An ESQ on a column that does not exist on this site fails the whole query**
(`ItemNotFoundException: column at path X not found in schema Y`), including every message built from it. The
usual cause: a designer column in a package of one site only, never exported. 8.3, run + sql. used by:
`diff against env` (S22-T04), `index --env` (S31-T10), `HowToGuardESQAgainstMissingColumn`. The guard:
`esq.RootSchema.FindSchemaColumnByPath(path)` returns `null` for a missing path (one level or a lookup path), and
`GetSchemaColumnByPath` throws `ItemNotFoundException` - 8.3.2, run: an `EntitySchema` built over the local
`Terrasoft.Core.dll`, both methods called (2026-11-21, was N-1).

**P-B2 `SysSchemaSource` of a source-code schema has two rows:** `<Name>Schema.cs` (the generated class) and
`<Name>.cs` (the code). Check `<Name>.cs`. 8.3, sql. used by: `push` script compile, `verify_pushed` (S33-T05).

**P-B3 `SysSchema` has no compile-status column** (`Id, UId, Name, SysPackageId, ManagerName, MetaData, Checksum,
IsChanged, LastError, MetaDataModifiedOn, StructureModifiedOn, Descriptor, IsNetStandard, ...`); "published"
cannot be read from it, `LastError` was empty during P-A4. 8.3, sql. used by: `push`, `schema_layers`.

**P-B4 The database `TimeZone` is UTC and `CreatedOn` is stored in UTC.** 8.3, sql. used by: `records.py`.

## PostgreSQL

**P-4.1 Identifiers are case-sensitive:** unquoted `UsrOrder` becomes `usrorder` (`relation does not exist`); quote
every table and column. sql. used by: `env_sql` docs, `integrity.py`, the SQL recipes.

**P-4.2 `pg_trgm`, `fuzzystrmatch`, `unaccent` are available on PG 16** and installed by `CREATE EXTENSION IF NOT
EXISTS` from a BeforePackage SQL script. run. used by: `sqlscripts` recipes.

**P-4.3 `unaccent()` is STABLE, not usable in an index;** an IMMUTABLE wrapper over the dictionary
(`public.unaccent('public.unaccent'::regdictionary, $1)`) is. run. used by: `HowToUseCustomQueryFunction`.

**P-4.4 `Func.CustomFunction("name", ...)` in ESQ generates `public.name(...)` itself;** passing `public.name` gives
`public.public.name`. run. used by: `HowToUseCustomQueryFunction`.

**P-4.5 `CustomQueryFunction` is an `IQueryColumnExpressionConvertible`, not a `QueryColumnExpression`;** the type
error appears only at build. build. used by: the ESQ recipes.

## OData 4

**P-5.1 `$select` names a lookup as `<Column>Id`; `$filter` uses the path `<Column>/Id`.** `<Column>Id` in a
filter gives 500 "column at path not found", wrapped in an `ObjectContent` serialisation error. 8.3, run. used by:
`env_odata`, `Environment.odata`, the DSL `check-record` filters.

**P-5.2 An OData insert runs the object's logic** (listeners, signal processes) as a UI save; a listener may reset a
column on insert (set it with a separate PATCH); required columns are checked. 8.3, run. used by: the tester
skill, `seed` as the way around it (S34-T08).

**P-5.6 Fixture rows written by raw SQL skip listeners and processes** (no numbering, no signal, no defaults of P-3.14); use the
dev-only `seed` line of a backend case or an OData insert, and `make_fixture` for the row's shape. 8.3.2, run (S48 field report).
used by: the tester skill, `make_fixture`.

**P-5.3 Deleting test records:** OData DELETE as the user; rows with a foreign key to the record first. 8.3, run.
used by: the DSL `delete`, `cases_from_package` cleanup.

**P-5.4 Multi-line values come back in JSON raw;** strict parsers fail. 8.3, run. used by: `clio.py` strict=False.

**P-5.5 OData refuses a row that carries an `Edm.Stream` column value before it writes anything:** a `SysFile` insert
with `Data` answered `400 The request is invalid.` (inner: "Read called with an open stream or textreader"), no row;
the same insert without `Data` was created. Files go through the file upload, not OData; the bytes of a test file written
by SQL (`env/sql.py`) are the way round it. 8.2.3 (.NET Framework), run (S40-T06; the first half of N-19; S63-T02 again). used by: -.

## Services and calls

**P-6.1 REST and WCF need the login cookies and the `BPMCSRF` token;** a WCF error is an HTML page with the exception
inside; `ProcessEngineService.svc/<Process>/Execute?ResultParameterName=...` answers a JSON string inside XML. 8.3,
run. used by: `Environment`, `env_call`, `run_process`.

**P-6.2 A process over HTTP:** GET `ServerModel/ProcessEngineService.svc/<Process>/Execute?<Param>=<v>&ResultParameterName=<p>`
(the path is `ServiceModel/...`). 8.3, run. used by: `run_process`, `run_tests`.

**P-6.3 Server-to-browser messages are `Terrasoft.ServerChannel`, event `ON_MESSAGE`, with a `Sender`.** 8.3, run.
used by: `who_reads_message` (S33-T02), Classic recipes.

**P-6.4 A page that calls `init()` again from a server-message handler duplicates its sandbox and ServerChannel
subscriptions.** source. used by: `page_audit` (a candidate line), Classic recipes.

**P-6.5 A configuration service answers at `/0/rest/<Service>/<Method>`, never at `/0/ServiceModel/<Service>.svc/...`
(.NET Framework).** A `[ServiceContract]` `BaseService` class in `Files/cs` of an assembly package, with no route
attribute and in plain `Terrasoft.Configuration`, answered right after `push-pkg`; the same in a source code schema with
`[DefaultServiceRoute]` answered only after `compile-configuration`; the `.svc` URL gave 500 / 404 for both.
`[DefaultServiceRoute]` needs `using Terrasoft.Web.Common.ServiceRouting;` or the configuration build fails with
CS0246 and the site shows "Compilation error". 8.2.3, run + build (S40-T05). used by: the API recipes, `scaffold
source --service`, CS 3.7 and 10.

**P-6.7 A configuration service built for both runtimes keeps `#if NETFRAMEWORK` / `#else` around the response
object, and the .NET Framework site compiles the `NETFRAMEWORK` branch:** a probe service in `Files/cs` of the test
package answered `branch;NETFRAMEWORK`, with `Content-Type: text/csv` from `MimeTypeDetector.GetMimeType("x.csv")` and
the `Content-Disposition` set on `WebOperationContext.Current.OutgoingResponse`; the `ContentLength` set there did not
reach the client as a `Content-Length` header (the response was streamed). The `#else` branch
(`HttpContextAccessor.GetInstance().Response`) was not compiled here: no .NET host or bin at hand. 8.2.3, run + build
(S42-T01). used by: `HowToReturnAFileFromAWebService`.

**P-6.6 `Creatio.FeatureToggling.Features` has `GetIsEnabled(string)`, `GetIsEnabled(string, object)` and
`GetIsEnabled<TFeature>()`;** the string code and the `FeatureMetadata` class read the same state; the TestKit stubs
either (`FeatureStub.Setup("<Code>", bool)`, `Setup<TFeature>(bool)`, `Restore()`). 8.2.3 site and 8.3.2 assemblies,
build + two unit tests (S40-T05). used by: CS 3.6 and 10.

## Classic UI (7.x) DOM and model

**P-7 (one fact, many lines; 8.3 Shell, run unless marked).** No iframe: `/0/Nui/ViewModule.aspx#...` redirects to
`/0/Shell/#CardModuleV2/<Schema>/...`, a new record is `#CardModuleV2/<Schema>/add`; the loading mask is
`#loading-animation` (about 5 s). Control ids `{Schema}{DiffName}{Control}-el` / `-wrap`, label `{Schema}{Name}Label`;
control types `TextEdit`, `MemoEdit`, `IntegerEdit`, `FloatEdit` (also for Money), `DateEdit` + `TimeEdit` under one
name for DateTime, `CheckBoxEdit` (a hidden native input: a plain click does not work), `ComboBoxEdit`, `LookupEdit`.
State: `t-label-is-required`, `base-edit-disabled` on `-wrap` with `readonly` on the input, `t-btn-disabled`.
Model: `Ext.getCmp(<id without -el>)` gives `$className`, `enabled`, `isRequired`, `bindings.value.modelItem`;
`model.get(col)` is typed (Date, number, `{value, displayValue}`). Culture from `Terrasoft.Resources.CultureSettings`
(`d.m.Y`, `G:i`, decimal `,`, thousands space; input accepts `,` and `.`). A value commits on `change` (focus out).
Dropdowns render `div.listview` at the end of `body` with `li[data-value][data-item-marker]`; `LookupEdit` searches
on `keyup` (`searchDelay` 500), so text inserted without key events does not search; Enter opens the selection
window. Tabs `li[data-item-index=N]` in `#{Schema}TabsTabPanel-tabpanel-items`, active `ts-tabpanel-active-item`, N
is the position in `TabsCollection` (hidden tabs skip indexes), visited tabs stay in the DOM. Details
`{DetailSchema}Container`, grid `grid-{DetailSchema}DataGridGrid-wrap` (`grid-empty`; inline-editable ones
`configuration-grid`), rows `div.grid-listed-row[data-item-marker]`, component `{DetailSchema}DataGridGrid`
(`collection.getCount()`, `columnsConfig`), add button `{DetailSchema}AddRecordButtonButton-wrapperEl`; details and
the action panel load after the fields. Toolbar buttons: `[data-item-marker="SaveButton"]` is reliable, the id form
not always. A dirty card hides `CloseButton` and shows `SaveButton` and `CancelButton`. DCM:
`Terrasoft.controls.BaseStageControl`, id `SectionActionsDashboardActionsControlContainer`, stages
`.stage-item[data-item-marker]` with `stage-current` / `stage-passed`, sub-stages in a menu rendered in `body`;
a stage click runs `ValidateCard` then `saveMasterEntity`: **a stage change is a database write**. MessageBox
`.ts-messagebox-box`, buttons `span.t-btn-wrapper[data-item-marker="OK"]` (captions upper-cased by CSS). A
zero-width field is in the DOM but not visible. Business rules in the schema code (source): `ruleType` 0 =
BINDPARAMETER (`property` 0 visible, 1 enabled, 2 required), 1 = FILTRATION, 3 = set value. The AMD module variable
(`currentModule`) is shared by every instance of the page in the session (source). A mixin is `Ext.define` plus
`<Schema>Resources`; the 8.x pages' own modal windows are Freedom `mat-dialog-container` /
`.cdk-overlay-pane.modal-container`. used by: the framework's `Frontend/Classic` (S29-T08 brings the rest in),
`docs/dsl.md`, S34-T02 dialogs.

## Freedom UI (8.x)

**P-8.1 `sdk.Model.load({primaryColumnValue})` does not filter** and returns every row; filter by Id through a
`FilterGroup`. 8.3, run. used by: the remote-module recipes.

**P-8.2 A "page" built from copied HTML inside a Classic dialog runs none of the real page's rules and validations.**
source. used by: -.

**P-8.3 `sdk.HandlerChainService.instance.process` reaches the page's own `SCHEMA_HANDLERS` only with `scopes:
[...request.scopes]`;** without it a `usr.*` request the page handles resolves to `undefined` and its handler does not
run; with it, and through `request.$context.executeRequest` (which fills the scopes), the handler's value comes back.
8.2.3, run (S40-T05, one button, three dispatches in one UI case; N-21 settled). used by: the frontend guide 3.4 and
10, `StockRequestsReference`, `SdkFilterAndEnumReference`.

**P-8.4 `request.silent` is set on 8.2.3:** `crt.HandleViewModelAttributeChangeRequest` for a data-source attribute
comes with `silent: true` while the page loads the record and `false` for the user's edit. 8.2.3, run (S40-T05).
used by: `HowToReactToFieldChange`, `HowToDisableControlProgrammatically`, the frontend guide 10.

**P-8.5 A `crt.Input` binds its value through `control`; one with `"value": "$Attr"` and no `control` stops the
whole page from opening** (`TypeError ... reading 'replace'` in `_modifyInputType`, the shell's loading screen stays).
8.2.3, run (S40-T05). used by: `HowToBindAttributesToElements`, `HowToUseValidators`, `HowToUseConverters`.

**P-8.6 `crt.RunBusinessProcessRequest` sent imperatively (`executeRequest`) needs no `processRunType`:** it answered
`success: true` and the process wrote its row. 8.2.3, run (S40-T05). used by: `HowToRunBusinessProcessFromFrontend`.

**P-8.7 A `crt.FileList` needs its data wired or the page does not open.** `{"type": "crt.FileList", "items": "$X"}`
with no `columns` stops the whole page (`TypeError ... is not iterable` in `_setPredefinedColumnDefinitions`); with
`items: "$AttachmentList"`, `primaryColumnName: "AttachmentListDS_Id"`, `masterRecordColumnValue: "$Id"`,
`recordColumnName: "RecordId"` and one `AttachmentListDS_Name` column, on a page whose template ships the attachment
attribute and data source, it showed the record's file from `SysFile` (the object has no `<Entity>File`). 8.2.3, run
(S40-T05). used by: `HowToUploadAndShowFiles`, the frontend guide 10.

**P-8.8 A `crt.QuickFilter` of type `lookup` builds an inner combobox `<Chip>_ComboBox`;** its list is the attribute
`<Chip>_ComboBox_List` (with `<Chip>_ComboBox_List_Filter` and `_List_Sorting` beside it), loaded by the data source
`<Chip>_ComboBox_List_DS` (names read from `$context` and `dataSchemas` of a running list page, 8.2.3). Setting
`$context.<Chip>_ComboBox_List_Filter` to an `sdk.FilterGroup` and dispatching `crt.LoadDataRequest` for the `_List_DS`
changes the list at once (5 values, then 3, then 1 in the same session); the load request itself carries no filter
(`parameters` null), the filter lives in the attribute. A handler on `crt.LoadDataRequest` that pushes
`{type: "filter", value: <FilterGroup>}` into `request.parameters` filters the list's own (first) load, but only with a
COPY of the group (`Object.assign({}, g)` with `items` set back): the group itself gave "No data". A reload sent by a
handler did not refresh the shown list in that variant. The clio catalogue documents only the static
`config.recordsFilter` of the chip. 8.2.3, run (S44-T04). used by: `HowToFilterQuickFilterLookup`.

**P-8.9 `sdk.FilterGroup` has `addNotExistsFilter(path, subFilter)` and `addExistsFilter`** (the method list of the
prototype also has `addSchemaColumnInFilterWithParameters`, `addPrimarySchemaColumnInFilter`, the is-null and between
filters); with `[<LinkObject>:<column>].Id` and the links of one master as the subfilter, a selection window
(`crt.OpenSelectionWindowRequest`) lists only the records that have no link to that master. 8.2.3, run (S42-T02).
used by: `HowToOpenASelectionWindowAndLinkRecords`.

**P-8.10 A page handler on `crt.SaveDataRequest` did not fire on the Save of an existing record** (8.2.3, two runs) though
`crt.SaveRecordRequest` did and clio's catalogue says the page save emits one `SaveDataRequest` per data source: hook
`SaveRecordRequest` for save-time logic. `crt.DataGridActivateRowBusinessRulesRequest` fires twice per grid on page load
(`request.dataGridViewElementName` names the grid). 8.2.3, run (S42-T02). used by: `HowToReactToDetailRowChanges`.

**P-8.11 A Freedom UI detail is filtered by the parent through a `dependencies` merge in `modelConfigDiff`:**
`{"operation":"merge","path":[],"values":{"dependencies":{"<Grid>DS":[{"attributePath":"<child lookup column>",
"relationPath":"PDS.Id"}]}}}`. Without it a `viewElement` data source lists every row of the object; with it the grid listed
only the open parent's rows while another parent's row existed. 8.2.3, run (S46-T11, the pilot). used by: `pages.py
add-grid --master` (S46-T02).

**P-8.12 `crt.CreateRecordRequest` with `entityName`, `entityPageName` and `defaultValues: [{attributeName: "<lookup>",
value: "$Id"}]` opens the child's page with the parent prefilled, even when the child object has no section.** Without
`entityPageName` the platform looks for a registered section page and finds none (clio `get-request-info
crt.CreateRecordRequest` says so). Opening an existing child row from the grid of a child with no section was not tried. 8.2.3,
run (S46-T11, the pilot). used by: `pages.py add-grid --add-button` (S46-T02).

**P-8.13 A page business rule with the action "required" makes the save fail with `Field: "<Caption>". Error: Enter a
value`; the record is not written.** A UI case that clicks Save must expect a refusal: `click SaveButton` throws, keep that
output as the evidence and check the record in the database. 8.2.3, run (a UI case plus a database check; S46-T11, the
pilot). used by: the DSL `expect error` (S46-T06).

**P-8.14 The page templates `PageWithTabsFreedomTemplate` and `ListPageV2Template` live in the package `CrtUIPlatform`.** A
package that depends only on a core base package needs that dependency before it ships pages; whether the push fails
without it is `N-30`. 8.2.3, sql (`SysSchema` join `SysPackage`; S46-T11, the pilot). used by: `push.py deps` (S46-T04).

**P-8.15 A process's pre-configured page has no address; it opens from the running element's id.** The waiting element of a
run has one id in `SysProcessElementLog.Id`, `SysProcessElementData.Id` and `SysProcessElementToDo.Id` (the
communication panel's task list row, with `Title`, `ContactId`, `SysProcessDataId` = the run). The shell's task list sends
`crt.OpenProcessPageRequest {processElementUId: <that id>}`; its handler posts `ProcessEngineService.svc/GetExecutionData
{elementUIds: [id]}` and pushes the page (`ProcessCardModuleV2` state, no URL of its own) over the current one. The same
request through `require(['@creatio-devkit/common'])` and `sdk.HandlerChainService.instance.process(...)` from any Shell
page opens it, and a click on the element's button completes the task. 8.2.3, sql + run (S45-T09, five runs); the handler
read in the 8.3.2 shell bundle. used by: the framework's `open process-task`.

**P-8.16 A Freedom UI pre-configured page is a page whose parent is `BaseMiniPageTemplate` (`CrtUIPlatform`,
`Group: MiniPage`); the process element (`PreconfiguredPageUserTask`, `ClientUnitSchemaUId` = the page UId) lists the
page's buttons in its own `Buttons` parameter** (`{ItemUId, Caption{isLczValue}, Name, Id, Tag: "<Name>_clicked", Event:
"clicked", PerformClosePage}`, the caption text in the process resources as
`BaseElements.<Element>.Parameters.Buttons.Value.<ItemUId>.Caption`), and a flow out of the element per button carries
`GV2 = {"$type": ..., "<element UId>": {"$type": ..., "$values": [<button ItemUIds>]}}`. The install reads such a flow
through the element's result parameter (`PressedButtonCode` with `L13` `IsResult: true`); without that flag the install
fails with a `NullReferenceException` in `ProcessSchemaConditionalFlow.SpecifyConditionalSequenceFlow`. The element's
`OwnerId` is `[#SysVariable.CurrentUserContact#]` (a `{SysVariable...}` text fails at run time with "Expression
expected"). 8.2.3, build + run (S45-T09); the flow method read in the 8.3.2 `Terrasoft.Core.dll`. used by: the process
toolkit's user task catalog (`result`), `pages.py from-schema` (the template's buttons).

**P-8.17 `CompleteExecuting` of a pre-configured page task takes the button's `Tag` (`SaveButton_clicked`), not its code or ItemUId;** `POST ServiceModel/ProcessEngineService.svc/CompleteExecuting {processElementUId, parameterValues: [{name: "PressedButtonCode", value: "<Tag>"}]}`. With the code (`SaveButton`) the call answers 200, the task completes and the run ends in `Error: Conditional branching error. No condition has been executed` (`ProcessSchemaConditionalFlow.GetButtonsCode` builds the flow's codes from the button `Tag`; `ConditionalSequenceFlow.CheckPressedButtonCode` compares). 8.3.2, run + binaries (S48-T11). Closing the task page steps the Shell back one history entry past the host form.

**P-8.18 `POST ServiceModel/ProcessEngineService.svc/CancelExecution {"processDataIds": "<id>;<id>"}` cancels running process instances:** the `SysProcessLog` row reads `Canceled`, an open page task's `SysProcessElementLog` row too, and the `SysProcessData` row is removed. 8.3.2, run (S48-T13; `env/proc-runs.py cancel`, dev sites only).

**P-8.19 A Read data result gives one level of columns:** a two-level `EntityColumn` path (`[EntityColumn:{UsrContact}].[EntityColumn:{Contact.Name}]`) over the result answers an empty string, with the default column fetch and with `EntityColumnMetaPathes` set. Read the related object with a second Read data (or a script task). 8.3.2, run (S48-T13).

**P-8.20 A Freedom UI `crt-data-grid` row carries the classes `mat-mdc-row mdc-data-table__row cdk-row ng-star-inserted`; the clicked row gains `crt-data-table-row-active`, none is marked before a click; the grid renders one extra `role=row` of empty cells.** 8.3.2, run (S48-T12; the framework's `row has class` and `active row` asserts).

**P-8.21 The start timer of a timer-started process is a Quartz CRON trigger named after the process:** `qrtz_triggers.trigger_group` and `job_group` = the process schema UId, `trigger_name` and `job_name` = the start timer element's UId, `trigger_type` `CRON`, state `WAITING`, the element's CRON and zone in `qrtz_cron_triggers` (`cron_expression`, `time_zone_id`), job class `Terrasoft.Core.Scheduler.RunAppJob`; it exists right after the push with compile and publish, before any run. `next_fire_time` is .NET ticks in UTC. 8.3.2, sql (S49-T02; `process_timers` lists it as `(start timer)`).

**P-8.22 `RunProcess` refuses a process whose only start is a timer:** `success: false`, `processId` the empty GUID, `errorInfo.message` `You cannot run this process manually because it only contains automatic start events`; no `SysProcessLog` row. 8.3.2, run (S49-T02; `run_process` adds the `process_timers / fire_timer` hint).

**P-8.23 Moving a start trigger's `next_fire_time` to now + 20 s starts the process:** the run (owner Supervisor) started 33 s after the new time (the scheduler's poll), completed, and the trigger read `WAITING` again with `next_fire_time` back on the CRON's next date. No restart was tried. 8.3.2, run (S49-T02; `fire_timer` with an empty record).

**P-8.24 Freedom UI mini page modal sizes S, M, L and XL map to `420px`, `540px`, `60vw` and `90vw` via the `<Page>AppearanceSettings` addon, not `Main.layoutConfig.width`.** `BaseMiniPageTemplate` sets `Main.layoutConfig.width` to `420`, while the Freedom modal size comes from an `AddonSchemaManager` schema (`AD3: "AppearanceSettings"`, `properties.json` `AddonName: "AppearanceSettings"`, `TargetSchemaManagerName: "ClientUnitSchemaManager"`, `TargetSchemaUId: <page UId>`) with `AD4: {"modalSettings": {"size": N}}` (`Small=1` `.modal-size-small` 420px default for mini pages, `Medium=2` `.modal-size-medium` 540px, `Large=3` `.modal-size-large` 60vw, `ExtraLarge=4` `.modal-size-extra-large` 90vw default for non-mini pages; `None=0`, `Custom=5`). Verified on `UsrMiniS_MiniPage` (420px), `UsrMiniM_MiniPage` (540px) and `UsrMiniL_MiniPage` (864px at 1440px viewport = 60vw) in `ModalPageDesigner` and from the 8.2.3.1351 designer bundle. 8.2.3, run + source (S62-T05). used by: `pages/tests/fixtures/UsrDetailProbe`.

**P-C1 `Model.create('<Entity>')` then `model.load({attributes: [...]})` from an Angular element** returns rows as
plain objects keyed by attribute; only text columns and the no-filter call were exercised (N-3). 8.3, run.

**P-C2 A plain `href` inside the element's shadow DOM navigates the Shell** to `#Section/<ListPage>` in the same
tab. 8.3, run.

**P-C3 A page resource string is an input of a custom element** (`"linkCaption": "#ResourceString(Key)#"`) when both
exist: the `B2` entry in the page's `metadata.json` diff (UId in the order line too) and `LocalizableStrings.Key.Value`
in `Resources/<Page>.ClientUnit/resource.<culture>.xml`. 8.3, run. used by: `pages.py set-value` (S29-T07).

**P-C4 A designer list page with every standard element removed keeps `SectionContentWrapper`;** an element with
`parentName: SectionContentWrapper, propertyName: items` renders full width under the title, no `layoutConfig`.
8.3, run. used by: the remote-module recipes.

**P-C5 `:host { width: 100% }` with a padding overflows the parent;** `box-sizing: border-box` on `:host` fixes it.
run. used by: the remote-module recipes.

**P-C6 The devkit typings (`@creatio-devkit/common` 0.822) do not describe `model.load` options** (`ɵ` re-exports
of `@creatio/base`, not shipped). source. used by: -.

## clio

**P-9.1 `execute-sql-script` on a SQL error prints `<SQLSTATE>: <text>` and `Done` with exit 0;** a parser that
looks for `[ERR]` only misses it. run. used by: `environment.sql_failed` (`_SQLSTATE_RE`).

**P-9.2 Several statements in one file give one row counter.** run. used by: `Environment.sql` (one call per
statement), S33-T03.

**P-9.3 The table output wraps wide columns;** `-v csv -d <file>` or `substr` / `md5` in SQL. run. used by:
`Environment.sql` (`-v json -d`), `schema_layers` md5.

**P-9.4 From PowerShell the double quotes of inline SQL are lost;** SQL in a file with `-f` is reliable. run. used
by: `Environment.sql` file form.

**P-9.5 `-d <file>` wrote nothing on some queries** while the same SQL without `-d` worked; cause unknown (N-11).
Not reproduced on 8.2.3 with clio 8.1.0.158 (S40-T06): a select with rows, an empty select (`[]`), an update (`0`) and
two statements all wrote the file - and with two statements the file holds the FIRST statement's result only.
used by: S33-T01 "drift not checked".

**P-9.6 `push-pkg` prints noise on success** (an HTML 500 page, `AppInfoValidator`, "Error while saving the metadata
of application ...", "Cannot combine app info"); exit code always 0. run. used by: `push` step parsing.

**P-9.7 `compile-package --wait` is not accepted by the installed clio** (prints help); without it works. run. used
by: `push` compile step.

**P-9.8 `last-compilation-log` shows `Terrasoft.Configuration` only, other packages' errors included.** run. used
by: `push` compile log check.

**P-9.9 One compilation at a time per site:** a `compile-configuration` sent while another build runs fails with
`InvalidOperationException: Cannot run compilation because another compilation is in progress`. Seen twice on
2026-11-23: two agents' compiles at once, and a compile sent 30 s after a `push-pkg` whose install was still running
its own build (`Terrasoft.Configuration.Dev.csproj`). 8.2.3, run (S35-T03, S40-T06; the first half of N-14). used by:
`push` (`compile FAILED` says whose), S35-T03; `pipeline.py deploy` waits it out (S35-T04).

**P-9.10 The compile history is the table `CompilationHistory` (not `SysCompilationHistory`): one row per project,
written as that project's build ends** (`ProjectName`, `Result`, `DurationInSeconds`, `ErrorsWarnings`); one full
`compile-configuration` wrote 57 rows for 57 projects a few seconds apart. 8.2.3, sql (S40-T06; the first half of N-15).
used by: -.

**P-D2 Git Bash rewrites an argument starting with `/`** (`/0/Shell/...` becomes a Windows path); pass the full URL
or `MSYS_NO_PATHCONV=1`. run. used by: `docs/dsl.md`.

**P-D3 UTF-8 Cyrillic literals in a SQL script file are stored correctly;** only the console output may look
garbled. run. used by: S33-T09.

**P-D4 `clio restart` may be blocked by the agent's permission policy;** plan for a person to restart. used by:
the author skill. clio's MCP server has no restart tool; `clio restart-web-app -e <env>` on the command line does it (S46-T11, run; the kit's `site.py restart` is S46-T10).

**P-9.11 clio `validate-page` rejects literal captions on `crt.DataGrid` columns** (`"caption": "Number"`, 6 errors on one
page). The accepted form is `#ResourceString(<Grid>DS_<Col>)#`, plus the page string and its B2 metadata entry
(`PageSchema.ensure_resource_string`). The kit's own validator accepted the literal form. 8.2.3 target, run (S46-T11, the
pilot). used by: `pages.py add-grid` (S46-T02).

**P-9.12 `Terrasoft.Core.Packages.BuildResultType` is Success=0, Error=1, NoChanges=2;** clio's "build result 0" is a success.
8.3.2, reflection on `Terrasoft.Core.dll` (S48-T01). used by: `push.py` (compile-package verdict).

**P-9.13 A `compile-package` writes a `<Pkg>.csproj` `CompilationHistory` row, then a `Terrasoft.Configuration.ODataEntities.csproj`
row about 20 s later;** `CreatedOn` is UTC. 8.3.2, sql (S48-T01). used by: `push.py` (the polling without `--wait`).

**P-9.14 clio 8.1.0.158 writes `[]` for a select with no rows and `0` for an update with no rows;** no file after `Results saved to`
is a lost answer, not zero rows. 8.3.2, run (S48-T03). used by: `environment.sql_answer`.

## Windows and Git Bash

**P-10.1 `python` may be the Microsoft Store stub;** `py` sometimes answers "Permission denied" and a retry works;
a direct interpreter path always works. used by: S33-T09, `agent_setup.py`.

**P-10.2 Byte damage:** a heredoc in Git Bash loses backslashes, `sed -i` strips CRLF, Python output in cp1251
fails on Cyrillic without `PYTHONUTF8=1`. used by: the agents' briefs, S33-T01 (CRLF kept), S33-T09.

**P-10.3 Git:** GitHub Desktop stashes on a branch switch; `git stash` on a clean tree saves nothing and the next
`stash pop` applies and drops someone else's stash. used by: the agents' briefs (the agents never run git).

## Integrations and queues

**P-11.1 A static `HttpClient` for the whole application process** shares timeouts and headers across every call.
source. used by: `RestClient`, the C# style guide.

**P-11.2 A database queue with no retry limit under a per-minute timer** produced tens of millions of attempts over a
few thousand rows and millions of external requests a day; a retry limit and closing unrecoverable errors are
mandatory. run. used by: `HowToDrainQueueTableWithAttemptLimit`, the C# style guide.

**P-11.3 An in-memory C# queue with a Quartz worker loses its content on an application restart;** dedupe by key
and a 60 s window. source. used by: `HowToDrainQueueTableWithAttemptLimit`, the C# style guide.

## Enterprise lint evidence

**P-L1 GetEntityCollection retrieves the query result.** A collection read in a loop can therefore repeat query work.
The staged C# check uses brace matching to flag collection reads and ESQ construction in loop bodies.
[Creatio Academy ORM reference](https://academy.creatio.com/docs/developer/back_end_development/data_operations_back_end/orm/overview)

**P-L2 ESQ collections have a platform cap controlled by MaxEntityRowCount.** The staged C# check looks for an explicit
limit or primary-key filter before fetching a collection.
[Creatio Academy delivery guidance](https://academy.creatio.com/guides/dev/development-on-creatio-platform/development-tools/delivery/customize-delivery-process/overview)

**P-L3 ESQ supports a result cache keyed by CacheItemName.** It can use a custom ICacheStore through Cache. The staged C#
check looks for those identifiers when a class reads a lookup.
[Creatio Academy cache reference](https://academy.creatio.com/docs/7-16/developer/back_end_development/data_storage_and_cache/overview)

**P-L4 Process script tasks store their C# body as decoded CH1 text.** The process toolkit returns that text from
script get. The lint threshold of 60 lines is kit policy. See P-A3 for how the platform generates the code.

## Not verified (do not turn into recipes as they stand)

| Id | Claim | Owner | The check that would verify it |
|---|---|---|---|
| N-2 | `HandlerChainService.instance.process({type: 'crt.UpdateRecordRequest', ...})` from a remote element without `$context` | middle | one case line on the test site; S40-T06: the test site has no remote element built (no Angular project in its workspace) |
| N-3 | `model.load` with a `FilterGroup` from a remote element; lookup values as `{value, displayValue}` | middle | one case line on the test site; S40-T06: the test site has no remote element built |
| N-4 | the Freedom record URL `#Card/<FormPage>/edit/<Id>` from a remote element | middle | one case line on the test site; S40-T06: the test site has no remote element built |
| N-7 | ReadData with an empty filter reads an arbitrary row | middle | a process case on the test site; S40-T06: not built - it needs the Read data result mapped into a parameter and an ordering to compare with |
| N-11 | why `clio execute-sql-script -d <file>` wrote nothing on some queries | senior | S33-T01 drift step; not reproduced in four shapes (P-9.5) - needs the original query |
| N-14 | a restart mid-compile breaks the compile (clio core-rules, docs; the serialising half is P-9.9) | senior | not tried: it would break the shared test site's build for everyone |
| N-15 | the application reloads about two minutes after the last `CompilationHistory` row; a restarted instance warms up 1-10 minutes (clio core-rules-details, docs; the row half is P-9.10) | senior | a timed reload after a compile on the test site |
| N-16 | a `process-name` compile of a business process reloads the configuration on .NET Framework only; on a .NET host it reloads nothing (clio core-rules, docs) | senior | the test site is .NET Framework: a `compile-package` after a script change, then a run without restart; S40-T06: the test site is .NET Framework only, the .NET half needs another host |
| N-19 | a foreign-key rejection can come from an entity event handler, not the mapping (clio core-rules-details, docs; the `Edm.Stream` half is P-5.5) | middle | a backend case on a listener that writes a bad lookup |
| N-20 | an Interface Designer save keeps only the code inside the five markers of a Freedom UI page; helpers above `return` disappear (clio routing, docs) | middle | a page with a helper, one Designer save on the test site, `schema_diff`; S40-T06: needs a save in the Interface Designer (a browser session the test utility does not drive) |
| N-28 | the first `push-pkg` sent right after a site restart (a `deploy`'s closing restart) failed once with no reason in clio's output and passed a minute later (S27-T09, the test site 8.2.3) | senior | not reproduced (S44): `push-pkg` at 0 / 30 / 60 s after `restart-web-app`, and again after `restart-web-app --wait-ready` + `clear-redis-db` - all six installed, the first right after the bare restart waited out the warm-up inside clio (48 s); the cause of the one failure is unknown, not a warm-up shown; kept until it happens again with clio's whole output |
| N-29 | a new `Files/cs` entity listener answers before a web app restart on 8.2.3 (the pilot restarted after the push and never checked) | senior | insert a row before restarting and read the listener's output (the label); S46-T11 |
| N-30 | a push of pages without the `CrtUIPlatform` dependency fails (on 8.2.3), or only fails later in the designer | senior | push a copy of the package without the dependency on a throw-away site; S46-T11 |
| N-31 | an after-data SQL script updates existing rows (the pilot's site had no parent rows) | senior | insert a row with an empty status, reinstall the package (change the descriptor `ModifiedOnUtc`), read the column; S46-T11 |
