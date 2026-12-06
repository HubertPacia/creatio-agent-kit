"""The layers of one schema across a workspace, in the order the platform applies them (S24: the layer merge).

`layers_in_order(workspace, schema, env=None)` is the one place that order comes from; the merge plan (T03) and the
object snapshot (T02) both read it.

- With `env`: the site's order (`schema_layers`: every SysSchema copy of the name, applied first to last). A copy
  on the site only (the vendor base, a package not in the workspace) has no folder. A workspace copy the site
  does not have yet comes after them, in dependency order, with `source = "workspace"`.
- Without `env`: the workspace's copies only (a vendor base is not on disk). The own (not replacing) copy first,
  then the replacing ones so that a package comes after every package it depends on, directly or through other
  packages of the workspace (descriptor.json `DependsOn`). Two layers with no dependency path either way are
  siblings: the platform's order between them is not known from the files, so they are ordered by dependency depth, then package name, and
  each names the other in `siblings`.

`merge_plan(workspace, schemas=None, env=None)` (T03) is what collapsing those layers into one would do, from the
describe layer's own answers (an object's added columns, a client schema's diff and methods, a page's viewConfigDiff
and handlers): the target package, what each layer adds, the conflicts that stop a merge, the dependencies the
target must take over. It opens the layer files and writes nothing either.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path

from ..files import read_text
from ..text import mask
from .core import DEFAULT_LIMIT, cut
from .index import packages_of
from .layers import _runtime_order, schema_layers


@dataclass(frozen=True)
class Layer:
    package: str
    folder: Path | None  # <package>/Schemas/<schema>; None when the copy is on the site only
    replacing: bool
    uid: str = ""  # the schema UId from the local descriptor ("" for a site-only copy)
    manager: str = ""
    source: str = "workspace"  # "site": the position is the site's; "workspace": derived from DependsOn
    siblings: tuple[str, ...] = ()  # packages of the layers whose order against this one is guessed


def _descriptor(path: Path) -> dict:
    return json.loads(read_text(path)[0].lstrip("﻿"))["Descriptor"]


def _workspace(workspace: Path | str) -> tuple[dict[str, Path], dict[str, set[str]]]:
    """{package name: folder}, {package name: every package it depends on, transitively, as far as the workspace knows}."""
    folders, reach, _ = _graph(workspace)
    return folders, reach


def _graph(workspace: Path | str) -> tuple[dict[str, Path], dict[str, set[str]], dict[str, set[str]]]:
    """folders, transitive dependencies, direct dependencies (descriptor.json `DependsOn`) of every workspace package."""
    folders, direct = {}, {}
    for pkg in packages_of(workspace):
        d = _descriptor(pkg / "descriptor.json")
        name = d.get("Name") or pkg.name
        folders[name] = pkg
        direct[name] = {x["Name"] for x in d.get("DependsOn") or []}
    reach: dict[str, set[str]] = {}

    def closure(name: str, path: frozenset = frozenset()) -> set[str]:
        if name in reach:
            return reach[name]
        out = set()
        for dep in direct.get(name, ()):
            if dep not in path:  # a dependency cycle: stop on it rather than recurse forever
                out |= {dep} | closure(dep, path | {name})
        reach[name] = out
        return out

    for name in direct:
        closure(name)
    return folders, reach, direct


def _local(folders: dict[str, Path], schema: str, manager: str | None) -> dict[str, Layer]:
    out = {}
    for name, pkg in folders.items():
        path = pkg / "Schemas" / schema / "descriptor.json"
        if not path.is_file():
            continue
        d = _descriptor(path)
        if manager and d.get("ManagerName") != manager:
            continue
        out[name] = Layer(name, path.parent, bool(d.get("ExtendParent")), d.get("UId", ""), d.get("ManagerName", ""))
    return out


def _depth(direct: dict[str, set[str]]):
    """The longest DependsOn chain below a package, over the workspace packages (a vendor package counts as 0)."""
    memo: dict[str, int] = {}

    def depth(name: str, path: frozenset = frozenset()) -> int:
        if name not in memo:
            below = [depth(d, path | {name}) for d in direct.get(name, ()) if d in direct and d not in path]
            memo[name] = 1 + max(below) if below else 0
        return memo[name]
    return depth


def _dependency_order(layers: list[Layer], reach: dict[str, set[str]], direct: dict[str, set[str]]) -> list[Layer]:
    """Own copies first, then the replacing ones as the platform numbers packages (SysPackage.HierarchyLevel: the
    dependency depth, then the name in ordinal order) - as far as the workspace shows the depth; siblings named."""
    depth = _depth(direct)
    own = sorted((x for x in layers if not x.replacing), key=lambda x: x.package)
    ordered = sorted((x for x in layers if x.replacing), key=lambda x: (depth(x.package), x.package))
    out = list(own)
    for x in ordered:
        loose = tuple(y.package for y in ordered if y is not x and y.package not in reach.get(x.package, set())
                      and x.package not in reach.get(y.package, set()))
        out.append(Layer(x.package, x.folder, x.replacing, x.uid, x.manager, "workspace", loose))
    return out


def layers_in_order(workspace: Path | str, schema: str, env=None, manager: str | None = None, *,
                    site_layers: list[dict] | None = None) -> list[Layer]:
    """The base and every replacing layer of `schema`, applied first to last (see the module text)."""
    folders, reach, direct = _graph(workspace)
    local = _local(folders, schema, manager)
    if env is None:
        return _dependency_order(list(local.values()), reach, direct)
    out = []
    rows = schema_layers(env, schema)["layers"] if site_layers is None else _runtime_order(site_layers)
    for row in rows:
        if manager and row.get("manager") != manager:
            continue
        mine = local.pop(row["package"], None)
        out.append(Layer(row["package"], mine.folder if mine else None, str(row.get("extendParent")).lower() == "true",
                         mine.uid if mine else "", row.get("manager") or (mine.manager if mine else ""), "site"))
    if site_layers is None:
        out = _by_hierarchy_level(env, out)
    # shortcut: a copy not pushed yet goes after the site's copies; place it among them by DependsOn when T04 pushes new layers
    return out + _dependency_order(list(local.values()), reach, direct)


LEVELS_SQL = 'select "Name"::text "package", "HierarchyLevel"::text "level" from "SysPackage" where "Name" in ({names})'


def _by_hierarchy_level(env, layers: list[Layer]) -> list[Layer]:
    """The replacing copies re-sorted the way the runtime folds them (story README fact 1: SysPackage.HierarchyLevel, then
    the name in ordinal order); `schema_layers`' design-time function has no tiebreak for siblings. Unchanged when the
    site gives no level for one of them."""
    replacing = [x for x in layers if x.replacing]
    if len(replacing) < 2:
        return layers
    names = ", ".join("'" + x.package.replace("'", "''") + "'" for x in replacing)
    levels = {r["package"]: r["level"] for r in env.sql(LEVELS_SQL.format(names=names)) if r.get("level") not in (None, "")}
    if any(x.package not in levels for x in replacing):
        return layers
    ordered = iter(sorted(replacing, key=lambda x: (int(levels[x.package]), x.package)))
    return [next(ordered) if x.replacing else x for x in layers]


# --------------------------------------------------------------------------- #
# The merge plan (T03)
# --------------------------------------------------------------------------- #

CHANGING_OPS = {"merge", "remove", "move"}  # two layers changing one element: which wins is the layer order
_USED_RE = re.compile(r"(?<![=!<>])=\s*[\w.$]*\bcallParent\s*\(")  # `var x = this.callParent(...)`


@dataclass
class _Ctx:
    folders: dict[str, Path]
    reach: dict[str, set[str]]
    direct: dict[str, set[str]]
    own: dict[str, str]  # object name -> the workspace package holding its own (not replacing) copy
    keys: dict[tuple[str, str], int]  # (schema folder name, manager) -> replacing copies in the workspace
    texts: dict[str, list] = field(default_factory=dict)  # package -> [(file, relative path, text)], read once per context


def _context(workspace: Path | str) -> _Ctx:
    folders, reach, direct = _graph(workspace)
    own, keys = {}, {}
    for pkg_name, pkg in folders.items():
        for path in (pkg / "Schemas").glob("*/descriptor.json"):
            try:
                d = _descriptor(path)
            except (OSError, ValueError, KeyError):
                continue  # an unreadable descriptor: the plan of that schema says so when it opens the layer
            key = (path.parent.name, d.get("ManagerName", ""))
            if d.get("ExtendParent"):
                keys[key] = keys.get(key, 0) + 1
            else:
                keys.setdefault(key, 0)
                if key[1] == "EntitySchemaManager":
                    own[key[0]] = pkg_name
    return _Ctx(folders, reach, direct, own, keys)


def _call_parent(src: str) -> tuple[bool, bool]:
    """(a callParent inside a nested function, its return value assigned) in a method's source `name: function() {...}`."""
    masked = mask(src)
    stack, pending, callback = [], False, False
    for i in range(masked.find("{") + 1, len(masked)):
        if masked.startswith("function", i) and not (masked[i - 1].isalnum() or masked[i - 1] in "_$") or masked.startswith("=>", i):
            pending = True
        ch = masked[i]
        if ch == "{":
            stack.append(pending)
            pending = False
        elif ch == "}" and stack:
            stack.pop()
        elif ch == ";":
            pending = False
        elif masked.startswith("callParent", i) and any(stack):
            callback = True
    return callback, bool(_USED_RE.search(masked))


_COLUMN_EDIT_RE = re.compile(r'^MetaData\.Schema\.D2\.\["([^"]+)"\]\.(\w+)$')
_RULE_EDIT_RE = re.compile(r'^([=+~-]) MetaData\.Schema\.AD4\.BRS1\.\["([^"]+)"\](\S*)')


def _contents(layer: Layer, schema: str) -> dict:
    """What one layer adds, from the toolkit object describe opens: columns, elements, methods, handlers."""
    from ..classicui.schema import ClassicSchema
    from ..dcm.schema import DcmSchema
    from ..entity.schema import EntitySchema
    from ..page.schema import PageSchema
    from ..process.schema import ProcessSchema
    from ..rules.merge import inspect_rule_layer
    from ..rules.schema import RuleSchema
    from .core import kind_of, open_item

    item = open_item(layer.folder.parent.parent, schema)
    out = {"kind": kind_of(item), "columns": [], "elements": [], "methods": {}, "handlers": [], "nodes": [], "parameters": [], "stages": [],
           "rules": [], "rule_edits": {}, "rule_edited": [], "rule_removed": [], "rule_storage": None,
           "column_edits": {}, "column_names": {}, "ops": []}
    if isinstance(item, EntitySchema):
        out["columns"] = [(c.get("A2"), (c.get("UId") or "").lower(), c.get("S2"), item.ref_name(c["S4"]) if c.get("S4") else None)
                          for c in item.own_columns()]
        if not item.full:  # the own copy too: a fold into the definition keeps the edits it absorbed
            from ..workspace import parse_diff

            for op, path, value in parse_diff(read_text(layer.folder / "metadata.json")[0]):
                m = _COLUMN_EDIT_RE.match(path)
                if m and op in ("=", "+"):
                    out["column_edits"][(m[1].lower(), m[2])] = (path, value.strip())
            try:  # the names of inherited columns come from the base cache; without one the UId stands in
                out["column_names"] = {(c.get("UId") or "").lower(): c.get("A2") for c in item.columns()}
            except Exception:
                pass
    elif isinstance(item, ClassicSchema):
        out["elements"] = [(op["name"], op["operation"]) for op in item.diff_operations() if op["name"]]
        out["methods"] = {m["name"]: item.method(m["name"]) for m in item.methods()}
    elif isinstance(item, PageSchema):
        out["elements"] = [(op.get("name"), op.get("operation")) for op in item.elements()]
        out["ops"] = item.elements()
        out["handlers"] = [name for name, _ in item.handlers()]
    elif isinstance(item, ProcessSchema):  # kept apart from `elements`: a process is never merged, so it has no element conflicts
        out["nodes"] = [e["A2"] for e in item.nodes() if "A2" in e]
        out["parameters"] = [p["A2"] for p in item.params if "A2" in p]
    elif isinstance(item, DcmSchema):
        out["stages"] = [st["A2"] for st in item.stages]
    elif isinstance(item, RuleSchema):
        info = inspect_rule_layer(item.storage)
        out["rules"] = [uid for uid, _, _ in info["own_rules"]]
        out["rule_storage"] = item.storage
        out["rule_edited"] = sorted(info["edited_uids"])
        out["rule_removed"] = sorted(info["removed"])
        for line in item.base_edits() if item.replacing else []:
            m = _RULE_EDIT_RE.match(line)
            if m:
                out["rule_edits"].setdefault(m.group(2).lower(), []).append(line)
    return out


def _and(names) -> str:
    names = list(names)
    return " and ".join(names) if len(names) < 3 else ", ".join(names[:-1]) + " and " + names[-1]


def _counts(c: dict) -> str:
    def n(count, word):
        return f"+{count} {word}{'' if count == 1 else 's'}"
    parts = [n(len(c[k]), w) for k, w in (("columns", "column"), ("elements", "element"), ("nodes", "element"), ("parameters", "parameter"),
                                                     ("stages", "stage"), ("rules", "rule"), ("methods", "method"), ("handlers", "handler")) if c[k]]
    if c.get("rule_edited"):
        n_edited = len(c["rule_edited"])
        parts.append(f"~{n_edited} base rule{'' if n_edited == 1 else 's'} edited")
    if c.get("rule_removed"):
        parts.append(f"-{len(c['rule_removed'])} removed")
    return ", ".join(parts) or "nothing added"


POSITION = ("layoutConfig.row", "layoutConfig.column", "layoutConfig.rowSpan", "layoutConfig.colSpan")


def _leaves(values: dict, prefix: str = "") -> dict:
    out = {}
    for k, v in values.items():
        if isinstance(v, dict) and v:
            out.update(_leaves(v, f"{prefix}{k}."))
        else:
            out[f"{prefix}{k}"] = v
    return out


def _span(lc: dict, start: str, size: str) -> tuple[int, int] | None:
    first, n = lc.get(start), lc.get(size, 1)
    if not all(isinstance(v, int) and not isinstance(v, bool) for v in (first, n)):
        return None
    return first, first + max(n, 1) - 1


def _page_conflicts(order: list[str], contents: dict[str, dict], at: dict, cells: list) -> list[str]:
    """A merge over an element an earlier layer of the fold inserted that sets one of its properties differently (S59-T29).
    `at` gets, per conflict line, the placements each choice leaves out: (package, element, properties) - properties None
    for the whole element. `cells` gets (container, row, column, lower element, upper element) per cell two layers share (S59-T35)."""
    out = []
    pos, inserted, over = {}, {}, {}
    for p in order:
        for op in contents[p]["ops"]:
            name, kind = op.get("name"), op.get("operation")
            values = op.get("values") if isinstance(op.get("values"), dict) else {}
            lc = values.get("layoutConfig") if isinstance(values.get("layoutConfig"), dict) else {}
            if kind == "insert":
                pos[name] = [p, "insert", op.get("parentName"), dict(lc)]
                inserted[name] = (p, _leaves(values))
            elif kind == "merge" and name in inserted:
                ip, leaves = inserted[name]
                new = _leaves(values)
                differ = sorted(k for k, v in new.items() if k in leaves and leaves[k] != v)
                if ip != p and differ:
                    hit = over.setdefault(name, {ip: None})
                    hit[p] = sorted(set(hit.get(p) or []) | set(differ))
                leaves.update(new)
                if name in pos and {k.split(".")[1] for k in POSITION} & lc.keys():
                    pos[name][0:2] = [p, "insert" if pos[name][0:2] == [p, "insert"] else "merge"]
                    pos[name][3].update(lc)
            elif kind == "move" and name in pos:
                pos[name][2] = op.get("parentName", pos[name][2])
            elif kind == "remove" and not op.get("properties"):
                pos.pop(name, None)
                inserted.pop(name, None)
    for name, layers in over.items():
        props = sorted({k for v in layers.values() if v for k in v})
        line = f"conflict element {name} (insert, merge) {', '.join(props)}: {_and(layers)}"
        out.append(line)
        at[line] = {"upper": [], "lower": [(p, name, v) for p, v in layers.items() if v]}
    placed = list(pos.items())
    seen = set()
    for i, (n1, (p1, how1, parent1, lc1)) in enumerate(placed):
        rows1, cols1 = _span(lc1, "row", "rowSpan"), _span(lc1, "column", "colSpan")
        for n2, (p2, how2, parent2, lc2) in placed[i + 1:]:
            rows2, cols2 = _span(lc2, "row", "rowSpan"), _span(lc2, "column", "colSpan")
            if p1 == p2 or parent1 is None or parent1 != parent2 or None in (rows1, cols1, rows2, cols2):
                continue
            row, col = max(rows1[0], rows2[0]), max(cols1[0], cols2[0])
            if row > min(rows1[1], rows2[1]) or col > min(cols1[1], cols2[1]) or (parent1, row, col) in seen:
                continue
            seen.add((parent1, row, col))
            first, second = sorted([(p1, n1), (p2, n2)], key=lambda t: order.index(t[0]))
            cells.append((parent1, row, col, first[1], second[1]))  # no decision: the platform's grid places both at render (S59-T35)
    return out


def _conflicts(order: list[str], contents: dict[str, dict], ctx: _Ctx, target: str, at: dict | None = None, cells: list | None = None) -> list[str]:
    """The conflict lines of the layers; `at` (when given) gets what each choice of a column or insert conflict leaves out, `cells` the shared cells."""
    from ..files import ALL_DATA_VALUE_TYPES

    at = {} if at is None else at
    cells = [] if cells is None else cells
    out = []
    edits = {}
    for p in order:
        for (uid, key), (path, value) in contents[p]["column_edits"].items():
            edits.setdefault((uid, key), []).append((p, path, value))
    for (uid, key), found in edits.items():
        if len({value for _, _, value in found}) < 2:
            continue
        name = next((n for p in order if (n := contents[p]["column_names"].get(uid))), uid)
        line = f"conflict column {name} {key}: {_and(p for p, _, _ in found)}"
        out.append(line)
        at[line] = {"upper": [(p, path) for p, path, _ in found[:-1]], "lower": [(p, path) for p, path, _ in found[1:]]}
    out += _page_conflicts(order, contents, at, cells)
    by_name, by_uid = {}, {}
    for p in order:
        for name, uid, typ, ref in contents[p]["columns"]:
            by_name.setdefault(name, {}).setdefault(uid, []).append(p)
            by_uid.setdefault(uid, {}).setdefault(typ, []).append(p)
            owner = ctx.own.get(ref or "")
            if owner and owner != target and target in ctx.reach.get(owner, set()):
                out.append(f"conflict lookup {name} -> {ref} (its package {owner} depends on the target): {p}")
    for name, uids in by_name.items():
        if len(uids) > 1:
            out.append(f"conflict column {name} (two UIds): {_and(p for ps in uids.values() for p in ps)}")
        elif any(len(ps) > 1 for ps in uids.values()):  # one UId added twice does not compile either (CS0102)
            out.append(f"conflict column {name} (added in two layers): {_and(p for ps in uids.values() for p in ps)}")
    for uid, types in by_uid.items():
        if len(types) > 1:
            out.append(f"conflict column {uid} (types {', '.join(ALL_DATA_VALUE_TYPES.get(t, str(t)) for t in types)}): "
                       f"{_and(p for ps in types.values() for p in ps)}")
    changing = {}
    for p in order:
        for name, op in contents[p]["elements"]:
            if op in CHANGING_OPS:
                changing.setdefault(name, {}).setdefault(p, op)
    for name, layers in changing.items():
        if len(layers) > 1:
            out.append(f"conflict element {name} ({', '.join(sorted(set(layers.values())))}): {_and(layers)}")
    methods = {}
    for p in order:
        for name in contents[p]["methods"]:
            methods.setdefault(name, []).append(p)
    for name, layers in methods.items():
        if len(layers) < 2:
            continue  # a method in one layer moves as it is
        out.append(f"conflict method {name}{' (three-deep override)' if len(layers) > 2 else ''}: {_and(layers)}")
        for p in layers:
            callback, used = _call_parent(contents[p]["methods"][name])
            if callback:
                out.append(f"conflict callParent in a callback, method {name}: {p}")
            if used:
                out.append(f"conflict callParent return value used, method {name}: {p}")
    return out


def _rule_analysis(order: list[str], contents: dict[str, dict]) -> tuple[list[str], list[str], dict]:
    """Conflicts, notes and rules with one definition and patches across the fold."""
    from ..rules.merge import analyze_rule_layers

    layers = [(p, contents[p]["rule_storage"]) for p in order if contents[p].get("rule_storage") is not None]
    if not layers:
        return [], [], {}
    result = analyze_rule_layers(layers)
    conflicts = result["conflicts"]
    if not result["conflicts"] and len(layers) > 1 and not layers[0][1].replacing:
        from ..rules.merge import fold_into_definition

        conflicts = fold_into_definition(layers)[2]  # the lines the parent's own add-on has nothing for
    return conflicts, result["notes"], result["patch_folds"]


_RULE_CONFLICT = re.compile(r"^conflict rule ([0-9a-f-]{36})(?=[: (])", re.I)
_PAGE_CONFLICT = re.compile(r"^conflict (element|method) (.+?)(?= \(|:)")
_COLUMN_CONFLICT = re.compile(r"^conflict column (\S+) (\w+):")


def _decision_id(schema: str, conflict: str) -> str | None:
    match = _RULE_CONFLICT.match(conflict)
    if match:
        return f"rule:{schema}:{match[1].lower()}"
    match = _COLUMN_CONFLICT.match(conflict)
    if match:
        return f"column:{schema}:{match[1]}:{match[2]}"
    match = _PAGE_CONFLICT.match(conflict)
    if match:
        return f"{match[1]}:{schema}:{match[2]}"
    return None


def plan_schema(ctx: _Ctx, workspace: Path | str, schema: str, manager: str = "", env=None, target: str | None = None,
                only: set[str] | None = None, direction: str = "up", *,
                across_branches: bool = False, order: str = "strict", site_layers: list[dict] | None = None) -> dict:
    """{schema, kind, layers, target, remove, conflicts, skipped, lines, order} for one schema (see merge_plan).
    `direction` "up" (the default, S27-T09): the target is the top package - the one that depends on every other layer's
    package - nothing changes its dependencies, and a reference from a package below the target to a column a removed layer
    adds is a conflict. "down": the target is the lowest package, every layer's package depends on it, and it gains the
    removed packages' dependencies. `target` names the package instead of the default one."""
    if direction not in ("up", "down"):
        raise ValueError(f"direction must be up or down, not {direction!r}")
    if order not in ("strict", "hierarchy"):
        raise ValueError(f"order must be strict or hierarchy, not {order!r}")
    if across_branches and (not target or direction != "down"):
        raise ValueError("across-branches requires --direction down and an explicit --target")
    layers = layers_in_order(workspace, schema, env, manager or None, site_layers=site_layers)
    if only == set():
        raise ValueError("--only requires at least one package")
    left = [x.package for x in layers if only and x.package not in only and x.replacing and x.folder is not None]
    left_lines = [f"  left as layers: {', '.join(left)}"] if left else []
    if target in left or (only and direction == "up" and any(x.package == target and not x.replacing for x in layers)):
        raise ValueError(f"target {target} has a layer left out of --only")
    full = layers  # a layer left out still folds where it is: the fold-order check looks at it (S59-T30)
    if only:
        layers = [Layer(x.package, x.folder, x.replacing, x.uid, x.manager, x.source,
                        tuple(p for p in x.siblings if p in only))
                  for x in layers if x.package not in left]
    disk = [x for x in layers if x.folder is not None and (
        x.replacing or (only and direction == "down" and x.package == target)
    )]
    res = {"schema": schema, "kind": "?", "layers": len(disk), "target": None, "remove": 0, "conflicts": [], "skipped": False, "lines": []}
    if len(disk) < 2:
        res["lines"] = [f"{schema}: {len(disk)} replacing layer{'' if len(disk) == 1 else 's'} in the workspace, nothing to merge", *left_lines]
        return res
    contents = {}
    for x in disk:
        try:
            contents[x.package] = _contents(x, schema)
        except Exception as e:  # one unreadable layer stops this schema's merge, not the plan
            contents[x.package] = {"error": f"{type(e).__name__}: {e}"}
    res["kind"] = next((c["kind"] for c in contents.values() if "kind" in c), "?")
    names = [x.package for x in disk]
    res["order"] = disk
    def below(low: str, high: str) -> bool:  # `high` depends on `low`
        return low in ctx.reach.get(high, set())

    branch_roots = []
    if direction == "up":
        if target:
            off = [q for q in names if q != target and not below(q, target)]
            if target not in ctx.folders or off:
                res.update(skipped=True, lines=[f"{schema} {res['kind']}: {len(disk)} layers, target {target} is not above every layer: "
                                                + ", ".join(off)])
                return res
            lowest = [target]
        else:
            lowest = [p for p in names if all(below(q, p) for q in names if q != p)]
            if len(lowest) != 1:
                tops = sorted(p for p in names if not any(below(p, q) for q in names if q != p))
                res.update(skipped=True, lines=[f"{schema} {res['kind']}: {len(disk)} layers, no single top package: {', '.join(tops)}"])
                return res
    elif target:
        off = [p for p in names if p != target and not below(target, p)]
        if target not in ctx.folders:
            res.update(skipped=True, lines=[f"{schema}: target {target} is outside the workspace"])
            return res
        if off and not across_branches:
            res.update(skipped=True, lines=[
                f"{schema}: target {target} is not below {p}; add --across-branches to fold anyway (adds DependsOn)"
                for p in off
            ])
            return res
        branch_roots = [p for p in off if not any(below(q, p) for q in off if q != p)]
        lowest = [target]
    else:
        lowest = [p for p in names if all(p in ctx.reach.get(q, set()) for q in names if q != p)]
    if len(lowest) != 1:
        bottom = sorted(p for p in names if not ctx.reach.get(p, set()) & set(names))
        res.update(skipped=True, lines=[f"{schema} {res['kind']}: {len(disk)} layers, no common lowest package: {', '.join(bottom)}"])
        return res
    target = res["target"] = lowest[0]
    res["remove"] = len(disk) - (1 if target in names else 0)
    lines = [f"{schema} {res['kind']}: {len(disk)} layers, target {target}", *left_lines]
    # a layer folded between the target and the moved layers, on the site only or left out of --only: moving across it
    # could change the result
    at = {x.package: i for i, x in enumerate(full)}
    first, last = at[disk[0].package], at[disk[-1].package]
    end = len(full) if direction == "up" and target not in names else last
    res["between"] = [x.package for x in full[first:end] if x.replacing and (x.folder is None or x.package in left)]
    for x in layers:
        if not x.replacing and x not in disk:
            continue
        if x.folder is None:
            lines.append(f"  layer {x.package}: on the site only, not merged")
            continue
        c = contents[x.package]
        if "error" in c:
            lines.append(f"  layer {x.package}: unreadable: {c['error']}")
            res["conflicts"].append(f"conflict unreadable layer: {x.package}")
        else:
            lines.append(f"  layer {x.package}: {_counts(c)}")
    guessed = [x.package for x in disk if x.siblings]
    if guessed:
        if env is None and order == "hierarchy":
            lines.append("  order: hierarchy (level, name); the site may differ")
        else:
            lines.append(f"  siblings: {', '.join(guessed)} (order guessed)")
    readable = [p for p in names if "error" not in contents[p]]
    res["at"], res["cells"] = {}, []
    res["conflicts"] += _conflicts(readable, contents, ctx, target, res["at"], res["cells"])
    rule_notes: list[str] = []
    if res["kind"] == "rules":
        r_conflicts, rule_notes, patch_folds = _rule_analysis(readable, contents)
        res["rule_patch_folds"] = patch_folds
        rule_notes += [f"note    rule    {schema}: {uid} defined in {owner}, patched by {', '.join(patches)}"
                       " - folded in order (the platform's composition)"
                       for uid, (owner, patches) in patch_folds.items()]
        details = res["rule_details"] = {}
        for conflict in r_conflicts:
            key = _decision_id(schema, conflict)
            if key is None:
                res["conflicts"].append(conflict)
            else:
                details.setdefault(key, []).append(conflict)
        res["conflicts"] += [f"conflict rule {key.rsplit(':', 1)[1]}: [{key}]" for key in details]
    if res["kind"] in NOT_MERGED:
        # the layers of a process hold whole schemas and running instances point at them (S24-T06): listed, never merged
        res["conflicts"].append(f"conflict {res['kind']}: not merged by this toolkit (T06)")
    if direction == "up":
        res["conflicts"] += _references_from_below(ctx, schema, disk, contents, target)
    res["order_note"] = None
    res["order_stops"] = []
    res["order_unverified"] = []
    if res["between"] and res["kind"] in ("page", "classic", "related-page") and len(readable) == len(names):
        res["order_note"], res["order_stops"], res["order_unverified"] = _check_order(
            ctx, full, disk, res["between"], schema, target, env, res["kind"] == "page")
    elif res["between"] and res["kind"] in ("object", "rules") and len(readable) == len(names):
        res["order_note"], res["order_stops"], res["order_unverified"] = _check_layer_order(
            ctx, full, disk, res["between"], schema, target, contents)
    gains = set()
    for p in names:
        if p == target or direction == "up":  # upward nothing is gained: the top already depends on every layer's package
            continue
        for g in ctx.direct.get(p, ()):
            # a package above the target is not gained (a cycle); content that needs one is a `conflict lookup`
            if g != target and g not in names and g not in ctx.reach.get(target, set()) and target not in ctx.reach.get(g, set()):
                gains.add(g)
    res["branch_roots"] = branch_roots
    for p in branch_roots:
        lines.append(f"  depends  {p} gains DependsOn {target}")
        if below(p, target) or any(p == g or below(p, g) for g in gains):
            res["conflicts"].append(f"conflict dependency cycle: {p} cannot gain DependsOn {target}")
    if any(c.startswith("conflict dependency cycle:") for c in res["conflicts"]):
        branches = [(target, [q for q in names if q not in off])]
        branches.extend((p, [q for q in off if q == p or below(p, q)]) for p in branch_roots)
        folds = [f"--only {','.join(packages)} --target {p}" for p, packages in branches if packages]
        lines.append(f"  fold per branch: {'; then '.join(folds)} (keep --direction down)")
    lines += [f"  {n}" for n in rule_notes]
    for parent, row, col, lower, upper in res["cells"]:
        lines.append(f"  note    cell    {schema}: {parent} r{row}c{col}: {lower} and {upper} share the cell - kept as the layers hold them, "
                     "the platform's grid places them at render")
    if res["order_note"]:
        lines.append(f"  {res['order_note']}")
    lines += [f"  {msg}" for _, _, msg in res["order_stops"]]
    for conflict in res["conflicts"]:
        lines.append(f"  {conflict}")
        key = _decision_id(schema, conflict)
        if key and key.startswith("rule:"):
            lines.extend(f"    {detail}" for detail in res["rule_details"][key])
        elif key:
            lines.append(f"    decision [{key}]")
    res["gains"] = sorted(gains)
    if gains:
        lines.append(f"  depends: {target} gains {', '.join(res['gains'])}")
    elif direction == "up":
        lines.append("  depends: unchanged")
    res["lines"] = lines
    return res


_SITE_STRING_KEYS_SQL = """select distinct l."SysSchemaId"::text "id", l."Key"::text "key"
from "SysLocalizableValue" l
where l."SysSchemaId" in ({ids}) and l."Key" like 'LocalizableStrings.%.Value' and l."Value" is not null"""
_TOUCH_FIELDS = ("elements", "methods", "handlers", "strings", "converters", "validators")


@dataclass
class _PageTouches:
    elements: set[str] = field(default_factory=set)
    methods: set[str] = field(default_factory=set)
    handlers: set[str] = field(default_factory=set)
    strings: set[str] = field(default_factory=set)
    converters: set[str] = field(default_factory=set)
    validators: set[str] = field(default_factory=set)
    # Freedom UI (S59-T30): "<ns>|<name>" touched as a whole (an element inserted, moved or removed, a container filled by
    # index, an attribute or data source declared), "<ns>|<name>.<property path>" -> the value set, "<container> r<R>c<C>" cells
    whole: set[str] = field(default_factory=set)
    leaves: dict[str, str] = field(default_factory=dict)
    cells: set[str] = field(default_factory=set)


def _label(key: str) -> str:
    return key.split("|", 1)[-1].split(".", 1)[0]


def _overlap(a: _PageTouches, b: _PageTouches) -> list[str]:
    """Sorted names present in the same namespace of both touch sets; for Freedom UI, an entry one side touches whole and the
    other touches at all, one cell in both, or one property set to different values."""
    hits: set[str] = set()
    for attr in _TOUCH_FIELDS:
        hits |= getattr(a, attr) & getattr(b, attr)
    for x, y in ((a, b), (b, a)):
        for key in x.whole:
            if key in y.whole or any(leaf.startswith(key + ".") for leaf in y.leaves) or any(
                    cell.startswith(_label(key) + " r") for cell in y.cells if key.startswith("e|")):
                hits.add(_label(key))
    hits |= a.cells & b.cells
    for key, value in a.leaves.items():
        if b.leaves.get(key, value) != value or any(other.startswith(key + ".") or key.startswith(other + ".") for other in b.leaves):
            hits.add(_label(key))
    return sorted(hits)


def _union_touches(items: list[_PageTouches]) -> _PageTouches:
    out = _PageTouches()
    for item in items:
        for attr in _TOUCH_FIELDS + ("whole", "cells", "leaves"):
            getattr(out, attr).update(getattr(item, attr))
    return out


_REMOVED = "<removed>"


def _view_touches(ops: list, touches: _PageTouches) -> None:
    """viewConfigDiff: an insert touches its element whole and its cell in the container (the container whole when it has no
    cell: its order is the index); a merge touches the properties it sets; a move or a remove, the element whole."""
    for op in ops:
        if not isinstance(op, dict) or not op.get("name"):
            continue
        name, kind, parent = str(op["name"]), op.get("operation"), op.get("parentName")
        values = op.get("values") if isinstance(op.get("values"), dict) else {}
        if kind == "merge":
            touches.leaves.update((f"e|{name}.{k}", json.dumps(v, sort_keys=True)) for k, v in _leaves(values).items())
            continue
        if kind == "remove" and isinstance(op.get("properties"), list) and op["properties"]:
            touches.leaves.update((f"e|{name}.{p}", _REMOVED) for p in op["properties"])
            continue
        touches.whole.add(f"e|{name}")
        lc = values.get("layoutConfig") if isinstance(values.get("layoutConfig"), dict) else {}
        rows, cols = _span(lc, "row", "rowSpan"), _span(lc, "column", "colSpan")
        if parent and kind == "insert" and rows and cols:
            touches.cells.update(f"{parent} r{r}c{c}" for r in range(rows[0], rows[1] + 1) for c in range(cols[0], cols[1] + 1))
        elif parent:
            touches.whole.add(f"e|{parent}")


def _config_touches(value, ns: str, touches: _PageTouches) -> None:
    """viewModelConfig(Diff) / modelConfig(Diff): an attribute or data source declared is touched whole, a path below one by
    the properties it sets (`dataSources.PDS.config.entitySchemaName`), a removal by what it removes."""
    def declare(values: dict, section: str | None):
        for k, v in values.items():
            if section is None and k in ("attributes", "dataSources", "dependencies") and isinstance(v, dict):
                touches.whole.update(f"{ns}|{sub}" for sub in v)
            else:
                touches.whole.add(f"{ns}|{k}")

    if isinstance(value, dict):
        declare(value, None)
        return
    for op in value if isinstance(value, list) else []:
        if not isinstance(op, dict):
            continue
        path = [str(p) for p in op.get("path") or []]
        vals = op.get("values") if isinstance(op.get("values"), dict) else {}
        props = op.get("properties") if isinstance(op.get("properties"), list) else []
        if len(path) <= 1:
            declare(vals, path[0] if path else None)
            touches.whole.update(f"{ns}|{p}" for p in props)
            if path and not vals and not props:
                touches.whole.add(f"{ns}|{path[0]}")
            continue
        key = f"{ns}|{'.'.join(path[1:])}"
        if props:
            touches.leaves.update((f"{key}.{p}", _REMOVED) for p in props)
        elif op.get("operation") == "remove" or not vals:
            touches.leaves[key] = _REMOVED
        touches.leaves.update((f"{key}.{k}", json.dumps(v, sort_keys=True)) for k, v in _leaves(vals).items())


def _freedom_handler_names(body: str) -> set[str]:
    """Request names defined inside a Freedom body's SCHEMA_HANDLERS section."""
    m = re.search(r"/\*\*SCHEMA_HANDLERS\*/(.*?)/\*\*SCHEMA_HANDLERS\*/", body, re.S)
    if not m:
        return set()
    text = m.group(1)
    items, depth, start, in_str, quote, i = [], 0, None, False, "", 0
    while i < len(text):
        ch = text[i]
        if in_str:
            if ch == "\\":
                i += 1
            elif ch == quote:
                in_str = False
        elif text.startswith("//", i):
            i = text.find("\n", i)
            if i < 0:
                break
        elif text.startswith("/*", i):
            i = text.find("*/", i + 2)
            if i < 0:
                break
            i += 1
        elif ch in "\"'`":
            in_str, quote = True, ch
        elif ch == "{":
            if depth == 0:
                start = i
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0 and start is not None:
                items.append(text[start:i + 1])
                start = None
        i += 1
    out: set[str] = set()
    for idx, src in enumerate(items, 1):
        req = re.search(r"request\s*:\s*[\"']([^\"']+)[\"']", src)
        out.add(req.group(1) if req else f"handler#{idx}")
    return out


def _classic_touches(body: str, schema: str, strings: set[str]) -> _PageTouches | None:
    """Elements, methods, business-rule targets and strings touched by one Classic page layer; None when unparseable."""
    from ..classicui.schema import ClassicSchema

    touches = _PageTouches(strings=set(strings))
    if not body.strip():
        return touches
    cs = ClassicSchema.from_text(body, schema)
    if cs._return_at is None:
        return None
    for op in cs.diff_operations():
        if op.get("name"):
            touches.elements.add(op["name"])
        if op.get("parentName"):
            touches.elements.add(op["parentName"])
    for m in cs.methods():
        if m.get("name"):
            touches.methods.add(m["name"])
    for sec in ("businessRules", "rules"):
        touches.elements.update(cs.entries(sec))
    return touches


def _freedom_touches(body: str, schema: str, strings: set[str]) -> _PageTouches | None:
    """Elements, viewModel/model keys, handlers, converters/validators and strings touched by one Freedom page layer."""
    from ..page.fold import top_keys
    from ..page.schema import JSON_SECTIONS, MOBILE_KEYS, strip_comments

    touches = _PageTouches(strings=set(strings))
    text = body.lstrip("\ufeff")
    if not text.strip():
        return touches
    sections: dict[str, object] = {}
    try:
        for sec in JSON_SECTIONS:
            m = re.search(rf"/\*\*{sec}\*/(.*?)/\*\*{sec}\*/", text, re.S)
            if m:
                sections[sec] = json.loads(re.sub(r",(\s*[\]}])", r"\1", strip_comments(m.group(1))))
        if not sections and text.lstrip().startswith("{"):
            data = json.loads(text)
            for key, sec in MOBILE_KEYS.items():
                if key in data:
                    sections[sec] = data[key]
    except (ValueError, TypeError):
        return None
    if not sections:
        return _classic_touches(text, schema, strings)
    view = sections.get("SCHEMA_VIEW_CONFIG_DIFF")
    if isinstance(view, list):
        _view_touches(view, touches)
    for sec in ("SCHEMA_VIEW_MODEL_CONFIG_DIFF", "SCHEMA_VIEW_MODEL_CONFIG"):
        if sec in sections:
            _config_touches(sections[sec], "vm", touches)
    for sec in ("SCHEMA_MODEL_CONFIG_DIFF", "SCHEMA_MODEL_CONFIG"):
        if sec in sections:
            _config_touches(sections[sec], "m", touches)
    touches.handlers.update(_freedom_handler_names(text))
    for sec, attr in (("SCHEMA_CONVERTERS", "converters"), ("SCHEMA_VALIDATORS", "validators")):
        m = re.search(rf"/\*\*{sec}\*/(.*?)/\*\*{sec}\*/", text, re.S)
        if m:
            getattr(touches, attr).update(top_keys(m.group(1)))
    return touches


def _disk_string_keys(folder: Path, schema: str) -> set[str]:
    """LocalizableStrings keys overridden by a workspace client layer's resource files."""
    from ..resources import Resources

    res_dir = folder.parent.parent / "Resources" / f"{schema}.ClientUnit"
    if not res_dir.is_dir():
        return set()
    r = Resources(res_dir)
    return {key[len("LocalizableStrings."):-len(".Value")]
            for items in r.cultures.values() for key in items
            if key.startswith("LocalizableStrings.") and key.endswith(".Value")}


def _disk_touches(folder: Path, schema: str, freedom: bool) -> _PageTouches | None:
    body_path = folder / f"{schema}.js"
    body = read_text(body_path)[0] if body_path.is_file() else ""
    strings = _disk_string_keys(folder, schema)
    return _freedom_touches(body, schema, strings) if freedom else _classic_touches(body, schema, strings)


def _moving(layers: list[Layer], disk: list[Layer], target: str):
    """pkg -> the moved layers on the far side of `pkg` from the target (all moved layers when either is not placed)."""
    at = {x.package: i for i, x in enumerate(layers)}
    ti = at.get(target) if any(x.package == target for x in disk) else None

    def moving(pkg: str) -> list[Layer]:
        li = at.get(pkg)
        if ti is None or li is None:
            return [x for x in disk if x.package != target] or list(disk)
        return [x for x in disk if (at[x.package] > li if ti < li else at[x.package] < li)]
    return moving


def _layer_touches(c: dict) -> set[str]:
    """What an object or rule add-on layer touches, as names a fold-order check compares: an object's columns by UId and
    name (added or edited), a rule add-on's rules by UId and its base-rule lines by path."""
    if c.get("rule_storage") is not None:
        from ..rules.merge import inspect_rule_layer

        info = inspect_rule_layer(c["rule_storage"])
        out = {f"rule {uid}" for uid, _, _ in info["own_rules"]} | {f"rule {uid}" for uid in info["removed"]}
        out |= {f"rule {uid}{suffix}" for uid, suffix, *_ in info["edits"]}
        out |= {f"rule {uid}.BR4" for uid in info["br4"]}
        return out
    out = set()
    for name, uid, *_ in c.get("columns", []):
        out |= {f"column {uid}", f"column {name}"}
    for uid, _ in c.get("column_edits", {}):
        out.add(f"column {uid}")
        if c.get("column_names", {}).get(uid):
            out.add(f"column {c['column_names'][uid]}")
    out.discard("column ")
    out.discard("column None")
    return out


def _touch_hits(a: set[str], b: set[str]) -> list[str]:
    """Touches of `a` that `b` touches too: the same name, or a rule and a line under it."""
    return sorted({x for x in a for y in b if x == y or y.startswith(x + ".") or x.startswith(y + ".")})


def _gained(ctx: _Ctx, disk: list[Layer], target: str) -> set[str]:
    """Packages the target gains as dependencies from the moved packages: they fold before the target after the merge."""
    moved = [x.package for x in disk if x.package != target]
    return set().union(*(ctx.reach.get(p, set()) for p in moved)) - ctx.reach.get(target, set()) - {target}


def _check_layer_order(ctx: _Ctx, layers: list[Layer], disk: list[Layer], between: list[str], schema: str,
                       target: str, contents: dict) -> tuple[str | None, list[tuple[str, list[str], str]], list[str]]:
    """The fold-order check of an object or a rule add-on (S59-T30): a layer between the target and the moved layers stops the
    merge only when it touches a column or rule they touch; it is read from the workspace, a layer on the site only stays
    unverified. A layer the target gains as a dependency folds before the target afterwards, so the target's own layer is
    compared with it too."""
    moving_of = _moving(layers, disk, target)
    gained = _gained(ctx, disk, target)
    named = list(contents.values())
    own_pkg = ctx.own.get(schema)
    if own_pkg and own_pkg not in contents and own_pkg in ctx.folders:  # the definition names the inherited columns
        try:
            named.append(_contents(Layer(own_pkg, ctx.folders[own_pkg] / "Schemas" / schema, False), schema))
        except Exception:
            pass  # names stay UIds
    stops, unverified, fine = [], [], []
    for pkg in between:
        folder = ctx.folders[pkg] / "Schemas" / schema if pkg in ctx.folders else None
        if folder is None or not (folder / "descriptor.json").is_file():
            unverified.append(pkg)
            continue
        try:
            other = _layer_touches(_contents(Layer(pkg, folder, True), schema))
        except Exception:  # an unreadable layer: the safe stop
            unverified.append(pkg)
            continue
        moved_layers = [contents[x.package] for x in moving_of(pkg)]
        moved = set().union(*(_layer_touches(c) for c in moved_layers))
        names = {uid: name for c in named for name, uid, *_ in c.get("columns", []) if name}  # the target's own too
        names.update((uid, name) for c in named for uid, name in c.get("column_names", {}).items() if name)

        def label(found):
            return sorted({f"column {names.get(h[7:], h[7:])}" if h.startswith("column ") else h for h in found})
        hits = label(_touch_hits(moved, other))
        own = label(_touch_hits(_layer_touches(contents[target]), other)) if pkg in gained and target in contents else []
        if hits:
            stops.append((pkg, hits, f"stop    order   {schema}: {pkg} touches {', '.join(hits)} the moved layer touches - "
                                     "the fold order would change the result"))
        elif own:
            stops.append((pkg, own, f"stop    order   {schema}: {pkg} touches {', '.join(own)} the target touches - the target "
                                    f"gains {pkg} as a dependency and folds after it, the result would change"))
        else:
            fine.append(pkg)
    if stops or unverified:
        return None, stops, unverified
    return f"note    order   {schema}: {_and(fine)} {'folds' if len(fine) == 1 else 'fold'} after the target, disjoint - fine", [], []


def _check_order(ctx: _Ctx, layers: list[Layer], disk: list[Layer], between: list[str], schema: str,
                 target: str, env, freedom: bool) -> tuple[str | None, list[tuple[str, list[str], str]], list[str]]:
    """Element-level fold-order check for unmerged page layers between the target and the moved layers."""
    from .body import copies, read

    disk_touches = {x.package: _disk_touches(x.folder, schema, freedom) for x in disk}
    if any(v is None for v in disk_touches.values()):
        return None, [], list(between)

    moving_of = _moving(layers, disk, target)
    gained = _gained(ctx, disk, target)
    site_ids: dict[str, str] = {}
    site_strings: dict[str, set[str]] = {}
    if env is not None:
        site_ids = {r["package"]: r["id"] for r in copies(env, schema)
                    if not r.get("manager") or r["manager"] == CLIENT}
        needed = [site_ids[p] for p in between if p in site_ids]
        if needed:
            id_list = ", ".join(_q(sid) for sid in dict.fromkeys(needed))
            for r in env.sql(_SITE_STRING_KEYS_SQL.format(ids=id_list)):
                key = r.get("key", "")
                if key.startswith("LocalizableStrings.") and key.endswith(".Value"):
                    site_strings.setdefault(r["id"], set()).add(key[len("LocalizableStrings."):-len(".Value")])

    stops: list[tuple[str, list[str], str]] = []
    unverified: list[str] = []
    for pkg in between:
        moved_touches = _union_touches([disk_touches[x.package] for x in moving_of(pkg)])

        other: _PageTouches | None = None
        if pkg in site_ids and env is not None:
            try:
                body = read(env, site_ids[pkg])
            except Exception:
                body = None
            if body is not None:
                other = (_freedom_touches if freedom else _classic_touches)(body, schema, site_strings.get(site_ids[pkg], set()))
        elif pkg in ctx.folders and (ctx.folders[pkg] / "Schemas" / schema / "descriptor.json").is_file():
            other = _disk_touches(ctx.folders[pkg] / "Schemas" / schema, schema, freedom)

        if other is None:
            unverified.append(pkg)
            continue
        hits = _overlap(moved_touches, other)
        own = _overlap(disk_touches[target], other) if pkg in gained and target in disk_touches else []
        if hits:
            msg = f"stop    order   {schema}: {pkg} touches {', '.join(hits)} the moved layer touches - the fold order would change the result"
            stops.append((pkg, hits, msg))
        elif own:
            stops.append((pkg, own, f"stop    order   {schema}: {pkg} touches {', '.join(own)} the target touches - the target "
                                    f"gains {pkg} as a dependency and folds after it, the result would change"))

    if not stops and not unverified:
        note = (f"note    order   {schema}: {', '.join(between)} fold between the target and the moved layers "
                "and touch nothing the moved layers touch - order-independent")
        return note, [], []
    return None, stops, unverified


_TEXT_SUFFIXES = {".js", ".cs", ".json"}


def _package_texts(ctx: _Ctx, pkg: str) -> list:
    """[(resolved file, relative path, text)] of a package's .js / .cs / .json files outside obj / Bin / Autogenerated, read once
    per context: a merge-plan over a client workspace asks for the same package once per schema it plans (S27-T09 review)."""
    if pkg not in ctx.texts:
        root, out = ctx.folders[pkg], []
        for f in sorted(root.rglob("*")):
            if f.suffix.lower() not in _TEXT_SUFFIXES or not f.is_file():
                continue
            rel = f.relative_to(root)
            if any(part in ("obj", "Bin", "bin", "Autogenerated") for part in rel.parts):
                continue
            try:
                out.append((f.resolve(), rel.as_posix(), f.read_text(encoding="utf-8-sig", errors="replace")))
            except OSError:
                continue
        ctx.texts[pkg] = out
    return ctx.texts[pkg]


def _references_from_below(ctx: _Ctx, schema: str, disk: list, contents: dict, target: str) -> list[str]:
    """`conflict reference from below: <Pkg>/<path> uses <Schema>.<Column> (added by <Pkg2>'s layer)` for every file of a package
    that does not depend on the target (the removed layers' own packages included) naming a column a removed layer adds: after an
    upward merge that column lives in the top package, out of that file's reach. The merged schema's own layer folders are skipped.
    shortcut: columns only and by whole word (`<Name>` or `<Name>Id`) in .js / .cs / .json files; page elements and Classic
    methods are not followed - add them when a merge of pages meets one."""
    added = {name: p for p in (x.package for x in disk) if p != target and "error" not in contents[p]
             for name, *_ in contents[p]["columns"] if name}
    if not added:
        return []
    skip = {x.folder.resolve() for x in disk if x.folder is not None}
    word = re.compile(r"\b(" + "|".join(re.escape(n) for n in sorted(added, key=len, reverse=True)) + r")(?:Id)?\b")
    out = []
    for pkg in sorted(ctx.folders):
        if pkg == target or target in ctx.reach.get(pkg, set()):
            continue  # the top itself, or a package that depends on it: the column is still in reach
        for f, rel, text in _package_texts(ctx, pkg):
            if any(s in f.parents for s in skip):
                continue
            for name in sorted({m.group(1) for m in word.finditer(text)}):
                out.append(f"conflict reference from below: {pkg}/{rel} uses {schema}.{name} (added by {added[name]}'s layer)")
    return out


def merge_plan(workspace: Path | str, schemas: list[str] | None = None, env=None, limit: int = DEFAULT_LIMIT, offset: int = 0,
               direction: str = "up", *, order: str = "strict") -> tuple[str, int]:
    """(text, conflicts): the plan of every schema replaced by more than one package (or of `schemas`), then
    `<M> schemas, <L> layers to remove, <C> conflicts`. `env` takes the layer order from the site."""
    ctx = _context(workspace)
    if schemas:
        wanted = {s.lower() for s in schemas}
        keys = sorted(k for k in ctx.keys if k[0].lower() in wanted)
        missing = [s for s in schemas if s.lower() not in {k[0].lower() for k in keys}]
    else:
        keys, missing = sorted(k for k, n in ctx.keys.items() if n > 1), []
    plans = [plan_schema(ctx, workspace, name, manager, env, direction=direction, order=order) for name, manager in keys]
    body = [f"{name}: no copy in the workspace" for name in missing] + [line for plan in plans for line in plan["lines"]]
    merged = [p for p in plans if p["layers"] > 1]
    skipped = sum(1 for p in merged if p["skipped"])
    conflicts = sum(len(p["conflicts"]) + len(p.get("order_stops") or ()) for p in merged)
    last = (f"{len(merged)} schemas, {sum(p['remove'] for p in merged)} layers to remove, {conflicts} conflicts"
            + (f", {skipped} without a {'single top' if direction == 'up' else 'common lowest'} package" if skipped else ""))
    return "\n".join(cut(body, limit, offset=offset, paged=True) + [last]), conflicts


# --------------------------------------------------------------------------- #
# The merge of an object (T04)
# --------------------------------------------------------------------------- #

# The lines that say whose layer this is: the schema UId, its package, the events process; from one layer only.
IDENTITY = {"MetaData.Schema.UId", "MetaData.Schema.A5", "MetaData.Schema.B6", "MetaData.Schema.B8", "MetaData.Schema.D36.A3",
            "MetaData.Schema.EG1.UId", "MetaData.Schema.EG1.A2", "MetaData.Schema.EG1.A5", "MetaData.Schema.EG1.B8", "MetaData.Schema.EG1.BK8"}
PACKAGE_UID = "MetaData.Schema.B6"
DEFINITION_IDENTITY = {"MetaData.Schema.B7", "MetaData.Schema.D8", "MetaData.Schema.HD1"}
OBJECT = "EntitySchemaManager"
NOT_MERGED = {"process", "dcm"}  # kinds the plan counts and refuses
REFERENCES_FK_SQL = """select tc.table_name::text "table", kcu.column_name::text "column"
from information_schema.table_constraints tc
join information_schema.key_column_usage kcu on kcu.constraint_name = tc.constraint_name
join information_schema.referential_constraints rc on rc.constraint_name = tc.constraint_name
join information_schema.constraint_column_usage ccu on ccu.constraint_name = tc.constraint_name
where tc.constraint_type = 'FOREIGN KEY' and ccu.table_name = 'SysSchema' and ccu.column_name = 'Id' and rc.delete_rule = 'NO ACTION'
order by 1, 2"""
LAYER_IDS_SQL = """select s."Id"::text "id", p."Name"::text "package" from "SysSchema" s join "SysPackage" p on p."Id" = s."SysPackageId"
where s."Name" = {schema} and s."ManagerName" = {manager} and p."Name" in ({packages})"""


def _q(text: str) -> str:
    return "'" + text.replace("'", "''") + "'"


def platform_drops(op: str, path: str) -> bool:
    """What EntitySchemaManager.ActualizeSchemaDifferencePackage ignores in every layer but the last (story README fact 3)."""
    return op == "+" and "EG1" in path and "C2" in path or op == "-" and "D20.FA" in path


def merged_diff(layers: list[Layer], source: Layer, package_uid: str, renames: dict[str, str] | None = None, drops=platform_drops,
                drop=()) -> str:
    """One diff from the layers' diffs in fold order (fact 2): the identity lines of `source` only, B6 = the target package,
    the lines the platform drops left out of every layer but the top, and each scalar property (`=` or `+` on a path without
    `[...]` and a non-container value) kept once with the top layer's value at its first occurrence (unless a `-` resets it).
    `renames` maps the UIds of the removed layers and of their packages to the merged layer's and the target's: a column keeps
    CreatedInSchemaUId / ModifiedInSchemaUId / CreatedInPackageId (A3 / A4 / A5) of a layer that no longer exists otherwise.
    `drop`: (package, path) lines a column decision leaves out."""
    from ..workspace import parse_diff

    identity = IDENTITY if source.replacing else IDENTITY | DEFINITION_IDENTITY
    swap = re.compile("|".join(map(re.escape, renames)), re.I) if renames else None
    out = []
    scalar_at: dict[str, int] = {}
    drop = {(p, path.lower()) for p, path in drop}
    for x in layers:
        for op, path, value in parse_diff(read_text(x.folder / "metadata.json")[0]):
            if (x.package, path.lower()) in drop:
                continue
            if path in identity and x is not source or drops and x is not layers[-1] and x.replacing and drops(op, path):
                continue
            if path == PACKAGE_UID:
                value = json.dumps(package_uid)
            elif swap:
                value = swap.sub(lambda m: renames[m.group(0).lower()], value)
            line = f"{op} {path}" + (f" {value}" if value else "")
            if op == "-":
                scalar_at.pop(path, None)
            elif op in ("=", "+") and value and "[" not in path and not value.lstrip().startswith(("{", "[")):
                if path in scalar_at:
                    out[scalar_at[path]] = line
                    continue
                scalar_at[path] = len(out)
            out.append(line)
    if not any(line.startswith(f"= {PACKAGE_UID} ") for line in out):  # every designer layer has it; a hand-made one may not
        out.insert(1 if out else 0, f"= {PACKAGE_UID} {json.dumps(package_uid)}")
    return "\r\n".join(out)


def references(env, schema: str, packages: list[str], manager: str = OBJECT) -> list[str]:
    """`references: <table>.<column> <n> rows point at <package>'s <Schema>` for every NO ACTION foreign key to SysSchema.Id
    that holds a layer's row (T01: such a row makes the install of the removal fail whole)."""
    ids = {r["id"]: r["package"] for r in env.sql(LAYER_IDS_SQL.format(schema=_q(schema), manager=_q(manager),
                                                                        packages=", ".join(_q(p) for p in packages)))}
    if not ids:
        return []
    keys = ", ".join(_q(i) for i in ids)
    parts = [f'select \'{r["table"]}.{r["column"]}\' "ref", "{r["column"]}"::text "id", count(*)::text "n" from "{r["table"]}" '
             f'where "{r["column"]}" in ({keys}) group by "{r["column"]}"' for r in env.sql(REFERENCES_FK_SQL)]
    hits = env.sql("\nunion all ".join(parts)) if parts else []
    # the schema's own strings, bodies and resource checksum go with it (D100: 31 SysLocalizableValue rows were Caption,
    # Parameters.*.Caption, SvgImage; 8.3.2: a user task's SysPackageResourceChecksum row)
    own = ("SysLocalizableValue.SysSchemaId", "SysSchemaContent.SysSchemaId", "SysPackageResourceChecksum.SysSchemaId")
    return [f"references: {h['ref']} {h['n']} rows point at {ids.get(h['id'], h['id'])}'s {schema}" for h in hits
            if int(h.get("n") or 0) and h["ref"] not in own]


def _resources(layers: list[Layer], schema: str, folder: Path, suffix: str = "Entity",
               rule_winners: dict[str, str | None] | None = None):
    """The layers' resource files merged key by key, the upper layer winning; None when no layer has any."""
    from ..resources import Resources

    rule_winners = rule_winners or {}

    def decided_uid(key):
        parts = key.lower().split(".")
        return parts[2] if len(parts) > 3 and parts[:2] == ["addonconfig", "rules"] else None

    merged, found = Resources(folder), folder.is_dir()
    if rule_winners:
        merged.remove(lambda key: decided_uid(key) in rule_winners)
    for x in layers:
        own = x.folder.parent.parent / "Resources" / f"{schema}.{suffix}"
        if not own.is_dir():
            continue
        found = True
        r = Resources(own)
        for culture, items in r.cultures.items():
            for key, value in items.items():
                if rule_winners and rule_winners.get(decided_uid(key), x.package) != x.package:
                    continue
                merged.set(key, value, [culture])
                if r.attrs.get(culture, {}).get(key):
                    merged.attrs.setdefault(culture, {})[key] = r.attrs[culture][key]
    return merged if found else None


def _object_files(order: list[Layer], source: Layer, schema: str, folder: Path, package_uid: str, renames: dict, notes: list,
                  drop=()) -> tuple[dict, list]:
    """The merged object's files: one diff, descriptor and .cs of the UId source, properties of the top layer."""
    writes: dict[Path, tuple[str, bool]] = {}
    meta, bom = read_text(source.folder / "metadata.json")
    writes[folder / "metadata.json"] = (merged_diff(order, source, package_uid, renames, drop=drop) + ("\r\n" if meta.endswith(("\n", "\r\n")) else ""), bom)
    for name, frm in (("descriptor.json", source), ("properties.json", order[-1] if source.replacing else source), (f"{schema}.cs", source)):
        if (frm.folder / name).is_file():
            writes[folder / name] = read_text(frm.folder / name)
    return writes, []


def _merge(workspace: Path | str, schema: str, target: str | None, env, apply: bool, manager: str, kinds: set[str], build, suffix: str,
           stop_filter=None, only: set[str] | None = None, direction: str = "up", decide=None,
           choices: dict[str, str] | None = None, *, across_branches: bool = False,
           order: str = "strict", site_layers: list[dict] | None = None) -> tuple[str, int]:
    """The shared run of a merge: the plan, the stops, `references`, the UId rule, `DependsOn`, resources merged key by key, the
    deletes of the other layers, `--apply`. `build(order, source, schema, folder, package_uid, renames, notes)` gives the kind's
    files and its own stops; `stop_filter(conflict line)` says which plan conflicts stop this kind (default: all)."""
    import shutil

    from ..files import write_text
    from ..schema import Descriptor
    from .package_merge import LAYER_CHOICES, _entry, decision_errors

    ctx = _context(workspace)
    plan = plan_schema(ctx, workspace, schema, manager, env, target, only, direction,
                       across_branches=across_branches, order=order, site_layers=site_layers)
    lines, stops, notes = list(plan["lines"]), [], []
    offered = {key: LAYER_CHOICES for c in plan["conflicts"] if (key := _decision_id(schema, c))}
    patch_folds = plan.get("rule_patch_folds", {})
    if choices is not None:
        optional = {f"rule:{schema}:{uid}": ("upper", "lower") for uid in patch_folds}
        choices = {key: choice for key, choice in choices.items() if key.split(":")[1:2] == [schema]}  # one file serves the whole campaign
        if cell_id := next((key for key in choices if key.startswith("cell:")), None):
            return "\n".join(lines + [f"stopped: cell decisions are no longer taken (T35): remove {cell_id} - nothing written"]), 1
        if only:  # a per-branch fold offers a subset of the schema's conflicts; the rest of its decisions wait for the other branch
            spare = [key for key in choices if key not in offered and key not in optional]
            choices = {key: choice for key, choice in choices.items() if key not in spare}
            if spare:
                lines.append(f"  decisions not needed by this fold: {len(spare)}")
        errors = decision_errors(choices, optional | offered)
        if errors:
            return "\n".join(lines + errors + [f"stopped: {len(errors)} decisions - nothing written"]), 1
        lines += [f"decided {key}: {choice}" for key, choice in choices.items()]
        if any(choice == "skip" and not key.startswith("rule:") for key, choice in choices.items()):
            return "\n".join(lines + [f"skipped {schema} (decision)"]), 0
        decide = lambda key, options: choices.get(key)
    rule_choices = {key.rsplit(":", 1)[1]: choice for key, choice in (choices or {}).items() if key.startswith("rule:")}
    for uid, (_, patches) in patch_folds.items():
        if rule_choices.get(uid) == "upper":
            del rule_choices[uid]
        elif rule_choices.get(uid) == "lower":
            prefix = f"  note    rule    {schema}: {uid} "
            lines = [line for line in lines if not line.startswith(prefix)]
            lines.append(f"  rule {uid}: lower - the patches of {', '.join(patches)} left out")
    if plan["layers"] < 2:
        other = plan_schema(ctx, workspace, schema, "", env, target, only, direction)  # another manager: say what it is instead of "nothing to merge"
        if other["layers"] > 1 and other["kind"] not in kinds:
            if other["kind"] == "related-page":
                return "\n".join(other["lines"] + [
                    "stopped: related page is stored as an add-on. The Classic fold requires a client schema body - nothing written"
                ]), 1
            return "\n".join(other["lines"] + [f"{schema} is a {other['kind']}: merge writes objects, pages and rule add-ons only"]), 1
        return "\n".join(lines), 1 if only and direction == "down" else 0
    if plan["kind"] not in kinds and not plan["skipped"]:
        if plan["kind"] == "related-page":
            stops.append("related page is stored as an add-on. The Classic fold requires a client schema body")
        else:
            stops.append(f"{schema} is a {plan['kind']}: merge writes objects, pages and rule add-ons only")
    if plan["skipped"]:
        stops.append("no target; name one with --target")
    offline_strict = env is None and order == "strict"
    order = plan.get("order", [])
    definition = bool(order) and not order[0].replacing
    if decide and choices is None and "rules" in kinds:  # merge-package asks per conflict, as for elements and cells
        for conflict in plan["conflicts"]:
            key = _decision_id(schema, conflict)
            if key and key.startswith("rule:") and (choice := decide(key, ("upper", "lower"))):
                rule_choices[key.rsplit(":", 1)[1]] = choice
    resolved_rules = {f"rule:{schema}:{uid}" for uid in rule_choices}
    blocking = [c for c in plan["conflicts"] if (stop_filter is None or stop_filter(c))
                and _decision_id(schema, c) not in resolved_rules]
    elements = {}
    if decide:
        for conflict in plan["conflicts"]:
            match = re.match(r"conflict element (.+?) \(", conflict)
            if match:
                name = match[1]
                choice = decide(f"element:{schema}:{name}", ("upper", "lower"))
                if choice:
                    elements[name] = choice
                    if conflict in blocking:
                        blocking.remove(conflict)
                elif choices is None and conflict not in blocking:
                    blocking.append(conflict)
            if definition and conflict.startswith("conflict method "):
                name = _PAGE_CONFLICT.match(conflict)[2]
                if not decide(f"method:{schema}:{name}", ("upper", "lower")):
                    blocking.append(conflict)
    drops = []  # what the column and insert decisions leave out of the fold
    for conflict, by_choice in plan.get("at", {}).items():
        choice = decide(_decision_id(schema, conflict), ("upper", "lower")) if decide else None
        if choice in by_choice:
            drops += by_choice[choice]
            if conflict in blocking:
                blocking.remove(conflict)
    stops +=[f"{len(blocking)} conflicts"] if blocking else []
    if offline_strict and any(x.siblings for x in order):
        stops.append("siblings: their order is a guess without the site; run with -e")
    if plan.get("order_stops"):
        for _, _, msg in plan["order_stops"]:
            stops.append(msg.split(": ", 1)[1])
    checked_order = plan["kind"] in ("page", "classic", "related-page", "object", "rules") and bool(
        plan.get("order_note") or plan.get("order_stops") or plan.get("order_unverified"))
    unverified = plan["order_unverified"] if checked_order else plan.get("between")
    if unverified:
        stops.append(f"a layer on the site only folds after the target: {', '.join(unverified)}; "
                     "the merge would put the removed layers' lines before it")
    if env is not None and not stops:
        files = [x.package for x in layers_in_order(workspace, schema, None, manager)
                 if (not only or x.package in only) and (x.replacing or (definition and x.package == target))]
        if files != [x.package for x in order]:
            lines.append(f"  order: the site folds {' > '.join(x.package for x in order)}; the files say {' > '.join(files)}; the site's is used")
    whole = [x.package for x in order if read_text(x.folder / "metadata.json")[0].lstrip().startswith("{")
             and not (plan["kind"] == "rules" and x is order[0] and definition)]  # a rule add-on's own copy is JSON (S59-T30)
    if whole:
        stops.append(f"a layer stores the whole schema, not a diff: {', '.join(whole)}")
    target = plan["target"]
    removed = [x for x in order if x.package != target]
    retained, rule_winners = {}, {}
    if env is not None and not stops and "skip" not in rule_choices.values():
        refs = references(env, schema, [x.package for x in removed], manager)
        lines += [f"  {r}" for r in refs]
        stops += [f"{len(refs)} references"] if refs else []
        if not refs:
            lines.append(f"  references: none to the {len(removed)} layers removed")
    if stops:
        return "\n".join(lines + [f"stopped: {'; '.join(stops)} - nothing written"]), 1

    root = Path(workspace)
    pkg = ctx.folders[target]
    source = next((x for x in order if x.package == target), order[-1])  # the UId rule
    package_uid = _descriptor(pkg / "descriptor.json").get("UId")
    if not package_uid:
        return "\n".join(lines + [f"stopped: {target}/descriptor.json has no UId - nothing written"]), 1
    folder = pkg / "Schemas" / schema
    renames = {}
    for x in order:
        if x is not source:
            renames[x.uid.lower()] = source.uid
        if x.package != target:
            renames[(_descriptor(ctx.folders[x.package] / "descriptor.json").get("UId") or "").lower()] = package_uid
    renames.pop("", None)
    args = (order, source, schema, folder, package_uid, renames, notes)
    drop_kw = {"drop": drops} if drops else {}
    if rule_choices:
        writes, kind_stops = build(*args, rule_choices=rule_choices, retained=retained, rule_winners=rule_winners,
                                   patch_folds=patch_folds)
    elif decide and manager == CLIENT:
        writes, kind_stops = build(*args, elements, decide, prefer_choices=choices is not None, **drop_kw)
    else:
        writes, kind_stops = build(*args, **drop_kw)
    if "skip" in rule_choices.values():
        removed = [x for x in removed if x.package not in retained]
        if env is not None and not kind_stops:
            refs = references(env, schema, [x.package for x in removed], manager) if removed else []
            lines += [f"  {r}" for r in refs]
            kind_stops.extend(refs)
        for path, content in retained.values():
            writes[path] = content
    lines += [f"  {n}" for n in notes]
    if kind_stops:
        return "\n".join(lines + [f"  conflict {s}" for s in kind_stops] + [f"stopped: {len(kind_stops)} conflicts - nothing written"]), 1
    res = _resources(order, schema, pkg / "Resources" / f"{schema}.{suffix}", suffix, rule_winners)
    if res is not None:
        writes.update(res.files())
    gains = plan["gains"]
    if gains:
        entries = {}
        for x in order:
            if x.package == target:
                continue
            for d in _descriptor(ctx.folders[x.package] / "descriptor.json").get("DependsOn") or []:
                entries.setdefault(d["Name"], d)
        desc = Descriptor(pkg / "descriptor.json")
        data = desc.data
        desc.set("DependsOn", (data.get("DependsOn") or []) + [entries[g] for g in gains])
        writes[pkg / "descriptor.json"] = (desc.text, read_text(pkg / "descriptor.json")[1])
    for branch in plan["branch_roots"]:
        path = ctx.folders[branch] / "descriptor.json"
        desc = Descriptor(path)
        desc.set("DependsOn", (desc.data.get("DependsOn") or []) + [_entry(_descriptor(pkg / "descriptor.json"))])
        writes[path] = (desc.text, read_text(path)[1])
    deletes = [p for x in removed for p in (x.folder, x.folder.parent.parent / "Resources" / f"{schema}.{suffix}") if p.exists()]

    def rel(p: Path) -> str:
        try:
            return p.relative_to(root).as_posix()
        except ValueError:
            return p.as_posix()
    lines += [f"write {rel(p)}" for p in writes] + [f"delete {rel(p)}" for p in deletes]
    if apply:
        for p, (text, b) in writes.items():
            write_text(p, text, b)
        for p in deletes:
            shutil.rmtree(p)
    lines.append(f"{'merged' if apply else 'would merge'} {schema} into {target}: {len(order)} layers -> {1 + len(retained)}"
                 + ("" if apply else " (dry run; --apply writes)"))
    return "\n".join(lines), 0


def merge_object(workspace: Path | str, schema: str, target: str | None = None, env=None, apply: bool = False,
                 only: set[str] | None = None, direction: str = "up", choices=None, *, across_branches: bool = False,
                 order: str = "strict", decide=None, site_layers: list[dict] | None = None) -> tuple[str, int]:
    """(text, exit code): the replacing layers of one object collapsed into one layer of the target package. Prints the plan,
    then the files it writes and deletes; writes them only with `apply`. Exit 1 (nothing written) on a conflict, siblings
    without `env`, a layer that stores a whole schema, or a site row that still points at a layer to remove."""
    return _merge(workspace, schema, target, env, apply, OBJECT, {"object"}, _object_files, "Entity", only=only, direction=direction, choices=choices, decide=decide,
                  across_branches=across_branches, order=order, site_layers=site_layers)


# --------------------------------------------------------------------------- #
# The merge of a page (T05)
# --------------------------------------------------------------------------- #

CLIENT = "ClientUnitSchemaManager"
DIFF_SECTIONS = ("SCHEMA_VIEW_CONFIG_DIFF", "SCHEMA_VIEW_MODEL_CONFIG_DIFF", "SCHEMA_MODEL_CONFIG_DIFF")
CLASSIC_KEYED = ("attributes", "messages", "details", "mixins", "modules", "rules", "businessRules")


def js_string_list(text: str) -> list[str]:
    """A JS array literal of strings (single or double quotes, a trailing comma) as a list; ValueError names the fault."""
    body = text.strip()
    if not (body.startswith("[") and body.endswith("]")):
        raise ValueError(f"is not an array literal: {body[:40]!r}")
    out, i, body = [], 0, body[1:-1].strip()
    while i < len(body):
        quote = body[i]
        if quote not in "'\"":
            raise ValueError(f"has an item that is not a quoted string: {body[i:i + 30]!r}")
        end = i + 1
        while end < len(body) and body[end] != quote:
            end += 2 if body[end] == "\\" else 1
        if end >= len(body):
            raise ValueError(f"has an unterminated string: {body[i:i + 30]!r}")
        out.append(body[i + 1:end])
        i = end + 1
        while i < len(body) and body[i].isspace():
            i += 1
        if i < len(body):
            if body[i] != ",":
                raise ValueError(f"has no comma after {out[-1]!r}")
            i += 1
            while i < len(body) and body[i].isspace():
                i += 1
    return out


def _merge_deps(layers: list[tuple[str, list[str], list[str]]]) -> tuple[list[str], list[str], str]:
    """define()'s modules and the function's parameter names over the layers, bottom first: (modules, names, "") or
    ([], [], why) when a module would need a name the merged list cannot give it at its position."""
    deps, names = list(layers[0][1]), list(layers[0][2])
    for package, ds, ns in layers[1:]:
        for i, dep in enumerate(ds):
            name = ns[i] if i < len(ns) else None
            if dep in deps:
                have = names[deps.index(dep)] if deps.index(dep) < len(names) else None
                if name and have and name != have:
                    return [], [], f"module {dep} is `{have}` below and `{name}` in {package}"
                if name and not have:
                    return [], [], f"module {dep} has no parameter below and `{name}` in {package}"
                continue
            if name and name in names:
                return [], [], f"parameter `{name}` names two modules ({deps[names.index(name)]}, {dep} in {package})"
            if name and len(names) != len(deps):
                return [], [], f"module {dep} of {package} needs the parameter `{name}`, after a module without one"
            deps.append(dep)
            if name:
                names.append(name)
    return deps, names, ""


def _render_list(items: list[str], close_indent: str, nl: str, open_: str, close: str) -> str:
    if not items:
        return open_ + close
    return open_ + nl + ("," + nl).join(close_indent + "\t" + it.strip() for it in items) + nl + close_indent + close


def _closing_indent(raw: str, default: str = "\t\t") -> str:
    tail = raw.rstrip()
    line = tail[tail.rfind("\n") + 1:]
    return re.match(r"[ \t]*", line).group(0) if "\n" in tail else default


def absorb(ops: list[dict]) -> list[dict]:
    """The operations of several layers as one array the Shell folds the same way: a `merge`, `move` or `remove` of an element
    an earlier operation of the array inserted is folded into that `insert` (merge: its values deep-merged; move: its parent,
    property and index; remove: the insert and its own children's inserts dropped, or the properties removed). Verified on the
    test site: in one viewConfigDiff the Shell does not apply a merge to an element the same array inserts - the label of the
    earlier insert stayed - while the designer never writes such a pair."""
    from ..page.fold import _deep

    out: list[dict] = []
    for op in ops:
        name, kind = op.get("name"), op.get("operation")
        hit = next((o for o in out if o.get("operation") == "insert" and o.get("name") == name), None) if name else None
        if hit is None or kind not in ("merge", "move", "remove"):
            out.append(json.loads(json.dumps(op)))
            continue
        if kind == "merge":
            _deep(hit.setdefault("values", {}), op.get("values") or {})
        elif kind == "move":
            for key in ("parentName", "propertyName", "index"):
                if key in op:
                    hit[key] = op[key]
        elif op.get("properties"):
            for prop in op["properties"]:
                (hit.get("values") or {}).pop(prop, None)
        else:
            gone = {name}
            while True:
                more = {o.get("name") for o in out if o.get("operation") == "insert" and o.get("parentName") in gone} - gone
                if not more:
                    break
                gone |= more
            out = [o for o in out if o.get("name") not in gone]
    return out


def _element_owners(groups: list, choices: dict | None) -> dict[str, int]:
    owners = {}
    for index, group in enumerate(groups):
        for op in group:
            name = op.get("name")
            choice = (choices or {}).get(name)
            if op.get("operation") in CHANGING_OPS and choice:
                if choice == "upper" or name not in owners:
                    owners[name] = index
    return owners


def _drop_placements(order: list[Layer], groups: list, drop: list, notes: list) -> list:
    """The viewConfigDiff groups without what cell and insert decisions leave out: an element with its children, or properties of a merge."""
    groups, gone = json.loads(json.dumps(groups)), set()
    packages = [x.package for x in order]
    for pkg, name, props in drop:
        if props is None:
            gone.add(name)
            notes.append(f"element {name}: {pkg}'s insert left out (decision)")
            continue
        for op in groups[packages.index(pkg)]:
            if op.get("name") == name and op.get("operation") == "merge":
                for prop in props:
                    *path, leaf = prop.split(".")
                    node = op.get("values")
                    for key in path:
                        node = node.get(key) if isinstance(node, dict) else None
                    if isinstance(node, dict):
                        node.pop(leaf, None)
        notes.append(f"element {name}: {pkg}'s {', '.join(props)} left out (decision)")
    while True:
        more = {op.get("name") for g in groups for op in g if op.get("operation") == "insert" and op.get("parentName") in gone} - gone
        if not more:
            break
        gone |= more
    return [[op for op in g if op.get("name") not in gone] for g in groups]


def _freedom_files(order: list[Layer], source: Layer, schema: str, folder: Path, package_uid: str, renames: dict, notes: list, elements=None, decide=None, prefer_choices=False,
                  drop=()):
    from ..page.fold import top_members
    from ..page.schema import PageSchema

    pages = [PageSchema(x.folder.parent.parent, schema) for x in order]
    stops = []
    if any(p.mobile for p in pages):
        stops.append("a mobile page: its body is not written back")
    objform = [x.package for x, p in zip(order, pages) if {"SCHEMA_VIEW_MODEL_CONFIG", "SCHEMA_MODEL_CONFIG"} & set(p.sections)]
    if objform:
        stops.append(f"viewModelConfig / modelConfig as objects, not diffs: {', '.join(objform)}")
    base = pages[0]
    for sec in DIFF_SECTIONS:
        groups = [p.sections[sec].value if sec in p.sections else [] for p in pages]
        if drop and sec == "SCHEMA_VIEW_CONFIG_DIFF":
            groups = _drop_placements(order, groups, drop, notes)
        owners = _element_owners(groups, elements) if sec == "SCHEMA_VIEW_CONFIG_DIFF" else {}
        ops = [op for i, group in enumerate(groups) for op in group
               if owners.get(op.get("name"), i) == i or op.get("operation") not in CHANGING_OPS]
        if sec == "SCHEMA_VIEW_CONFIG_DIFF":
            ops = absorb(ops)
        if sec in base.sections:
            base.sections[sec].value = ops
        elif ops:
            stops.append(f"{order[0].package} has no {sec} section to hold the upper layers' operations")
    raws = [p.raw_sections() for p in pages]
    layer_deps = []
    for x, r in zip(order, raws):
        args = r.get("SCHEMA_ARGS", "()").strip()
        try:
            modules = js_string_list(r.get("SCHEMA_DEPS", "[]"))
        except ValueError as e:
            stops.append(f"{x.package} {schema}: SCHEMA_DEPS {e}")
            continue
        layer_deps.append((x.package, modules, [a.strip() for a in args[1:-1].split(",") if a.strip()]))
    deps, names, why = _merge_deps(layer_deps) if len(layer_deps) == len(order) else ([], [], "")
    if why:
        stops.append(why)
    if stops:
        return {}, stops
    text = base.render_body()
    nl = base.body_newline
    handlers = [src for p in pages for _, src in p.handlers()]
    keyed = {}
    for sec in ("SCHEMA_CONVERTERS", "SCHEMA_VALIDATORS"):
        members: dict[str, tuple[str, str]] = {}
        for x, r in zip(order, raws):
            for key, src in top_members(r.get(sec, "{}")):
                if key in members:
                    notes.append(f"{sec[7:-1].lower()} {key}: {x.package}'s kept, {members[key][0]}'s dropped")
                members[key] = (x.package, src)
        keyed[sec] = [src for _, src in members.values()]
    rendered = {"SCHEMA_DEPS": json.dumps(deps), "SCHEMA_ARGS": "(" + ", ".join(names) + ")",
                "SCHEMA_HANDLERS": _render_list(handlers, _closing_indent(raws[0].get("SCHEMA_HANDLERS", "")), nl, "[", "]")}
    for sec, items in keyed.items():
        rendered[sec] = _render_list(items, _closing_indent(raws[0].get(sec, "")), nl, "{", "}")
    for sec, value in rendered.items():
        marker = f"/**{sec}*/"
        if marker in text:
            text = re.sub(re.escape(marker) + r".*?" + re.escape(marker), lambda m, v=value, k=marker: k + v + k, text, count=1, flags=re.S)
    writes = {folder / f"{schema}.js": (text, base.body_bom)}
    writes.update(_page_common(order, source, schema, folder, package_uid, renames))
    return writes, []


def _page_common(order: list[Layer], source: Layer, schema: str, folder: Path, package_uid: str, renames: dict) -> dict:
    """metadata.json (the layers' diffs concatenated, the source's identity), descriptor of the source, properties of the
    top, the .less files of every layer one after another (the cascade keeps the layer order)."""
    writes = {}
    meta, bom = read_text(source.folder / "metadata.json")
    writes[folder / "metadata.json"] = (merged_diff(order, source, package_uid, renames, drops=None) + ("\r\n" if meta.endswith(("\n", "\r\n")) else ""), bom)
    for name, frm in (("descriptor.json", source), ("properties.json", order[-1] if source.replacing else source)):
        if (frm.folder / name).is_file():
            writes[folder / name] = read_text(frm.folder / name)
    less = [read_text(x.folder / f"{schema}.less") for x in order if (x.folder / f"{schema}.less").is_file()]
    if less:
        writes[folder / f"{schema}.less"] = ("\r\n".join(t.rstrip() for t, _ in less) + "\r\n", less[0][1])
    return writes


def _classic_params(cs) -> tuple[int, int] | None:
    m = re.search(r"\bdefine\s*\(", cs.masked)
    fn = re.compile(r"\bfunction\b").search(cs.masked, m.end()) if m else None
    if not fn:
        return None
    a = cs.masked.find("(", fn.end())
    return (a + 1, cs.masked.find(")", a)) if a >= 0 else None


def _relative(src: str) -> str:
    """A member's source as the writer takes it: the lines after the first relative to the closing line's indent."""
    lines = src.replace("\r\n", "\n").split("\n")
    base = re.match(r"[ \t]*", lines[-1]).group(0) if len(lines) > 1 else ""
    return "\n".join([lines[0]] + [ln[len(base):] if ln.startswith(base) else ln.lstrip() for ln in lines[1:]])


def _classic_files(order: list[Layer], source: Layer, schema: str, folder: Path, package_uid: str, renames: dict, notes: list, elements=None, decide=None, prefer_choices=False):
    from ..classicui.schema import ClassicSchema, _close
    from ..page.fold import fold_method

    pages = [ClassicSchema(x.folder.parent.parent, schema) for x in order]
    stops = []

    def params(p):
        span = _classic_params(p)
        return [a.strip() for a in p.body[span[0]:span[1]].split(",") if a.strip()] if span else []
    deps, names, why = _merge_deps([(x.package, list(p.dependencies), params(p)) for x, p in zip(order, pages)])
    if why:
        return {}, [why]
    cs = pages[0]
    if schema.endswith("RelatedPage"):
        supported = set(CLASSIC_KEYED) | {"diff", "methods"}
        base_sections = {key: cs.body[a:b].strip() for key, (a, b) in cs.sections.items() if key not in supported}
        for layer, page in zip(order, pages):
            if not page.sections:
                stops.append(f"{layer.package}: related page has no literal return object for the Classic fold")
            for key, (a, b) in page.sections.items():
                if key not in supported and page.body[a:b].strip() != base_sections.get(key):
                    stops.append(f"{layer.package}: related page section {key} is outside the Classic fold")
        if stops:
            return {}, stops
    for dep in deps:
        cs.add_dependency(dep)
    span = _classic_params(cs)
    if span and names != params(cs):
        cs._splice(span[0], span[1], ", ".join(names))
    owner = {m["name"]: order[0].package for m in cs.methods()}
    if elements:
        groups = [p.diff_operations() for p in pages]
        winners = _element_owners(groups, elements)
        start = cs._section("diff")
        close = _close(cs.masked, start) - 1
        cs._splice(start + 1, close, ", ".join(op["source"] for op in groups[0]
                   if winners.get(op.get("name"), 0) == 0 or op.get("operation") not in CHANGING_OPS))
    else:
        winners = {}
    for index, (x, up) in enumerate(zip(order[1:], pages[1:]), 1):
        items = [op["source"] for op in up.diff_operations()
                 if winners.get(op.get("name"), index) == index or op.get("operation") not in CHANGING_OPS]
        if items:
            a = cs._section("diff")
            close = _close(cs.masked, a) - 1
            inner = cs.body[a + 1:close]
            indent = cs._indent_at(close) + cs._unit
            nl = cs._nl
            if inner.strip():
                end = a + 1 + len(inner.rstrip())
                cs._splice(end, end, "".join("," + nl + indent + it for it in items))
            else:
                cs._splice(a + 1, close, nl + ("," + nl).join(indent + it for it in items) + nl + cs._indent_at(close))
        for sec in CLASSIC_KEYED:
            at = up.sections.get(sec)
            if not at or up.masked[at[0]] != "{":
                continue
            for key, ka, va, vb in up._members(at[0]):
                had = key in cs.entries(sec)
                cs._set_member(cs._section(sec), key, up.body[va:vb], quoted=up.body[ka] in "\"'")
                if had:
                    notes.append(f"{sec} {key}: {x.package}'s kept")
        for m in up.methods():
            name = m["name"]
            if name not in owner:
                cs.add_method(name, _relative(up.method(name)))
                owner[name] = x.package
                continue
            merged, why = (fold_method(cs.method(name), up.method(name)) if source.replacing
                           else (None, "both the definition and the replacing layer supply a body"))
            if decide and (prefer_choices or merged is None):
                choice = decide(f"method:{schema}:{name}", ("upper", "lower"))
                if choice == "upper":
                    cs.replace_method(name, _relative(up.method(name)))
                    owner[name] = x.package
                if choice:
                    continue
            if merged is None:
                stops.append(f"method {name} ({owner[name]} > {x.package}): {why}")
                continue
            cs.replace_method(name, _relative(merged))
            owner[name] += f" > {x.package}"
            notes.append(f"method {name}: folded {owner[name]}")
    if stops:
        return {}, stops
    writes = {folder / f"{schema}.js": (cs.body, cs.body_bom)}
    writes.update(_page_common(order, source, schema, folder, package_uid, renames))
    return writes, []


def _page_stops(conflict: str, env) -> bool:
    """Which plan conflicts stop a page merge: an element changed in two layers only without the site's order; a method in two
    layers and its callParent lines never (the fold decides, and says why it cannot); anything else always."""
    if conflict.startswith("conflict element "):
        return env is None or " (insert, " in conflict  # a merge over an insert of the same fold: the order does not settle it
    return not conflict.startswith(("conflict method ", "conflict callParent "))


def merge_page(workspace: Path | str, schema: str, target: str | None = None, env=None, apply: bool = False,
               only: set[str] | None = None, direction: str = "up", decide=None, choices=None, *, across_branches: bool = False,
               order: str = "strict", site_layers: list[dict] | None = None) -> tuple[str, int]:
    """(text, exit code): the replacing layers of one page (Freedom or Classic) as one layer of the target package, the same run
    as merge_object. Freedom: the three diff arrays concatenated in fold order, the handlers one after another, converters and
    validators by key (the upper wins). Classic: the diff arrays concatenated, the keyed sections by key, a method in two layers
    folded pairwise bottom up (the upper body with the lower body in place of its callParent)."""
    from ..page.fold import is_freedom

    page_layers = [x for x in layers_in_order(workspace, schema, env, CLIENT, site_layers=site_layers)
                   if x.replacing and x.folder is not None and (not only or x.package in only)]
    classic = bool(page_layers) and not is_freedom(page_layers[0].folder, schema)
    return _merge(workspace, schema, target, env, apply, CLIENT, {"page", "classic", "related-page"}, _classic_files if classic else _freedom_files,
                  "ClientUnit", stop_filter=lambda c: _page_stops(c, env), only=only, direction=direction, decide=decide, choices=choices,
                  across_branches=across_branches, order=order, site_layers=site_layers)


# --------------------------------------------------------------------------- #
# The merge of a business-rule add-on (S59-T05)
# --------------------------------------------------------------------------- #

ADDON = "AddonSchemaManager"


def _select_rules(order: list[Layer], layers: list, source: Layer, choices: dict[str, str],
                  retained: dict, target: Path, winners: dict[str, str | None], notes: list[str],
                  patch_folds: dict) -> list[str]:
    """Select complete rule diffs and keep skipped diffs under their original layer UIds."""
    from ..files import dump_json
    from ..rules.merge import RULE_IDENTITY, _BASE_OP_RE, inspect_rule_layer
    from ..rules.model import RULES_PATH

    def rule_uid(row):
        _, path, _, rule, _ = row
        if rule is not None:
            return str(rule.get("UId", "")).lower()
        match = _BASE_OP_RE.match(path)
        return match[1].lower() if match else None

    def select(storage, keep_uid, keep_other, definitions=frozenset()):
        for row in storage.ops:
            rule = row[3]
            uid = rule_uid(row)
            if row[:2] == ["~", RULES_PATH]:
                members = json.loads(row[2])
                selected = [uid for uid in members if keep_uid(uid.lower())]
                if selected:
                    yield row if selected == members else [*row[:2], dump_json(selected), None, None]
            elif uid is not None and (keep_uid(uid) or (rule is not None and uid in definitions)):
                yield row
            elif uid is None and keep_other(row[1]):
                yield row

    by_package = {pkg: {uid for row in st.ops if (uid := rule_uid(row)) in choices} for pkg, st in layers}
    info = {pkg: inspect_rule_layer(st) for pkg, st in layers}
    definitions = set()
    for uid, choice in choices.items():
        if uid in patch_folds and choice == "lower":
            winners[uid] = patch_folds[uid][0]
            continue
        owners = [pkg for pkg, _ in layers if uid in by_package[pkg]]
        if choice == "skip":
            winners[uid] = source.package if source.folder == target else None
        else:
            own_layers = [pkg for pkg in owners if any(rule_id == uid for rule_id, _, _ in info[pkg]["own_rules"])]
            # An operation below an insertion already addresses the inherited rule.
            if own_layers and owners[0] not in own_layers:
                own_layers = []
            candidates = owners
            if len(own_layers) == 1:
                definitions.add(uid)
                owner = own_layers[0]
                if len(owners) > 1 and uid not in info[owner]["edited_uids"] and uid not in info[owner]["removed"]:
                    candidates = [pkg for pkg in owners if pkg != owner]
            winner = candidates[-1 if choice == "upper" else 0]
            if len(own_layers) > 1 and winner not in own_layers:
                return [f"rule {uid}: the selected layer edits a rule defined in a discarded layer: {', '.join(own_layers)}"]
            if any(uid in layer["removed"] for layer in info.values()) and any(
                uid in layer["edited_uids"] or any(rule_id == uid for rule_id, _, _ in layer["own_rules"])
                for layer in info.values()
            ):
                operation = "removal" if uid in info[winner]["removed"] else "edit"
                notes.append(f"decided rule {uid}: kept the {operation} from {winner}")
            winners[uid] = winner

    for layer, (pkg, storage) in zip(order, layers):
        kept = {uid for uid in by_package[pkg] if choices[uid] == "skip" and layer.folder != target}
        if kept:
            if layer is source:
                return ["a skipped rule needs the same layer UId as the merge target"]
            path = layer.folder / "metadata.json"
            original, bom = read_text(path)
            leftover = type(storage)(original, "\r\n" if "\r\n" in original else "\n")
            leftover.ops = list(select(storage, kept.__contains__, RULE_IDENTITY.__contains__))
            retained[pkg] = (path, (leftover.render(), bom))
        discarded = {uid for uid, winner in winners.items() if winner != pkg}
        storage.ops = list(select(storage, lambda uid: uid not in discarded, lambda path: True, definitions))
    return []


def _rules_files(order: list[Layer], source: Layer, schema: str, folder: Path, package_uid: str, renames: dict, notes: list,
                 rule_choices=None, retained=None, rule_winners=None, patch_folds=None) -> tuple[dict, list]:
    """The merged rule add-on's files: one diff metadata.json, descriptor of the UId source, properties of the top layer."""
    from ..rules.merge import merge_rule_layers
    from ..rules.storage import load_storage

    source_meta, bom = read_text(source.folder / "metadata.json")
    nl = "\r\n" if "\r\n" in source_meta else "\n"
    layers = [(x.package, load_storage(read_text(x.folder / "metadata.json")[0], nl)) for x in order]
    dropped = frozenset()
    if rule_choices and not source.replacing:
        # shortcut: over an own add-on only `lower` is built (the own add-on stands, the edits are left out); build
        # `upper` when a campaign needs one
        if set(rule_choices.values()) != {"lower"}:
            return {}, ["rule decisions over the parent's own add-on are built for `lower` only: skip the add-on or fold "
                        "the layers above first"]
        dropped = frozenset(rule_choices)
    elif rule_choices:
        stops = _select_rules(order, layers, source, rule_choices, retained, folder, rule_winners, notes, patch_folds)
        if stops:
            return {}, stops
    merged_text, _rule_notes, stops = merge_rule_layers(layers, order.index(source), package_uid, nl=nl, dropped=dropped)
    if stops:
        return {}, [s.removeprefix("conflict ") for s in stops]
    writes: dict[Path, tuple[str, bool]] = {folder / "metadata.json": (merged_text, bom)}
    for name, frm in (("descriptor.json", source), ("properties.json", order[-1] if source.replacing else source)):
        if (frm.folder / name).is_file():
            writes[folder / name] = read_text(frm.folder / name)
    return writes, []


def merge_rules(workspace: Path | str, schema: str, target: str | None = None, env=None, apply: bool = False,
                only: set[str] | None = None, direction: str = "up", choices=None, *, across_branches: bool = False,
                 order: str = "strict", site_layers: list[dict] | None = None, decide=None) -> tuple[str, int]:
    """(text, exit code): the replacing layers of one business-rule add-on collapsed into one layer of the target package,
    the same run as merge_object and merge_page. Own rules are unioned, base-rule line diffs concatenate in fold order,
    enabled/disabled takes the upper layer's state, and duplicate own UIds, removed+edited rules or same-line base-rule
    edits stop the merge."""
    return _merge(workspace, schema, target, env, apply, ADDON, {"rules"}, _rules_files, "Addon", only=only, direction=direction, choices=choices, decide=decide,
                  across_branches=across_branches, order=order, site_layers=site_layers)


def merge_schema(workspace: Path | str, schema: str, target: str | None = None, env=None, apply: bool = False,
                 only: set[str] | None = None, direction: str = "up", decide=None,
                 decisions: Path | str | None = None, *, across_branches: bool = False,
                 order: str = "strict", site_layers: list[dict] | None = None) -> tuple[str, int]:
    """merge_object, merge_page or merge_rules, by the manager of the schema's copies in the workspace."""
    ctx = _context(workspace)
    from .package_merge import _decisions

    choices = _decisions(decisions) if decisions is not None else None
    managers = {m for (name, m), n in ctx.keys.items() if name.lower() == schema.lower() and n}
    if CLIENT in managers and OBJECT not in managers:
        return merge_page(workspace, schema, target, env, apply, only, direction, decide, choices, across_branches=across_branches, order=order, site_layers=site_layers)
    if ADDON in managers and OBJECT not in managers and CLIENT not in managers:
        return merge_rules(workspace, schema, target, env, apply, only, direction, choices, across_branches=across_branches, order=order, site_layers=site_layers,
                           decide=decide)
    return merge_object(workspace, schema, target, env, apply, only, direction, choices, across_branches=across_branches, order=order, decide=decide, site_layers=site_layers)
