#!/usr/bin/env python3
"""
Inspect and change business processes stored in a package (library: ../creatio_schemas/process).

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

Every writing command accepts --dry-run: it prints the unified diff and changes nothing.
Expressions use {Parameter:Name} and {Element:El.Parameter:P} in place of the designer's
UId meta paths; the rest of the text is passed through.
"""

from __future__ import annotations

import json
import sys
from copy import copy
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from creatio_schemas import DATA_VALUE_TYPES, DVT_OF, Clio, ProcessSchema  # noqa: E402
from creatio_schemas.cli import CommandLine, parse_assignments, resolve_package  # noqa: E402
from creatio_schemas.platform_version import stamp  # noqa: E402
from creatio_schemas.process.catalog import DIRECTION, short_type  # noqa: E402
from creatio_schemas.process import ELEMENT_KINDS, TASK_ALIASES  # noqa: E402
from creatio_schemas.process.schema import RECORD_VALUES, SIGNAL_KEYS  # noqa: E402


# -- whole process ------------------------------------------------------------ #

def new(_, a):
    print(ProcessSchema.create(Path(a.package), a.process, a.caption, a.cultures, **stamp(None, a.project)).describe())


def new_version(_, a):
    p = ProcessSchema.new_version(Path(a.package), a.process, a.activate)
    print(f"{p.name} ({p.uid}): version {p.schema['IJ9']} of {p.descriptor.data['Parent']['Name']}" + (", active" if a.activate else ""))


def apply(_, a):
    from creatio_schemas.process.apply import apply_file
    try:
        lines = apply_file(resolve_package(a.target_package), Path(a.file), dry_run=a.dry_run, env=a.env, project=a.project,
                          no_resolve=a.no_resolve)
    except (ValueError, KeyError, OSError, RuntimeError) as exc:
        print(f"stop: {exc.args[0]}", file=sys.stderr)
        return 1
    print("\n".join(lines))
    return 0


def test_config(proc, a):
    """The parameter list a process case validates against (name, type, in | out | variable)."""
    data = proc.test_config()
    text = json.dumps(data, indent=2, ensure_ascii=False) + "\n"
    if a.out:
        Path(a.out).write_text(text, encoding="utf-8")
        print(f"wrote {a.out}: {len(data['parameters'])} parameter(s)")
    else:
        print(text, end="")


def inspect(proc, a):
    print(proc.describe())


def validate(proc, a):
    problems = proc.validate()
    print("\n".join(problems) if problems else "ok")
    return 1 if problems else 0


# -- captions ------------------------------------------------------------------ #

def caption(proc, a):
    values = parse_assignments(a.values)
    if not values:
        raise SystemExit('give culture=value pairs, e.g. en-US="Read contact"')
    for culture, value in values.items():
        print(f"{culture}: {proc.set_caption(a.target, value, [culture])} = {value!r}")


def captions(proc, a):
    if a.missing:
        for culture, keys in proc.resources.missing(a.source).items():
            if keys:
                print(f"{culture}: {len(keys)} missing")
                for k in keys:
                    print(f"   {k} = {proc.resources.get(k, a.source)!r}")
        return
    for k, v in sorted(proc.resources.cultures.get(a.source, {}).items()):
        print(f"{k} = {v!r}")


def fill_captions(proc, a):
    n = 0
    for culture, keys in proc.resources.missing(a.source).items():
        for k in keys:
            proc.resources.set(k, proc.resources.get(k, a.source), [culture])
            n += 1
    print(f"copied {n} caption(s) from {a.source}")


# -- elements -------------------------------------------------------------------- #

def element_signal(proc, a, el=None):
    proc.rows_of = Clio(a.env).execute_sql_rows if a.env else None
    direct, el = el is None, el or proc.element(a.name)
    proc.set_signal(el, a.entity, a.on, a.columns.split(",") if a.columns else None, a.filter)
    if direct:  # as `inspect` shows it
        print(f"{el['A2']}: {proc.describe_signal(el)}")


def element_add(proc, a):
    if a.cron and a.kind != "startTimer":
        raise ValueError("--cron is for startTimer only")
    if (a.kind == "foreach" and not a.collection) or (a.collection is not None and a.kind not in ("foreach", "readData")):
        raise ValueError("--kind foreach needs --collection, and --collection is for foreach and readData only")
    proc.rows_of = Clio(a.env).execute_sql_rows if a.env else None
    el = proc.add_element("subProcess" if a.kind == "foreach" else a.kind, a.name, a.caption or "", a.after, a.before)
    if short_type(el) in SIGNAL_KEYS and (a.entity or a.on or a.columns or a.filter):
        element_signal(proc, a, el)
    elif a.entity:
        proc.set_entity(el, a.entity)
    if a.calls:
        proc.set_calls(el, a.calls)
    if a.collection is not None:
        if a.kind == "readData":
            proc.set_read_collection(el, int(a.collection) if a.collection else None)
        else:
            proc.set_foreach(el, a.collection)
    if a.message:
        proc.set_message(el, a.message)
    if a.cron:
        el["PS1"] = a.cron  # the start timer's cron; its type, zone and the rest are the catalogue defaults
    for k, v in parse_assignments(a.set).items():
        proc.set_value(el, k, v, a.expr)


def element_retask(proc, a):
    proc.rows_of = Clio(a.env).execute_sql_rows if a.env else None
    r = proc.retask(proc.element(a.name), a.task)
    print(f"{a.name}: {r['old']} -> {r['new']}; kept {len(r['kept'])} parameter(s)"
          + (f"; removed (not in {r['new']}): {', '.join(r['removed'])}" if r["removed"] else "")
          + (f"; added: {', '.join(r['added'])}" if r["added"] else ""))  # `finish` validates after the save


def element_set(proc, a):
    el = proc.element(a.name)
    columns = {}
    params = {p["A2"] for p in proc.element_params(el)}
    for k, v in parse_assignments(a.values).items():
        if el.get("J6") in RECORD_VALUES and k not in params:
            columns[k] = v
        else:
            proc.set_value(el, k, v, a.expr)
    if columns:
        proc.rows_of = Clio(a.env).execute_sql_rows if a.env else None
        proc.set_record_values(el, columns, a.expr, env=a.env)


def element_filter(proc, a):
    proc.rows_of = Clio(a.env).execute_sql_rows if a.env else None
    proc.set_filter(proc.element(a.name), a.conditions, env=a.env)


def element_count(proc, a):
    el = proc.element(a.name)
    names = {p["A2"] for p in proc.element_params(el)}
    if not {"ResultType", "FunctionType", "ResultCount"} <= names:
        raise ValueError(f"{a.name} is not a Read data task: count needs ResultType, FunctionType and ResultCount")
    proc.set_value(el, "ResultType", 1)
    proc.set_value(el, "FunctionType", 0)
    line = f"{a.name}: ResultType=1 (Function), FunctionType=0 (Count)"
    if a.into:  # an element's output is not mapped in L8 (run: the parameter stayed 0); a formula task carries it over
        if not any(p["A2"] == a.into for p in proc.params):
            proc.add_param(a.into, "Integer")
        out = [f for f in proc.flows() if f.get("CI1") == el["UId"]]
        nxt = next((e["A2"] for e in proc.elements if len(out) == 1 and e["UId"] == out[0]["CI2"]), None)
        proc.add_element("formula", a.name + "Into", "", a.name, nxt)
        proc.set_formula(a.name + "Into", "{Element:" + a.name + ".Parameter:ResultCount}", a.into)
        line += f", formula {a.name}Into: ResultCount -> {a.into}"
    print(line)


def element_buttons(proc, a):
    el = proc.element(a.name)
    if a.action == "remove":
        proc.remove_button(el, a.code)
        print(f"{a.name}: button {a.code} removed")
        return
    if not a.caption:
        raise SystemExit("add needs --caption")
    proc.add_button(el, a.code, a.caption, a.to, a.style)
    print(f"{a.name}: button {a.code}" + (f" -> {a.to}" if a.to else ""))


def script_get(proc, a):
    body = proc.get_script(a.element)
    if a.out:
        Path(a.out).write_text(body, encoding="utf-8")
        print(f"{len(body)} chars -> {a.out}")
    else:
        print(body)


def build() -> CommandLine:
    cli = CommandLine(__doc__, "process")
    c = cli.command
    p = c("new", new, "create a process: one lane, start -> terminate", target=False)
    p.add_argument("package")
    p.add_argument("process")
    p.add_argument("--caption", required=True)
    p.add_argument("--cultures", nargs="*")
    p.add_argument("--project", help="project.json: its environment.platformVersion is the version written")
    p = c("new-version", new_version, "the next version of a process family in <package>: a copy of the latest version", target=False)
    p.add_argument("package")
    p.add_argument("process", help="any version of the family, from the workspace")
    p.add_argument("--activate", action="store_true", help="IsActiveVersion here, cleared on the family's other versions")
    p = c("apply", apply, "apply processes from a dev DSL file", target=False)
    p.add_argument("target_package", metavar="package")
    p.add_argument("file")
    p.add_argument("--dry-run", action="store_true", help="show changes without writing to the package")
    p.add_argument("--no-resolve", action="store_true", help="a column no object has is a note, not a stop (the object is not in the workspace and the site is unreachable)")
    p.add_argument("-e", dest="env", help="resolve entities, record columns or user tasks missing from the workspace")
    p.add_argument("--project", help="project.json: its environment.platformVersion is the version written")
    c("inspect", inspect, "elements, parameters, flows and problems, with decoded names")
    c("validate", validate, "problems only; exit code 1 when there are any")
    p = c("test-config", test_config, "write the process's parameters as a Configuration/processes file of the UI test utility")
    p.add_argument("--out", help="file to write (default: print)")

    p = c("caption", caption, "set a caption: Process | Element | Element.Param | Parameter:Name | a raw key", writes=True)
    p.add_argument("target")
    p.add_argument("values", nargs="+", metavar="culture=value")
    p = c("captions", captions, "list captions of a culture, or those missing in the others")
    p.add_argument("--from", dest="source", default="en-US")
    p.add_argument("--missing", action="store_true")
    p = c("fill-captions", fill_captions, "copy captions missing in a culture from --from", writes=True)
    p.add_argument("--from", dest="source", default="en-US")

    g = cli.group("param", "process parameters")
    p = c("add", lambda proc, a: proc.add_param(a.name, a.type, a.direction, a.caption or "", a.default, a.ref_schema), "add a parameter", True, g)
    p.add_argument("name")
    p.add_argument("--type", required=True, choices=sorted(DVT_OF))
    p.add_argument("--direction", default="Variable", choices=["In", "Out", "Variable"])
    p.add_argument("--caption")
    p.add_argument("--default")
    p.add_argument("--ref-schema", help="Lookup: the reference schema name")
    p = c("rename", lambda proc, a: proc.rename_param(a.old, a.new), "rename a parameter (its captions follow)", True, g)
    p.add_argument("old")
    p.add_argument("new")
    p = c("remove", lambda proc, a: proc.remove_param(a.name), "remove a parameter", True, g)
    p.add_argument("name")

    g = cli.group("element", "process elements")
    p = c("add", element_add, "add an element; --after wires a flow, --before re-points the existing one", True, g)
    p.add_argument("name")
    p.add_argument("--kind", required=True, help=f"{', '.join(list(ELEMENT_KINDS) + list(TASK_ALIASES))}, foreach or userTask:<TaskSchema>")
    p.add_argument("--caption")
    p.add_argument("--after")
    p.add_argument("--before")
    p.add_argument("--entity", help="data elements and record-signal starts: entity schema name (resolved from the workspace) or its UId")
    p.add_argument("--env", help="an entity the workspace does not hold: its name and UId from this site's SysSchema (one select)")
    p.add_argument("--calls", help="sub-process, foreach: the process to call, by name or UId")
    p.add_argument("--collection", nargs="?", const="", help="foreach: the collection it runs over, e.g. {Element:Read.Parameter:ResultCompositeObjectList} "
                   "or {Parameter:X}; readData: read a collection, [N] = the first N records")
    p.add_argument("--message", help="message / signal events: the message name (a start or catch signal then waits for that named signal)")
    p.add_argument("--on", help="record signals: added, modified, deleted - several joined by a comma")
    p.add_argument("--columns", help="record signals, modified: the columns whose change fires it, joined by a comma")
    p.add_argument("--filter", help='record signals: conditions the record must meet, e.g. "UsrAmount > 100; UsrStatus is not null"')
    p.add_argument("--cron", help='startTimer only: the CRON expression, e.g. "0 0 0 * * ? *" (type and time zone UTC are the defaults)')
    p.add_argument("--set", nargs="*", default=[], metavar="Param=value")
    p.add_argument("--expr", action="store_true", help="the --set values are expressions")
    p = c("signal", element_signal, "record signal of a start or catch signal: entity, what fires it, columns, conditions", True, g)
    p.add_argument("name")
    p.add_argument("--entity")
    p.add_argument("--env", help="the entity from this site's SysSchema when the workspace does not hold it")
    p.add_argument("--on")
    p.add_argument("--columns")
    p.add_argument("--filter")
    p = c("retask", element_retask, "a user-task element to another user task schema: parameters and mappings matched by name, values kept", True, g)
    p.add_argument("name")
    p.add_argument("--task", required=True, help="the user task schema: a catalogue name (ReadDataUserTask, an alias), a workspace one, or with --env the site's")
    p.add_argument("--env", help="a user task the workspace does not hold: its parameters from this site's SysSchema")
    p = c("retarget", lambda proc, a: proc.set_calls(proc.element(a.name), a.calls),
          "a sub-process or for-each calls another process: the old copies and mappings go, a for-each gets the new items", True, g)
    p.add_argument("name")
    p.add_argument("--calls", required=True)
    p = c("background", lambda proc, a: proc.set_background(proc.element(a.name), a.state == "on"), "run in background (UseBackgroundMode, IL3)", True, g)
    p.add_argument("name")
    p.add_argument("state", choices=["on", "off"])
    p = c("rename", lambda proc, a: proc.rename_element(a.old, a.new), "rename an element (mappings, labels, captions follow)", True, g)
    p.add_argument("old")
    p.add_argument("new")
    p = c("remove", lambda proc, a: proc.remove_element(a.name), "remove an element with its flows and mappings", True, g)
    p.add_argument("name")
    p = c("set", element_set, "set element parameter values", True, g)
    p.add_argument("name")
    p.add_argument("values", nargs="+", metavar="Param=value")
    p.add_argument("--expr", action="store_true")
    p.add_argument("-e", "--env", help="fetch and cache missing Add / Modify data columns from this site")
    p = c("count", element_count, "Read data: count the records (ResultType 1, FunctionType 0); --into copies ResultCount to a process parameter by a formula task", True, g)
    p.add_argument("name")
    p.add_argument("--into", help="the Integer process parameter that receives ResultCount (created when missing)")
    p = c("buttons", element_buttons, "page tasks: a button with its caption and, with --to, the flow that waits for it; remove takes all three",
          True, g)
    p.add_argument("name")
    p.add_argument("action", choices=["add", "remove"])
    p.add_argument("code", help="the button's name, e.g. SaveButton (PressedButtonCode)")
    p.add_argument("--caption", help="add: the text in every culture of the process")
    p.add_argument("--to", help="add: the element the button leads to (a flow from the task, made conditional)")
    p.add_argument("--style", help="add, auto-generated page: default, primary, ...")
    p = c("values", lambda proc, a: proc.set_record_values(proc.element(a.name), parse_assignments(a.values), a.expr),
          "Add / Modify data: column values (constants typed by the column, or {Parameter:X} expressions)", True, g)
    p.add_argument("name")
    p.add_argument("values", nargs="+", metavar="Column=value")
    p.add_argument("--expr", action="store_true", help="every value is an expression")
    p = c("map", lambda proc, a: proc.map_params(proc.element(a.name), parse_assignments(a.values), a.expr),
          "sub-process: values for the called process's parameters", True, g)
    p.add_argument("name")
    p.add_argument("values", nargs="+", metavar="Param=value")
    p.add_argument("--expr", action="store_true", help="every value is an expression")
    p = c("filter", element_filter,
          "Read / Modify / Delete data: which records (the record filter grammar of the README; a {Parameter:X} right side is a meta path)", True, g)
    p.add_argument("name")
    p.add_argument("conditions", help='e.g. "UsrState in (Open, Paid) and (UsrAmount > 100 or UsrClient.UsrRegion = {Parameter:Region})"; "" = every record')
    p.add_argument("-e", "--env", help="the columns of an object a path or exists names that neither the workspace nor the base cache holds: fetched and cached")
    p = c("formula", lambda proc, a: proc.set_formula(a.name, a.expression, a.result), "formula task: expression -> process parameter", True, g)
    p.add_argument("name")
    p.add_argument("expression")
    p.add_argument("--result", required=True, help="the process parameter that receives the value")

    p = cli.command("find", find, "the decoded text of every process (scripts, flow conditions, filters with lookup captions, values)", target=False)
    p.add_argument("path")
    p.add_argument("pattern")
    p.add_argument("--limit", type=int, default=20)
    p.add_argument("--offset", type=int, default=0)
    p.add_argument("--captions", action="store_true", help="match lookup captions too: reads every data binding of the workspace first")

    g = cli.group("flow", "sequence and conditional flows")
    p = c("add", lambda proc, a: proc.add_flow(a.src, a.dst, a.condition, a.name, a.caption), "add a flow", True, g)
    p.add_argument("src")
    p.add_argument("dst")
    p.add_argument("--condition")
    p.add_argument("--name")
    p.add_argument("--caption")
    p = c("remove", lambda proc, a: proc.remove_element(a.name), "remove a flow", True, g)
    p.add_argument("name")
    p = c("condition", lambda proc, a: proc.set_condition(a.name, a.condition), "set a condition (a plain flow becomes conditional)", True, g)
    p.add_argument("name")
    p.add_argument("condition")

    g = cli.group("script", "script task bodies")
    p = c("get", script_get, "print or save the C# body", under=g)
    p.add_argument("element")
    p.add_argument("--out")
    p = c("set", lambda proc, a: proc.set_script(a.element, Path(a.file).read_text(encoding="utf-8")), "replace the C# body from a file", True, g)
    p.add_argument("element")
    p.add_argument("--file", required=True)
    return cli


def find(_, a):
    """Streams the hits process by process and stops after offset + limit (+1 to know there is more). The decoded text is matched
    with lookup Ids as they are: the workspace's bindings (thousands of files in a big package: 230 of 273 s on a cold disk,
    S48-T13) are read only to caption the printed hits that hold an Id. `--captions` matches the captions too (reads them first)."""
    from creatio_schemas.describe.index import packages_of
    from creatio_schemas.describe.writes import _WORKSPACES, _processes, _regex, find_in_processes, process_units
    from creatio_schemas.files import GUID_RE
    if a.captions:
        print(find_in_processes(a.path, a.pattern, a.limit, a.offset))
        return
    if not a.pattern.strip() or a.limit < 0 or a.offset < 0:
        raise ValueError("give the text or regex to look for, and a non-negative --limit / --offset")
    rx, seen = _regex(a.pattern), 0
    for package in packages_of(a.path):
        names = _processes(package)
        workspace = _WORKSPACES[str(package.parent)]
        without_captions = copy(workspace)
        without_captions._rows = {}
        for name in names:
            try:
                ps = ProcessSchema(package, name)
                ps._workspace = without_captions
                hits = [(e, k, w, x) for e, k, w, x in process_units(ps) if rx.search(x) or rx.search(e)]
            except Exception as exc:  # one unreadable process costs its own line
                hits = [] if not rx.search(name) else [("(unreadable)", "", "", str(exc))]
            for element, kind, where, text in hits:
                seen += 1
                if seen <= a.offset:
                    continue
                if a.limit and seen > a.offset + a.limit:
                    print(f"  ... more; next: --offset {a.offset + a.limit}")
                    return
                if GUID_RE.search(text):
                    rows = workspace.lookup_captions()
                    text = GUID_RE.sub(lambda m: f"{rows[m.group(0).lower()]} ({m.group(0)})" if m.group(0).lower() in rows else m.group(0), text)
                print(f"{package.name} / {name} / {element} [{kind}] / {where}: {text[:200]}", flush=True)
    if not seen:
        print(f"no process text matches /{a.pattern}/")
    elif seen <= a.offset:
        print(f"  (offset {a.offset} is past the end: {seen} hits)")


def main(argv: list[str]) -> int:
    return build().run(argv, lambda a: None if a.command in ("new", "new-version", "find", "apply") else ProcessSchema(Path(a.package), a.process))


if __name__ == "__main__":
    for _stream in (sys.stdout, sys.stderr):  # S33-T09: a Cyrillic caption must not need PYTHONIOENCODING
        if hasattr(_stream, "reconfigure"):
            _stream.reconfigure(encoding="utf-8")
    raise SystemExit(main(sys.argv[1:]))
