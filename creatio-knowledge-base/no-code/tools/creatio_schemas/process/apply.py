"""Apply business processes from a dev DSL file."""

from __future__ import annotations

import json
import re
import shutil
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory

from ..clio import Clio
from ..describe.columns_resolve import ColumnStop
from ..describe.lint import TASK_KEY, TASK_KEY_FORMS
from ..files import DVT_OF
from ..platform_version import stamp
from ..toon import cells, flags, read_file
from ..workspace import Workspace
from .catalog import DIRECTION_OF, ELEMENT_KINDS, TASK_ALIASES, USER_TASKS, new_param, short_type
from .schema import SIGNAL_KEYS, ProcessSchema

KINDS = {
    "start": "start", "signal": "startSignal", "timer": "startTimer", "read": "readData",
    "add": "addData", "modify": "changeData", "delete": "deleteData", "formula": "formula",
    "if": "exclusiveGateway", "task": "readData", "sub": "subProcess", "foreach": "subProcess", "script": "script", "end": "terminate",
    "parallel": "parallelGateway", "inclusive": "inclusiveGateway", "wait": "catchSignal", "finish": "end",
    "throw": "throwSignal",
}
UNSUPPORTED = {
    "onevent": "event sub-process: not in the toolkit: add an Event sub-process in the process designer",
    "email": "not in the toolkit: add a Send email task in the process designer",
    "webservice": "not in the toolkit: add a Call web service task in the process designer",
    "lane": "not in the toolkit: add a lane in the process designer",
}
DATA = {"read", "add", "modify", "delete"}
STARTS = {"start", "signal", "timer"}
ENDS = {"end", "finish"}
TABLES = {"filter", "map", "values"}
PARTS = re.compile(r"""(?:\"(?:\\.|[^\"\\])*\"|'(?:\\.|[^'\\])*'|[^;\"'])+""")


def _params(text: str) -> dict[str, str]:
    values = {}
    while text:
        match = PARTS.match(text)
        if not match:
            raise ValueError("Params needs key=value assignments separated by semicolons")
        name, sep, value = map(str.strip, match[0].partition("="))
        if not name or not sep or name in values:
            raise ValueError(f"invalid or repeated Params key {name!r}")
        if name != "expr" and value.startswith(("'", '"')) and value.endswith(value[0]):  # a formula's quotes are C#
            value = value[1:-1]
        values[name] = value
        text = text[match.end() + 1:]
    return values


def _sub_params(rows: list) -> dict[str, str]:
    """An element's indented rows as Params: `name,value...`; `filter`, `map`, `values` with no value open a table."""
    values = {}
    for row in rows:
        name, *rest = row
        if row.sub and (rest or name not in TABLES):
            raise ValueError(f"rows under {name!r}: only filter, map and values with no value cell open a table")
        if name in TABLES and not rest:
            if not row.sub:
                raise ValueError(f"{name}: a table needs rows indented under it")
            if any(r.sub for r in row.sub):
                raise ValueError(f"{name}: a table row has rows under it")
            if name == "filter":
                if any(not 2 <= len(r) <= 3 for r in row.sub):
                    raise ValueError("filter rows are Column,Op,Value")
                pairs = [("filter", " and ".join(" ".join(c for c in r if c) for r in row.sub))]
            else:
                if any(len(r) != 2 for r in row.sub):
                    raise ValueError(f"{name} rows are {'Param' if name == 'map' else 'Column'},Value")
                pairs = [tuple(r) for r in row.sub]
        else:
            pairs = [(name, ",".join(rest))]  # `collection,` is an empty value: read all
        for key, value in pairs:
            if not key or key in values:
                raise ValueError(f"invalid or repeated parameter {key!r}")
            values[key] = value
    return values


def _flows(text: str, kind: str) -> list[tuple[str, str]]:
    if not text:
        if kind not in ENDS:
            raise ValueError("missing Next")
        return []
    branches = [piece.strip() for piece in re.split(r"\s+\|\s+", text)]
    result = []
    for index, branch in enumerate(branches):
        target, sep, condition = map(str.strip, branch.partition("?"))
        if kind == "parallel" and sep:
            raise ValueError("parallel Next accepts only unconditional targets")
        if not target or (kind != "parallel" and bool(sep) != (index < len(branches) - 1)) or (sep and not condition):
            raise ValueError("Next requires a target or conditional targets followed by a default")
        if any(target == name for name, _ in result):
            raise ValueError(f"repeated Next target {target!r}")
        masked = re.sub(r'\{[^}]*\}|"(?:\\.|[^"\\])*"', " ", condition)
        if re.search(r"(?<![=!<>])=(?!=)", masked):
            raise ValueError(f"Next condition {condition!r}: '=' assigns in C# - write '=='")
        word = re.search(r"\b(and|or|not)\b", masked, re.IGNORECASE)
        if word:
            operator = {"and": "&&", "or": "||", "not": "!"}[word[0].lower()]
            raise ValueError(f"Next condition {condition!r}: {word[0]!r} is not a C# operator - write {operator!r}")
        result.append((target, condition))
    return result


def _filter_content(text: str) -> dict:
    """Compare filter groups without the generated IDs: the keys of items and groups at every depth, an `in` item's Id."""
    def strip(node):
        if isinstance(node, list):
            return [strip(x) for x in node]
        if not isinstance(node, dict):
            return node
        return {k: [strip(x) for x in v.values()] if k == "items" else strip(v) for k, v in node.items()
                if k != "key" and not (k == "Id" and "value" in node)}

    outer = json.loads(text)
    for name in ("serializedFilterEditData", "dataSourceFilters"):
        outer[name] = strip(json.loads(outer[name]))
    return outer


def _keep_filter(before: dict, after: dict, key: str) -> None:
    old, new = before.get(key), after.get(key)
    if old == new or not old or not new:
        return
    try:
        if _filter_content(old) == _filter_content(new):
            after[key] = old
    except (ValueError, KeyError, TypeError, AttributeError):
        pass  # an older filter encoding is replaced by the toolkit's current encoding


def _configure(proc: ProcessSchema, el: dict, kind: str, values: dict, path: Path, package: Path, env: str | None,
               resolve: bool = True) -> None:
    name = el["A2"]
    before = deepcopy(el)
    if kind == "wait" and "timer" in values:
        proc.set_value(el, "StartOffset", values.pop("timer"))
    elif kind == "throw" or (kind == "wait" and "signal" in values):
        proc.set_message(el, values.pop("signal"))
    elif kind in {"signal", "wait"}:
        keys = SIGNAL_KEYS[short_type(el)]
        columns = values.pop("columns", None)
        proc.set_signal(el, values.pop("entity", None), values.pop("on", None),
                        [column.strip() for column in columns.split(",") if column.strip()] if columns is not None else None,
                        values.pop("filter", None), resolve)
        _keep_filter(before, el, keys["filter"])
    elif kind == "timer":
        el["PS1"] = values.pop("cron")
    elif kind in DATA:
        values.pop("entity", None)
        if kind == "read" and "collection" in values:
            count = values.pop("collection")
            proc.set_read_collection(el, int(count) if count else None)
        if kind != "add" and "filter" in values:
            param = proc.element_param(el, "DataSourceFilters")
            old_source = (param.get("L8") or {}).copy()
            proc.set_filter(el, values.pop("filter"), env=env, resolve=resolve)
            source = param["L8"].copy()
            _keep_filter(old_source, source, "GS2")
            proc._set_source(param, source)
        if kind in {"add", "modify"} and values:
            proc.set_record_values(el, values, package=package, env=env)
            values.clear()
    elif kind == "formula":
        proc.set_formula(name, values.pop("expr"), values.pop("result"))
    elif kind == "task":
        values.pop("task", None)
        for key in list(values):
            if any(p["A2"] == key for p in proc.element_params(el)):
                proc.set_value(el, key, values.pop(key))
    elif kind in ("sub", "foreach"):
        values.pop("calls", None)
        values.pop("collection", None)
        called = proc.called_process(el)
        if values.keys() <= {p["A2"] for p in called.params}:
            proc.map_params(el, values)
            values.clear()
    elif kind == "script":
        proc.set_script(name, (path.parent / values.pop("file")).read_text(encoding="utf-8-sig"))
    if values:
        raise ValueError(f"unknown Params key {next(iter(values))!r} for {kind}")


def _same_kind(el: dict, kind: str, command: str) -> bool:
    actual = short_type(el)
    if kind in DATA:
        return actual == "ProcessSchemaUserTask" and el.get("J6") == USER_TASKS[TASK_ALIASES[command]]["uid"]
    if kind == "task":
        return actual == "ProcessSchemaUserTask" and not any(_same_kind(el, k, KINDS[k]) for k in DATA)
    if kind in ("sub", "foreach"):
        return actual == "ProcessSchemaSubProcess" and ("BP6" in el) == (kind == "foreach")
    return actual == ELEMENT_KINDS[command].cls


def _prepare(proc: ProcessSchema, rows: list[list[str]], fresh: bool) -> tuple[list[str], list[tuple], list[tuple]]:
    lines, elements, defaults, stops = [], [], [], []
    names, parameters = set(), set()
    for number, row in enumerate(rows, 2):
        try:
            code, kind, caption, nxt, raw = cells(row, 5)
            if code == "param":
                type_name = next((t for t in DVT_OF if t.lower() == caption.lower()), caption)
                direction = next((d for d in DIRECTION_OF if d.lower() == nxt.lower()), nxt or "Variable")
                old = next((p for p in proc.params if p["A2"] == kind), None)
                if not kind or kind in parameters:
                    raise ValueError("parameter name is required and must be unique")
                parameters.add(kind)
                if old is None:
                    old = proc.add_param(kind, type_name, direction)
                    change = "+"
                else:
                    built = new_param(proc.uid, proc.package_uid, kind, type_name, direction)
                    change = "="
                    for key in ("L1", "L12"):
                        if old.get(key, 0 if key == "L12" else None) != built.get(key, 0 if key == "L12" else None):
                            change = "~"
                            if key in built:
                                old[key] = built[key]
                            else:
                                old.pop(key, None)
                if raw and proc.expressions.has_names(raw):  # a reference may name an element of a later row
                    defaults.append((old, raw, change))
                    continue
                before = (deepcopy(old.get("L8")), proc.resources.get(f"Parameters.{kind}.Value"))
                proc.set_param_default(old, raw or None)
                if change == "=" and (old.get("L8"), proc.resources.get(f"Parameters.{kind}.Value")) != before:
                    change = "~"
                lines.append(f"{change} param {kind}")
                continue
            if not code or code in names:
                raise ValueError("element code is required and must be unique")
            if kind in UNSUPPORTED:
                raise ValueError(UNSUPPORTED[kind])
            if kind not in KINDS:
                raise ValueError(f"unknown kind {kind!r}")
            if kind in ENDS and not caption:
                caption = "End"
            if row.sub and raw:
                raise ValueError(f"element {code}: parameters twice")
            values = _sub_params(row.sub) if row.sub else _params(raw)
            if kind == "wait":
                modes = values.keys() & {"signal", "timer", "entity"}
                if len(modes) != 1 or not values[next(iter(modes))]:
                    raise ValueError("wait requires exactly one of signal=<Message>, timer=<StartOffset>, or entity=<Object>")
            elif kind == "throw" and not values.get("signal"):
                raise ValueError("throw requires signal=<Message>")
            names.add(code)
            elements.append((number, code, kind, caption, _flows(nxt, kind), values))
        except ValueError as exc:
            stops.append(f"row {number} {row[0]!r}: {exc}")
    targets = names if fresh else names | {el["A2"] for el in proc.nodes()}
    starts = {(kind, values.get("entity")) for _, _, kind, _, _, values in elements if kind in STARTS}
    for number, code, kind, _, flows, values in elements:
        if kind == "wait" and "entity" in values:
            entity = values["entity"]
            if starts != {("signal", entity)}:
                stops.append(f"{code}: a record-change wait needs the record the process was started with - "
                             f"start the process by a signal on {entity}, or wait on a signal (wait signal=)")
        for target, _ in flows:
            if target not in targets:
                stops.append(f"row {number} {code!r}: unknown Next target {target!r}")
    if fresh and not stops:
        kinds = {row[2] for row in elements}
        if not kinds & STARTS or not kinds & ENDS:
            stops.append("a new process needs a start and an end")
    if stops:
        raise ValueError("\nstop: ".join(stops))
    return lines, elements, defaults


def _failed(exc: Exception, number: int, code: str, stops: list[str], lines: list[str], no_resolve: bool) -> None:
    """Collect a row's stop; with --no-resolve a column stop is a note, not a stop."""
    if no_resolve and isinstance(exc, ColumnStop):
        lines.append(f"note columns not checked: row {number} {code!r}")
    else:
        stops.append(f"row {number} {code!r}: {exc.args[0]}")


def _update(proc: ProcessSchema, elements: list[tuple], fresh: bool, path: Path, package: Path, env: str | None,
            defaults: list[tuple] = (), no_resolve: bool = False) -> list[str]:
    existing = {el["A2"]: el for el in proc.nodes()}
    if fresh:
        # The generated sequence is only a template. Placement must not create implicit flows.
        proc.remove_element(proc.flows()[0]["A2"])
        for kind, name, alternatives in (("start", "StartEvent1", STARTS), ("end", "TerminateEvent1", ENDS)):
            base = existing.pop(name)
            row = next(r for r in elements if r[2] in alternatives)
            code = row[1]
            if row[2] == kind:
                if code != name:
                    proc.rename_element(name, code)
                existing[code] = base
            else:
                proc.remove_element(name)
    seen, added, lines, before = set(), set(), [], {}
    stops, failed = [], set()  # every stop of the block is collected; a failed element is skipped by the later passes
    prev = None
    for number, code, kind, caption, _, values in elements:
        seen.add(code)
        try:
            command = "catchTimer" if kind == "wait" and "timer" in values else KINDS[kind]
            el = existing.get(code)
            if el is not None and not _same_kind(el, kind, command):
                raise ValueError(f"existing element has a different kind than {kind!r}")
            if el is None:
                if kind == "task" and "task" not in values:
                    raise ValueError("task requires a task Params key")
                el = proc.add_element(command, code, caption)
                added.add(code)
            if fresh or code in added:
                el["BL3"] = proc._position_after(prev) if prev is not None else "50;184"
            before[code] = deepcopy(el)
            prev = el
        except (KeyError, ValueError) as exc:
            failed.add(code)
            _failed(exc, number, code, stops, lines, no_resolve)
    # Set entity/task first so formulas and filters can reference later elements.
    for number, code, kind, _, _, values in elements:
        if code in failed:
            continue
        el = proc.element(code)
        try:
            _target(proc, el, kind, values)
            if kind == "signal":
                _configure(proc, el, kind, dict(values), path, package, env, not no_resolve)
        except (KeyError, ValueError) as exc:
            failed.add(code)
            _failed(exc, number, code, stops, lines, no_resolve)
    if fresh and not failed:
        proc.elements[:] = [proc.element(row[1]) for row in elements]
    for number, code, kind, caption, flows, values in elements:
        if code in failed:
            continue
        try:
            el = proc.element(code)
            old_caption = proc.resources.get(proc.caption_key(code))
            if caption and caption != old_caption:
                proc.set_caption(code, caption, ["en-US"])
            if no_resolve and values.get("filter"):
                lines.append(f"note lookup names in the filter not resolved: {code!r}")
            if kind != "signal":
                _configure(proc, el, kind, dict(values), path, package, env, not no_resolve)
            change = "+" if fresh or code in added else "~" if before[code] != el or (caption and caption != old_caption) else "="
            label = f"{code} ({caption})" if kind in ENDS else code
            lines.append(f"{change} element {label}")
            destinations = {proc.element(target)["UId"] for target, _ in flows}
            for flow in proc.flows():
                if flow["CI1"] == el["UId"] and flow["CI2"] not in destinations:
                    lines.append(f"~ flow {flow['A2']} removed from {code}")
                    proc.remove_element(flow["A2"])
            for target, condition in flows:
                lines.append(_flow(proc, el, target, condition))
        except (KeyError, ValueError, OSError) as exc:
            _failed(exc, number, code, stops, lines, no_resolve)
    for param, raw, change in defaults:  # reference defaults, now that every element of the file exists
        before = deepcopy(param.get("L8"))
        try:
            proc.set_param_default(param, raw)
        except (KeyError, ValueError) as exc:
            stops.append(f"param {param['A2']}: {exc.args[0]}")
            continue
        lines.append(f"{'~' if change == '=' and param['L8'] != before else change} param {param['A2']}")
    if stops:
        raise ValueError("\nstop: ".join(stops))
    lines.extend(f"note element {code} not in the file" for code in existing if code not in seen)
    return lines


def _target(proc: ProcessSchema, el: dict, kind: str, values: dict) -> None:
    """Resolve element references before configuring expressions that can use them."""
    if kind in DATA and "entity" in values:
        entity = values["entity"]
        uid, _ = proc._entity(entity, record=kind in {"add", "modify"})
        params = {p["A2"]: p for p in proc.element_params(el)}
        current = (params.get("ResultEntity") or {}).get("L9") or next(
            ((params[k].get("L8") or {}).get("GS2") for k in ("EntitySchemaId", "EntitySchemaUId") if k in params), None)
        if current != uid:
            proc.set_entity(el, entity)
    elif kind == "task" and "task" in values:
        task = values["task"]
        spec = proc._task_spec(task)[1]
        if el["J6"] != spec["uid"]:
            proc.retask(el, task)
        elif spec.get("interactive"):
            el.pop("IL3", None)
            el["BO2"] = True
    elif kind == "sub" and "calls" in values:
        previous = el.get("CK4")
        proc.set_calls(el, values["calls"])
        if previous and previous != el["CK4"]:
            old_ids = {p["UId"] for p in el["BP2"]}
            proc.mappings[:] = [m for m in proc.mappings if m.get("GT3") not in old_ids]
            el["BP2"].clear()
    elif kind == "foreach":
        if not values.get("calls") or not values.get("collection"):
            raise ValueError("foreach requires the calls and collection Params keys")
        proc.set_calls(el, values["calls"])  # re-pointed: the new callee's items, unmapped
        proc.set_foreach(el, values["collection"])


def _flow(proc: ProcessSchema, el: dict, target: str, condition: str) -> str:
    dst = proc.element(target)["UId"]
    flow = next((f for f in proc.flows() if f["CI1"] == el["UId"] and f["CI2"] == dst), None)
    if flow is None:
        flow = proc.add_flow(el["A2"], target, condition)
        change = "+"
    elif (proc.expressions.encode(condition) if condition else "null") == (flow.get("CI3") or "null"):
        change = "="
    elif condition:
        proc.set_condition(flow["A2"], condition)
        change = "~"
    else:
        plain = proc.add_flow(el["A2"], target, name=flow["A2"])
        proc.own_list("BK4").remove(plain)
        for key in ("BL1", "BL7", "CI3", "CI4", "GV2", "GV3"):
            flow.pop(key, None)
            if key in plain:
                flow[key] = plain[key]
        change = "~"
    if short_type(el) == "ProcessSchemaParallelGateway" and "CI4" in flow:
        del flow["CI4"]  # parallel branches use ordinary sequence flows
        if change == "=":
            change = "~"
    return f"{change} flow {el['A2']} -> {target}"


def apply_file(package: Path, path: Path, *, dry_run: bool, env: str | None, project: str | Path | None = None,
               no_resolve: bool = False) -> list[str]:
    """Build and validate every block before writing to the target package; every stop of the file is collected and raised at once."""
    package, path = Path(package).resolve(), Path(path).resolve()
    blocks = read_file(path)
    if not blocks:
        raise ValueError("expected at least one process block")
    lines, pending, seen, stops = [], [], set(), []
    with TemporaryDirectory() as tmp:
        staged = Path(tmp) / package.name
        staged.mkdir()
        shutil.copyfile(package / "descriptor.json", staged / "descriptor.json")
        for head, *rows in blocks:
            try:
                code, caption, comment, letters = cells(head, 4)
                flags(letters, {})
                if not re.fullmatch(r"[A-Za-z_]\w*", code) or not caption or code.lower() in seen:
                    raise ValueError("process code must be a unique identifier and caption is required")
                if not TASK_KEY.match(comment):
                    raise ValueError(f"process comment must start with a task key ({TASK_KEY_FORMS})")
            except ValueError as exc:
                raise ValueError(f"row 1 {head[0]!r}: {exc}") from exc
            seen.add(code.lower())
            schema_dir = Path("Schemas") / code
            resources_dir = Path("Resources") / f"{code}.{ProcessSchema.RESOURCE_SUFFIX}"
            fresh = not (package / schema_dir).exists()
            if fresh:
                proc = ProcessSchema.create(staged, code, caption, **stamp(None, project))
            else:
                shutil.copytree(package / schema_dir, staged / schema_dir)
                if (package / resources_dir).is_dir():
                    shutil.copytree(package / resources_dir, staged / resources_dir)
                proc = ProcessSchema(staged, code)
                if proc.descriptor.data.get("ManagerName") != "ProcessSchemaManager":
                    raise ValueError(f"{code}: the existing schema is not a process")
            change = "+" if fresh else "~" if (
                proc.resources.get("Caption") != caption or proc.resources.get("Description") != comment) else "="
            if change != "=":
                proc.resources.set("Caption", caption, ["en-US"])
                proc.resources.set("Description", comment, ["en-US"])
                proc.descriptor.set("Caption", caption)
            try:
                block_lines, elements, defaults = _prepare(proc, rows, fresh)
            except ValueError as exc:
                stops.append(str(exc))
                continue
            proc.save()  # A sub-process in another block can now resolve this process and its parameters.
            pending.append((proc, fresh, [f"{change} process {code}", *block_lines], (elements, defaults), schema_dir))

        if stops:
            raise ValueError("\nstop: ".join(stops))
        workspace = Workspace(package)
        staged_schemas = Workspace(staged).schemas
        workspace.schemas = staged_schemas + [hit for hit in workspace.schemas
                                              if hit["dir"].parent.parent != package or hit["name"].lower() not in seen]
        rows_of = Clio(env).execute_sql_rows if env else None
        writes = []
        for proc, fresh, block_lines, elements, schema_dir in pending:
            proc._workspace = workspace
            proc.rows_of = rows_of
            elements, defaults = elements
            try:
                block_lines.extend(_update(proc, elements, fresh, path, package, env, defaults, no_resolve))
            except ValueError as exc:
                stops.append(str(exc))
                continue
            errors = proc.errors()
            if errors:
                stops.append(f"{proc.name}: " + "\nstop: ".join(errors))
                continue
            lines.extend(block_lines)
            if not dry_run and any(line.startswith(("+ ", "~ ")) for line in block_lines):
                proc.save()
                writes.extend(proc.files())
                if fresh:
                    writes.append(staged / schema_dir / "properties.json")
        if stops:
            raise ValueError("\nstop: ".join(stops))
        for source in writes:
            dest = package / source.relative_to(staged)
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(source, dest)
    return lines
