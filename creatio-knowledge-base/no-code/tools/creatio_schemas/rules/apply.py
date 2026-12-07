"""Apply the rules of one target from a dev DSL file."""

from __future__ import annotations

import json
import re
import shutil
from pathlib import Path
from tempfile import TemporaryDirectory

from ..data.binding import object_columns
from ..describe.columns_resolve import unknown_column
from ..describe.lint import TASK_KEY, TASK_KEY_FORMS
from ..entity.hierarchy import load_base
from .. import filters
from ..expressions.conditions import Column, Const, Null, Setting, Sys, operand, parse
from ..environment import _run_clio
from ..files import dump_json, is_uid, read_text
from ..platform_version import stamp
from ..resources import Resources
from ..toon import cells, read_file
from ..workspace import Workspace
from .actions import ACTIONS, ENTITY, PAGE
from .builder import RuleBuilder, when_conditions
from .model import T_SET_FILTER
from .schema import MANAGERS, RuleSchema

VERBS = ("required", "optional", "readonly", "editable", "show", "hide", "set", "filter")
ASSIGNMENT = re.compile(r"""([^\s=]+)=("(?:\\.|[^"\\])*"|'[^']*'|[^\s"']+)(?=\s|$)""")
FILTER = re.compile(r"([A-Za-z][A-Za-z0-9_]*)\s+by\s+([A-Za-z][A-Za-z0-9_]*)(?:\s+via\s+([A-Za-z][A-Za-z0-9_]*))?")
FILTER_FORM = "filter <Column> by <Column> [via <Column>]"
STATIC_FILTER = re.compile(r"([A-Za-z][A-Za-z0-9_]*)\s+where\s+(.+)")


def _value(raw: str):
    value = operand(raw)
    if isinstance(value, Sys):
        return {"sys": value.name}
    if isinstance(value, Column):
        return {"attr": value.path}
    if isinstance(value, Setting):
        return {"setting": value.code}
    if not value.quoted and (raw in ("true", "false", "null") or re.fullmatch(r"-?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?", raw)):
        try:
            return json.loads(raw)
        except ValueError:
            pass
    return value.text


def _filter(text: str, when: str, builder: RuleBuilder) -> dict:
    match = FILTER.fullmatch(text.strip())
    if not match:
        raise ValueError(f"use {FILTER_FORM} or filter <Column> where <condition>")
    if when:
        raise ValueError("filter rows have no condition")
    column, source, by = match.groups()
    if by is None:
        lookup = builder.type_of(column)[1]
        reference = builder.type_of(source)[1]
        if not lookup or not reference:
            raise ValueError("filter-lookup: both columns must be lookups with known reference schemas")
        workspace = builder.workspace
        base = load_base(builder.package, lookup)
        columns = {c["A2"]: c for c in base["schema"].get("D2", [])} if base else {}
        columns.update(object_columns(workspace, lookup))
        label = f"filter {column} by {source}"
        explicit = f"{label} via <Column>"
        if not base and not workspace.find(lookup, MANAGERS[ENTITY]):
            raise ValueError(f"{label}: {lookup}'s columns are unknown here - write {explicit} "
                             f"or run objects.py base <package> {lookup} --env <env> first")
        matches = sorted(name for name, c in columns.items() if workspace.ref_name(c.get("S4")) == reference)
        if not matches:
            raise ValueError(f"{label}: {lookup} has no column that references {reference}")
        if len(matches) > 1:
            raise ValueError(f"{label}: {lookup} has multiple columns that reference {reference}: "
                             f"{', '.join(matches)} - write {explicit}")
        by = matches[0]
    return {"type": "filter-lookup", "column": column, "source": source, "by": by}


def _static_filter(match: re.Match, builder: RuleBuilder) -> dict:
    column, condition = match.groups()
    _, root = builder.type_of(column)
    if not root:
        raise ValueError(f"static filter: {column} needs a lookup with a known reference schema")
    conditions = parse(condition)
    if not conditions:
        raise ValueError("static filter: where needs a condition")
    for item in conditions:
        if isinstance(item.right, Sys):
            raise ValueError("static filter: a system value (sys:...) is not a filter operand; use a constant or a lookup row name")
        if not isinstance(item.right, (Const, Null)):
            raise ValueError("static filter: use a constant or a lookup row name as the filter operand")

    def lookup(ref, value):
        if is_uid(value):
            return value, value
        return builder.lookup_id(ref, value), value

    stored = filters.build(root, filters.parse_conditions(condition), builder.workspace.columns, lookup=lookup)
    return {"type": "static-filter", "column": column, "filter": filters.load(stored)}


def _actions(text: str, builder: RuleBuilder, *, when: str = "") -> list[dict]:
    actions = []
    for piece in text.split(" | "):
        verb, _, rest = piece.strip().partition(" ")
        if verb not in VERBS:
            raise ValueError(f"unknown action verb {verb!r}" if verb else "actions are required")
        static = STATIC_FILTER.fullmatch(rest.strip()) if verb == "filter" else None
        action_type = ("static-filter" if static else "filter-lookup") if verb == "filter" else verb
        if builder.kind not in ACTIONS[action_type].kinds:
            raise ValueError(f"action {verb!r} is not available on a {builder.kind} rule")
        if verb == "filter":
            actions.append(_static_filter(static, builder) if static else _filter(rest, when, builder))
            continue
        if not rest.strip():
            raise ValueError(f"{verb} needs columns")
        if verb == "set":
            values = {}
            while rest.strip():
                match = ASSIGNMENT.match(rest.lstrip())
                if not match:
                    raise ValueError("set needs Column=value assignments")
                column, raw = match.groups()
                values[column] = _value(raw)
                rest = rest.lstrip()[match.end():]
            actions.append({"type": verb, "values": values})
        else:
            actions.append({"type": verb, "items": rest.split()})
    return actions


def _target(ws: Workspace, target: str) -> tuple[str, dict]:
    entities = ws.find(target, MANAGERS[ENTITY])
    pages = []
    classic = False
    for hit in ws.find(target, MANAGERS[PAGE]):
        props = hit["dir"] / "properties.json"
        schema_type = json.loads(read_text(props)[0])["Properties"].get("SchemaType") if props.is_file() else None
        if schema_type == "AngularSchema":
            pages.append(hit)
        elif schema_type in ("EditViewModelSchema", "GridDetailViewModelSchema", "ModuleViewModelSchema"):
            classic = True
    if classic and not entities and not pages:
        raise ValueError("row 1: Classic business rules are BusinessRules in the page schema: pages.py rules (S28)")
    if bool(entities) == bool(pages):
        raise ValueError(f"row 1: expected one target kind for {target!r} (object or Freedom UI page)")
    return (ENTITY, entities[0]) if entities else (PAGE, pages[0])


def _content(node):
    """Compare stored rule content without the generated identities of metadata nodes."""
    if isinstance(node, dict):
        if node.get("JI0") == T_SET_FILTER:
            raw = node["BRA3"].get("BVE1")
            group = filters.load(raw)
            if group and group.get("className") == "Terrasoft.FilterGroup" and isinstance(group.get("items"), dict):
                # The filter codec generates fresh keys for each build. Keep item order and compare the stored values.
                group = {k: v for k, v in group.items() if k not in ("key", "items")} | {
                    "items": [{k: v for k, v in item.items() if k != "key"} for item in group["items"].values()]
                }
                node = dict(node, BRA3=dict(node["BRA3"], BVE1=group))
        return {k: _content(v) for k, v in node.items() if k != "UId" or "JI0" not in node}
    if isinstance(node, list):
        return [_content(item) for item in node]
    return node


def _generated_content(parent: dict, children: list[dict]) -> list[dict]:
    if not children:
        return []
    action_positions = {action["UId"]: index for index, action in enumerate(parent["BR1"][0]["BRC2"])}
    prefix = f"Autogenerated_{parent['UId']}_"
    return [_content(dict(child, BR3=child["BR3"].removeprefix(prefix),
                          BR5="parent", BR6=action_positions.get(child.get("BR6")))) for child in children]


def _page_order(rs: RuleSchema, captions: list[str]) -> bool:
    """Reorder the rules named in the file within their metadata slots."""
    desired = [rs.rule(caption)["UId"] for caption in captions]
    selected = set(desired)

    def reordered(uids):
        replacements = iter(desired)
        return [next(replacements) if uid in selected else uid for uid in uids]

    if rs.replacing:
        storage = rs.storage
        order = storage._order()
        if order:
            uids = json.loads(order[2])
            uids.extend(uid for uid in desired if uid not in uids)
            updated = reordered(uids)
            if updated != json.loads(order[2]):
                order[2] = dump_json(updated)
                return True
            return False
        slots = [i for i, op in enumerate(storage.ops) if op[3] and op[3]["UId"] in selected]
        by_uid = {storage.ops[i][3]["UId"]: storage.ops[i] for i in slots}
        updates = [by_uid[uid] for uid in desired]
        if updates == [storage.ops[i] for i in slots]:
            return False
        for i, op in zip(slots, updates):
            storage.ops[i] = op
        return True

    rules = rs.rules
    by_uid = {rule["UId"]: rule for rule in rules}
    updated = [by_uid[uid] for uid in reordered(by_uid)]
    if updated == rules:
        return False
    rules[:] = updated
    return True


def _check_columns(rs: RuleSchema, builder: RuleBuilder, when: str, actions: list[dict]) -> None:
    """Every column a rule names must be on the target; on a page only the `when` attributes are checked. An object the workspace
    does not see whole (a replacing copy) cannot be judged and is left alone."""
    ctx = builder.ctx
    if not ctx.complete:
        return
    pool = set(ctx.attributes) | set(ctx.paths) | set(ctx.paths.values()) | set(ctx.elements or ())
    names = [n for c in when_conditions(when) for n in (c["left"], c.get("attr"))]
    for a in actions if builder.kind == ENTITY else ():  # a page's action items are elements, many from its parent or template
        names += a.get("items", []) + list(a.get("values", {})) + [v["attr"] for v in a.get("values", {}).values() if isinstance(v, dict) and "attr" in v]
        names += [a[k] for k in ("column", "source") if k in a]
    for name in dict.fromkeys(n.split(".")[0] for n in names if n):
        if name not in pool:
            raise unknown_column(rs.target, name, pool)


def _update(rs: RuleSchema, rows: list[list[str]], no_resolve: bool = False) -> list[str]:
    existing = {rs.caption(rule) or rule["BR3"]: rule for rule in rs.rules if not rule.get("BR5")}
    seen = set()
    captions = []
    lines, stops = [], []
    builder = rs.builder()
    for number, row in enumerate(rows, 2):
        try:
            if getattr(row, "sub", None):
                raise ValueError("indented rows have no meaning in a rules file")
            caption, when, actions, _ = cells(row, 4)
            if not caption or caption in seen:
                raise ValueError("caption is required and must be unique in the file")
            seen.add(caption)
            captions.append(caption)
            spec = {"caption": caption, "when": when, "actions": _actions(actions, builder, when=when)}
            if not no_resolve:
                _check_columns(rs, builder, when, spec["actions"])
            old = existing.get(caption)
            if old is None:
                rs.add(spec)
                lines.append(f"+ rule {caption}")
            else:
                (built, _), *children = builder.build(dict(spec, name=old["BR3"]))
                old_children = [rule for rule in rs.rules if rule.get("BR5") == old["UId"]]
                if (_content(old) == _content(built)
                        and _generated_content(old, old_children) == _generated_content(built, [r for r, _ in children])):
                    lines.append(f"= rule {caption}")
                else:
                    rs.replace(old["UId"], spec)
                    lines.append(f"~ rule {caption}")
        except (ValueError, LookupError) as exc:
            stops.append(f"row {number}: {exc}")
    if stops:
        raise ValueError("\nstop: ".join(stops))
    errors = rs.errors()
    if errors:
        raise ValueError("\nstop: ".join(errors))
    if rs.kind == PAGE and _page_order(rs, captions):
        lines.append(f"~ rule order: {', '.join(captions)}")
    return lines + (["note columns not checked"] if no_resolve else []) + [f"note rule {caption} not in the file" for caption in existing if caption not in seen]


def apply_file(package: Path, path: Path, *, workspace: Path, dry_run: bool, env: str | None,
               project: str | Path | None = None, no_resolve: bool = False) -> list[str]:
    """Apply one target's rules after a successful local build and validation."""
    blocks = read_file(path)
    if len(blocks) != 1:
        raise ValueError("expected exactly one target block")
    head, *rows = blocks[0]
    if getattr(head, "sub", None):
        raise ValueError("row 1: indented rows have no meaning in a rules file")
    try:
        target, comment = cells(head, 2)
    except ValueError as exc:
        raise ValueError(f"row 1: {exc}") from exc
    if not TASK_KEY.match(comment):
        raise ValueError(f"row 1: target comment must start with a task key ({TASK_KEY_FORMS})")
    package, workspace = package.resolve(), workspace.resolve()
    ws = Workspace(package)
    packages = workspace / "packages" if (workspace / "packages").is_dir() else workspace
    if packages != ws.root:
        other = Workspace(packages / package.name)
        ws.schemas = ws.schemas + other.schemas
    kind, hit = _target(ws, target)
    target = hit["name"]
    name = target + RuleSchema.SUFFIX
    if (package / "Schemas" / name).exists():
        rs = RuleSchema(package, name)
        if rs.kind != kind or rs.target_uid != hit["base"]:
            raise ValueError(f"row 1: {name} binds to a different target")
        rs._workspace = ws
        lines = _update(rs, rows, no_resolve)
        if not dry_run and any(line.startswith(("+ ", "~ ")) for line in lines):
            rs.save()
        return lines

    if not project:
        candidates = (workspace / "project.json", workspace.parent / "project.json")
        project = next((p for p in candidates if p.is_file()), None)
    site_version = None
    if not project and env:
        code, output = _run_clio(["get-info", "-e", env])
        start = output.find("{")
        if code or start < 0:
            raise ValueError("could not read the site version from clio get-info")
        site_version = json.loads(output[start:], strict=False).get("coreVersion")
        if not site_version:
            raise ValueError("clio get-info did not return the site version")
    version = stamp(site_version, project)
    with TemporaryDirectory() as tmp:
        staged = Path(tmp) / package.name
        staged.mkdir()
        shutil.copyfile(package / "descriptor.json", staged / "descriptor.json")
        rs = RuleSchema.create(staged, target, target_uid=hit["base"], kind=kind,
                               caption=f"{hit['caption']} (Business rules)", **version)
        # Use the real context and lookup bindings, keeping the output paths in the staging directory.
        rs.resources = Resources.empty(rs.resources.folder, ws.cultures_of(target) or ["en-US"])
        rs.resources.set("Caption", f"{hit['caption']} (Business rules)")
        rs._workspace = ws
        rs.package = package
        lines = _update(rs, rows, no_resolve)
        if not dry_run:
            rs.save()
            for source in staged.rglob("*"):
                if source.is_file() and source.parent != staged:
                    dest = package / source.relative_to(staged)
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copyfile(source, dest)
        return lines
