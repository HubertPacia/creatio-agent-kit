"""Apply the rules of one target from a dev DSL file."""

from __future__ import annotations

import json
import re
import shutil
from pathlib import Path
from tempfile import TemporaryDirectory

from ..data.binding import object_columns
from ..describe.lint import TASK_KEY, TASK_KEY_FORMS
from ..entity.hierarchy import load_base
from ..expressions.conditions import Column, Setting, Sys, operand
from ..environment import _run_clio
from ..files import read_text
from ..platform_version import stamp
from ..resources import Resources
from ..toon import cells, read_file
from ..workspace import Workspace
from .actions import ACTIONS, ENTITY, PAGE
from .builder import RuleBuilder
from .schema import MANAGERS, RuleSchema

VERBS = ("required", "optional", "readonly", "editable", "show", "hide", "set", "filter")
ASSIGNMENT = re.compile(r"""([^\s=]+)=("(?:\\.|[^"\\])*"|'[^']*'|[^\s"']+)(?=\s|$)""")
FILTER = re.compile(r"([A-Za-z][A-Za-z0-9_]*)\s+by\s+([A-Za-z][A-Za-z0-9_]*)(?:\s+via\s+([A-Za-z][A-Za-z0-9_]*))?")
FILTER_FORM = "filter <Column> by <Column> [via <Column>]"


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
        raise ValueError(f"use {FILTER_FORM}; for a static filter use rules.py add --spec with a static-filter spec")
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


def _actions(text: str, builder: RuleBuilder, *, when: str = "") -> list[dict]:
    actions = []
    for piece in text.split(" | "):
        verb, _, rest = piece.strip().partition(" ")
        if verb not in VERBS:
            raise ValueError(f"unknown action verb {verb!r}" if verb else "actions are required")
        action_type = "filter-lookup" if verb == "filter" else verb
        if builder.kind not in ACTIONS[action_type].kinds:
            raise ValueError(f"action {verb!r} is not available on a {builder.kind} rule")
        if verb == "filter":
            actions.append(_filter(rest, when, builder))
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
    for hit in ws.find(target, MANAGERS[PAGE]):
        props = hit["dir"] / "properties.json"
        if props.is_file() and json.loads(read_text(props)[0])["Properties"].get("SchemaType") == "AngularSchema":
            pages.append(hit)
    if bool(entities) == bool(pages):
        raise ValueError(f"row 1: expected one target kind for {target!r} (object or Freedom UI page)")
    return (ENTITY, entities[0]) if entities else (PAGE, pages[0])


def _content(node):
    """Compare stored rule content without the generated identities of metadata nodes."""
    if isinstance(node, dict):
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


def _update(rs: RuleSchema, rows: list[list[str]]) -> list[str]:
    existing = {rs.caption(rule) or rule["BR3"]: rule for rule in rs.rules if not rule.get("BR5")}
    seen = set()
    lines = []
    builder = rs.builder()
    for number, row in enumerate(rows, 2):
        try:
            caption, when, actions, _ = cells(row, 4)
            if not caption or caption in seen:
                raise ValueError("caption is required and must be unique in the file")
            seen.add(caption)
            spec = {"caption": caption, "when": when, "actions": _actions(actions, builder, when=when)}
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
            raise ValueError(f"row {number}: {exc}") from exc
    errors = rs.errors()
    if errors:
        raise ValueError("\nstop: ".join(errors))
    return lines + [f"note rule {caption} not in the file" for caption in existing if caption not in seen]


def apply_file(package: Path, path: Path, *, workspace: Path, dry_run: bool, env: str | None,
               project: str | Path | None = None) -> list[str]:
    """Apply one target's rules after a successful local build and validation."""
    blocks = read_file(path)
    if len(blocks) != 1:
        raise ValueError("expected exactly one target block")
    head, *rows = blocks[0]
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
        lines = _update(rs, rows)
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
        lines = _update(rs, rows)
        if not dry_run:
            rs.save()
            for source in staged.rglob("*"):
                if source.is_file() and source.parent != staged:
                    dest = package / source.relative_to(staged)
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copyfile(source, dest)
        return lines
