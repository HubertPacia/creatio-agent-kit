"""One compact read of a package before a plan (S54-T08): the package, its objects, processes and pages, the platform facts
that apply and the next calls - the chain describe package / schema / find / uses / recipe pre-joined into one answer."""

from __future__ import annotations

import json
from collections import Counter
from pathlib import Path

from .. import facts
from ..process.catalog import USER_TASK_BY_UID, short_type
from ..process.schema import ProcessSchema
from ..push import script_processes
from .architecture import Config
from .core import DEFAULT_LIMIT
from .index import PackageIndex
from .merge import OBJECT, _descriptor, _graph, _local

MAX_FACTS = 10
STARTS = {"ProcessSchemaStartTimerEvent": "timer", "ProcessSchemaStartSignalEvent": "signal"}


def _flat(tool: str, args: str) -> str:
    return f"{tool}({args})"


def _level(project: Path | None, data: dict, name: str) -> str:
    config = (data.get("paths") or {}).get("architecture")
    if not config:
        return "no architecture config"
    path = Path(config) if Path(config).is_absolute() else project.resolve().parent / config
    level = Config.load(path).level_of.get(name)
    return f"level {level} ({path.name})" if level else f"no level in {path.name}"


def _process(package: Path, name: str, scripts: set[str]) -> str:
    nodes = ProcessSchema(package, name).nodes()
    starts = sorted({STARTS[short_type(e)] for e in nodes if short_type(e) in STARTS}) or ["none"]
    marks = ["script (push compiles it)"] if name in scripts else []
    # shortcut: a user task outside the stock catalogue counts as custom; name it by the workspace's user-task schemas when asked
    if any(short_type(e) == "ProcessSchemaUserTask" and e.get("J6") not in USER_TASK_BY_UID for e in nodes):
        marks.append("custom user task")
    return f"  {name}  start {', '.join(starts)}" + "".join(f"; {m}" for m in marks)


def _facts(kinds: set[str], names: set[str], version: str) -> list[dict]:
    """The ledger records of the package's kinds and the project's version (a record with no version holds for every one)."""
    out = [r for r in facts.load() if kinds & set(r["kinds"])
           and (not version or not r["scope"]["platform"] or any(version == v or version.startswith(v + ".") for v in r["scope"]["platform"]))]
    return sorted(out, key=lambda r: (not names & set(r["objects"]), r.get("severity") != "hard", r["status"] != "verified"))[:MAX_FACTS]


def brief(package: Path | str, project: Path | str | None = None, limit: int = DEFAULT_LIMIT, detail: bool = False, call=_flat) -> str:
    """The package line, `schemas:` counts, `objects:`, `processes:`, `pages:`, `facts`, `next:`. `limit` counts the object,
    process and page items (0 = all); `detail` adds each object's own columns; `call(tool, args)` names a tool for `next:`."""
    package = Path(package)
    if not (package / "descriptor.json").is_file():
        raise FileNotFoundError(f"{package} is not a package folder (no descriptor.json)")
    project = Path(project) if project else None
    data = json.loads(project.read_text(encoding="utf-8-sig")) if project else {}
    version = str((data.get("environment") or {}).get("platformVersion") or "")
    desc = _descriptor(package / "descriptor.json")
    name = desc.get("Name") or package.name
    folders, _, _ = _graph(package.parent)
    inside = [d["Name"] for d in desc.get("DependsOn") or [] if d["Name"] in folders and d["Name"] != name]
    idx = PackageIndex(package)
    idx.refresh()
    entries = {n: e for n, e in idx.schemas.items() if "error" not in e}
    counts = Counter(e["kind"] for e in entries.values()) + Counter(data=len(idx.data.get("data", {})))
    lines = [f"{name}  {'assembly' if desc.get('Type') == 1 else 'plain'} package, {_level(project, data, name)}, depends on "
             + (", ".join(inside) if inside else "nothing in the workspace"),
             f"schemas: {sum(counts.values())} - " + ", ".join(f"{k} {n}" for k, n in counts.most_common())]

    items: list[tuple[str, list[str]]] = []
    replaced = []
    for n, e in entries.items():
        if e["kind"] != "object":
            continue
        own = list(e.get("columns") or {})
        lookups = sorted(d["name"] for d in e.get("deps", []) if d["via"] == "lookup" and set(d.get("detail") or ()) & set(own))
        replacing = "replacing" in e["summary"]
        others = [p for p in _local(folders, n, OBJECT) if p != name]
        text = f"  {n}  {'replacing' if replacing else 'parent ' + str(e['parent'])}, {len(own)} own columns"
        text += f", lookups {', '.join(lookups)}" if lookups else ""
        if others:
            replaced.append(n)
            text += f"; {'also' if replacing else 'replaced'} in {len(others)} package(s): {', '.join(others)}"
        items.append(("objects:", [text] + ([f"    columns: {', '.join(own)}"] if detail and own else [])))
    scripts = set(script_processes(package))
    items += [("processes:", [_process(package, n, scripts)]) for n, e in entries.items() if e["kind"] == "process"]
    for n, e in entries.items():
        if e["kind"] in ("page", "classic"):
            rules = [r for r, x in entries.items() if x["kind"] == "rules" and x["parent"] in (n, e["parent"])]
            items.append(("pages:", [f"  {n}  {'Freedom' if e['kind'] == 'page' else 'Classic'}, object {e['parent']}"
                                     + (f", rules {', '.join(rules)}" if rules else "")]))
    shown = items[:limit] if limit else items
    section = ""
    for head, block in shown:
        if head != section:
            lines.append(head)
            section = head
        lines += block

    objects = {n for n, e in entries.items() if e["kind"] == "object"} | {str(e["parent"]) for e in entries.values() if e["parent"]}
    found = _facts(set(counts), objects, version)
    lines.append(f"facts ({version or 'any version'}; {', '.join(sorted(counts))}):")
    lines += [f"  {r['id']} [{r['status']}] {r['statement'].splitlines()[0]}" for r in found] or ["  none"]

    first = next((n for n, e in entries.items() if e["kind"] == "object"), next(iter(entries), "<Schema>"))
    lines += ["next:", f'  {call("describe_schema", json.dumps(package.as_posix()) + ", " + json.dumps(first))} - a schema\'s body',
              f'  {call("get_recipe", json.dumps(found[0]["id"] if found else "<fact id>"))} - a fact\'s whole record',
              f'  {call("schema_layers", json.dumps(project.as_posix() if project else "<env>") + ", " + json.dumps(replaced[0] if replaced else first))}'
              " - the site's copies before a replacing layer"]
    if len(shown) < len(items):
        lines.append(f"showing {len(shown)} of {len(items)} schemas; next: "
                     + call("describe_brief", json.dumps(package.as_posix()) + (f", project={json.dumps(project.as_posix())}" if project else "") + ", limit=0"))
    return "\n".join(lines)
