---
name: creatio-standards
description: The development standard every Creatio artifact follows - the Must/Should rules for naming, the task key on every element, the data model (columns in level 1, defaults and required flags in level 4), business processes (one kind of start, the suffix), source code and Freedom UI (logic in level 3, pages call it), integrations, access rights, environments and performance, with the new-environment and code-review checklists. Read for "standard", "naming", "best practice", "task key", "process suffix", "review checklist", "what goes to PROD".
version: 2
---

# Creatio development standard

The dev reads this once before the first artifact of a task and reads the review checklist last before the push; the
author reads the checklist when reviewing the dev. The package layers the rules name (levels 1-5) are
[creatio-architecture](../creatio-architecture/SKILL.md). No-code is code: a page, a business rule or a process follows
the same naming, placement and review rules as C#.

**Must** - mandatory; a deviation is the human's decision, written into the task (`questions.md`, or the card).
**Should** - deviate only with a stated reason in the report. **May** - optional.

Placeholders: `Usr` is `package.prefix` of `project.json`. The task key is the issue tracker key the task names in
`task.md` (`PROJ-1234`, `AB#1234`), else the task folder id. The maintainer (`<Company>`) is a question to the human the
first time a task creates a package on an environment.

## Naming

- **Must:** every schema, column, system setting and package carries the project prefix; codes are English PascalCase
  and say what the thing is for: `UsrContractApprovalStatus`, not `UsrStatus2`.
- **Must:** no designer default names: `UsrNewColumn1`, `UsrSchema3c2a`, `Process_1a2b3c` are defects.
- Objects are singular nouns (`UsrContract`); a lookup column is named after the object it points to
  (`UsrContractType`); a boolean reads as a statement (`UsrIsSigned`, `UsrHasAttachments`).
- **Must:** an object used as a lookup ends with `Lookup` (`UsrContactTypeLookup`): it is visible without opening the
  schema, its values are what gets lost between environments, and the lookup system operation covers it.
- **Must:** a process code ends with the suffix of its kind of start: `_IntProcess` (an external system),
  `_SignalProcess` (record added, changed, deleted), `_ManualProcess` (a button, an action, the process library),
  `_TimerProcess`, `_SubProcess` (reusable, called from other processes). Several signals of one kind on one flow keep
  `_SignalProcess`.
- Packages are prefix + layer or domain (`UsrObjects`, `UsrData`, `UsrSourceCode`, `UsrSales`); system settings are
  prefix + purpose (`UsrErpApiUrl`). C# names follow `code_style("get")`.
- **Should:** captions are human-readable and localized where the system is multilingual.

## The task key on every element

- **Must:** every new or changed element carries the task key: objects, columns, processes, cases, business rules and
  page fields. It goes into the technical description (the designer's notes field), not the user-facing description;
  where an element type has no technical property the description is used, checked that it is not shown as a tooltip.
- Format: the key in square brackets first, then 3-7 words on the purpose: `[PROJ-1234] Discount calculation for VIP
  customers`. A later task appends its key after a comma (`[PROJ-1234, PROJ-1580] ...`); a key is removed only when the
  new task fully replaces the old requirement. Square brackets make the search exact.
- The human's commit message starts with the task key; a PR carries the key, a summary and the review checklist below.

## Data model

- **Must:** a new object inherits from `BaseEntity`, a lookup from `BaseLookup`.
- **Must:** columns are created in the object (`objects/objects.py column add`, the object designer), in the level-1
  package only. A field added from the page designer creates its column in the page's package and breaks the layers.
- **Must:** default values, required flags and filters live in the level-4 replacing object, never in level 1.
- **Must:** a column is not deleted in the release that stops using it: remove its references, mark it `[Obsolete]`
  in the caption, delete it in a later step of the deployment plan or a later release.
- **Should:** a column used in filters, searches, joins or as an integration key gets an index; indexes cost on
  insert and update, so only columns that are really queried, a few per object, integration keys and filters on
  large tables first.
- **Should:** a fixed set of values is a lookup, not free text.

## Business processes

- **Must:** one process, one kind of start, one flow (the suffix rule above). Creation and update that differ: two
  processes, or one branching point right after the start. A scenario that combines kinds (a signal that calls an
  external system) moves the integration part into a `_IntProcess` or `_SubProcess` and calls it.
- **Must:** a process with a script task lives in level 3 and never opens a level-4 page or calls a level-4 process;
  a process without one lives in level 4. Parameters are passed explicitly; errors return to the caller.
- **Should:** synchronous logic that must run on every save is a C# event listener (`recipe("get",
  "HowToUseEntityEventListener")`), not a signal process: a signal on a busy object costs load and hides in the log.
- **Should:** a signal start is as narrow as it can be (named columns changed plus a record filter, not "any change");
  a timer process is idempotent and works in limited batches.

## Source code (level 3)

- **Should:** read data through `EntitySchemaQuery` (it applies access rights); direct SQL only with a reason, knowing
  it bypasses them.
- **Must:** no hardcoded URL, credential or environment value: a system setting, a secured one for a secret
  (`sys_setting`).
- **Must:** a record id used in code is a named constant in one place and refers only to a record bound as data in
  level 2, so it is the same on every environment.
- **Must:** business logic is not in a page schema: a page calls a level-3 module or service, so one logic serves
  pages and processes alike.
- Code style and architecture rules: `code_style("get")` (C#: tabs, `using` inside the namespace, braces on every
  `if`, an interface per service with constructor injection and `[DefaultBinding]`, `CheckArgumentNull`, named `ILog`
  with values in brackets, XML docs on the public surface) and `code_style("get", guide="frontend")`.
- **Should:** level-3 C# that does not need the UI (calculations, mapping, validation, adapters) has unit tests
  (`<workspace>/tests/<Pkg>/unit/`, `code_style("get", "3.8")`); no-code logic is covered by the tester's cases.

## Freedom UI and no-code (level 4)

- **Must:** new UI is Freedom UI; Classic UI is maintained, not extended (the platform evolves in Freedom UI only).
- **Should:** behaviour is a business rule first (`rules/rules.py`); a page handler only when a rule cannot express it.
- **Must:** a page handler or a section override holds a call into level 3 and little else.
- **Must:** a field is never added in a way that creates its column from the page designer: column first in level 1,
  then the field (`pages/pages.py`).
- **Must:** before a designer is opened, the current package (`CurrentPackageId`) matches the layer of the change; a
  toolkit build names the package explicitly instead.

## Integrations

- **Should:** integration logic sits in its own package (`UsrIntegration`, level 3) so an external change touches one
  place; its objects (mappings, logs, sync state) are ordinary data model: structure in level 1, mapping values in
  level 2, behaviour in the integration package.
- **Must:** every integration runs as a dedicated integration user in a dedicated role with minimal rights, never as
  an administrator; records it creates get an owner by a documented rule (the integration user, or a business owner).
- **Must:** endpoints, timeouts and credentials are system settings, credentials secured.
- **Should:** requests and responses are logged without sensitive data under one correlation id per operation; a
  persistent log has a retention period and a purge timer. Retries only on transient errors, operations idempotent so a
  retry creates no duplicate. Integration processes are reusable `_IntProcess` subprocesses, not copies.

## Access rights

- **Must:** rights go to roles, never to a user; least privilege for users, integration users and system operations.
- **Should:** functional roles carry permissions, organizational roles the company structure; a record rule that
  follows the structure ("a manager sees the department's records") is the documented exception on an organizational
  role.
- **Must not:** rights on single records (`Sys<Object>Right`: `SysCaseRight`, `SysAccountRight`, ...) are never
  written or moved by SQL: the platform generates those rows per record, each with its source (P-3.12), and a script
  leaves them inconsistent. A grant on one record goes through `DBSecurityEngine` (`HowToManageRecordAccessRights`).
- **Must:** an object's rights **definitions** are the same on every environment and come from the project's
  **access rights matrix** (roles x objects x operations, plus column and default record rules); the task that adds an
  object or a role updates the matrix. In a loop task the `Rights` cell of the plan and the `rights` tier are that
  update. Operation rights travel as `SysEntitySchemaOperationRight` data bindings (`data/data.py rights`). Column
  rules (`SysEntitySchemaColumnRight`) and default record rules (`SysEntitySchemaRecordDefRight`) cannot be bound, so
  they travel as a package SQL script per object and layer (`code/Backend/SQL/HowToSetColumnPermissionsFromAPackage`,
  `HowToSetDefaultRecordRightsFromAPackage`). A layer a script carries is not changed in the designer on any
  environment.

## Environments and what moves between them

- **Must:** DEV, TEST and PROD at least; nothing is developed or configured directly on PROD, an emergency fix is a
  package too. **Should:** hard-code and no-code developers work on separate DEV environments merged through source
  control.
- Schemas travel in the project packages (push); lookup values, shared system setting values and roles as data
  bindings in level 2 (`data/data.py`); environment-specific values (URLs, credentials) are configured per
  environment; access rights definitions from the matrix (operation rights as bindings, column and default record
  rules as per-object SQL scripts, the rest per environment); users are created per environment; `Custom` is never
  used and never transferred.
- Rollback of a defect in business logic restores the previous version of the level-4 (and, if needed, level-3)
  packages; level 1 stays, so data users entered in new columns survives.
- Development tools (Telemetry Log, Maintenance tools, SQL Console) **may** be installed on DEV (Telemetry Log on TEST
  for end-to-end tests), never on PROD; no project package depends on them.

## Performance

- **Must:** no query inside a loop over records (N+1): one query, then work in memory.
- **Should:** an ESQ selects only the columns it needs and pages a large result; long work runs in the background;
  batch and timer processes work in chunks; a rarely changing setting is read once and cached; filter and join
  columns are indexed.

## What the kit checks, and what it does not

- `precommit_check(workspace, project=)` before every push: the staged files, the enterprise lint (an ESQ inside a
  loop, an ESQ without a row limit, a lookup read without a cache, a script task over the length limit, MSSQL-only
  SQL, a SQL script that is not backward compatible) and the layer gate of `architecture.json` (`prefix`,
  `kinds-per-level`, upward dependencies, cycles). `page_audit` over a page before its push; clio's `validate-page` over
  a Freedom UI page body.
- `describe.py arch-place <config> <kind> <name>` answers the package of a new artifact; `arch-check` lists what sits
  in the wrong level ([creatio-architecture](../creatio-architecture/SKILL.md)).
- For staged schemas with the project prefix, `precommit_check` blocks designer default names on schemas and own
  object columns. It reports missing process and `Lookup` suffixes and missing task keys in schema descriptions.
- Reviewers check task keys on individual elements, hardcoded URLs and ids, record rights (`Sys<Object>Right`) set
  by SQL, and logic inside a page.

## Checklist: a new environment (the human, once; the first task proves it)

- `SchemaNamePrefix` = the project prefix; `Maintainer` = the company; `CurrentPackageId` = the working package.
- Feature `Feature-UseSchemaDesignPackageUIdByHierarchy` off (`set_feature`, dev sites): on, the designer creates a
  generated package whenever the current package lacks a dependency; any such package is a defect, its content moves
  to the right layer and it is removed.
- One application in Application Hub; the packages of the layers created and bound to it; dependencies as the
  architecture says, no cycle; a `Dev workspace` with the sections under development; development tools on DEV only;
  rights from the access rights matrix.

## Checklist: code review (the author over the dev's report, the human over the PR)

- Every schema in the package of its layer; no generated package, nothing in `Custom`.
- Prefixed, meaningful codes, no designer defaults; lookups end with `Lookup`; process codes carry their suffix.
- The task key on every new or changed element, appended not replaced; in the commit and the PR.
- New columns in level 1; defaults, required flags and filters only in level 4.
- Level 3 references nothing in level 4.
- One kind of start and one flow per process; integrations in their own subprocesses.
- Page logic and overrides delegated to level-3 modules.
- No hardcoded URL, credential or environment value.
- No record right (`Sys<Object>Right`) changed by SQL; column and default record rules only through the per-object
  scripts; the access rights matrix updated when an object or role was added.
- Unit tests added or updated for testable level-3 logic; C# and client code follow `code_style("get")`.
