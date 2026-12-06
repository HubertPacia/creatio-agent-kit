"""`merge-package` (S27-T03): one child package folded into its parent.

    merge_package(workspace, child, parent, env=None, apply=False) -> (text, exit code)

A schema the child replaces and the parent holds is a layer merge through the S24 / S59 engines (`merge_schema` with
`only={child, parent}`), in the story's order: objects, then pages, then rules.
Bindings of the same table with the same key columns merge into the parent's binding.
Other items the child holds move as they are, the UId kept: its own schemas (objects, pages, processes, DCM, user tasks,
source code), a replacing layer the parent does not have, SQL scripts, unpaired data bindings, `Files/cs`. Every other package of the
workspace that depends on the child is redirected to the parent; the parent gains what the child depended on and it does not
reach. The child keeps its descriptor.json and nothing else.

Verified on the test site (S27-T03): installing the parent with a schema the child holds moves that SysSchema row to the parent -
the same `Id` and UId, the table and its rows untouched - and the child installed without it afterwards leaves it there. Pushing
the child first would delete the schema (S24-T01), so the parent goes first. `push-pkg` does not change an installed package's
dependencies (S24-T05): the `depends` lines are written into the descriptors, the site needs them applied on its own.
"""

from __future__ import annotations

import copy
import json
import os
import re
import shutil
from pathlib import Path
from xml.etree import ElementTree

from ..data import DataBinding
from ..data.merge import binding_identity, merge_bindings
from ..files import decode_text, newline_of, read_text, write_text
from ..text import mask
from .lint import sql_backward_compatible
from .package_csharp import scan_csharp
from .merge import CLIENT, _context, _descriptor, merge_schema

ORDER = {"object": 0, "page": 1, "classic": 1, "related-page": 1, "rules": 2}  # the story's order of layer merges: objects, pages, then rules
STOP_RE = re.compile(r"^stopped: (.*) - nothing written$", re.M)
ORDER_NOTE_RE = re.compile(r"^\s*(note    order   .+)$", re.M)
ORDER_STOP_RE = re.compile(r"^\s*(stop    order   ([^:]+): (\S+) touches .+)$", re.M)


def _kind(package: Path, name: str) -> str:
    from .core import kind_of, open_item
    try:
        return kind_of(open_item(package, name))
    except Exception:  # an unreadable schema still moves; its kind is only a label here
        return "schema"


def _schemas(package: Path) -> dict[str, dict]:
    out = {}
    for path in sorted((package / "Schemas").glob("*/descriptor.json")):
        try:
            d = _descriptor(path)
        except (OSError, ValueError, KeyError):
            d = {}
        out[path.parent.name] = d
    return out


def _row(word: str, kind: str, name: str, rest: str) -> str:
    return f"{word:<8}{kind:<8}{name:<28} {rest}".rstrip()


def _decisions(path: Path | str | None) -> dict[str, str]:
    if path is None:
        return {}
    entries = json.loads(read_text(Path(path))[0])
    if not isinstance(entries, list):
        raise ValueError("decisions: expected a JSON array")
    choices = {}
    for entry in entries:
        if not isinstance(entry, dict) or not all(isinstance(entry.get(key), str)
                                                  for key in ("id", "choice", "by", "on", "why")):
            raise ValueError("decisions: expected string id, choice, by, on and why")
        if entry["id"] in choices:
            raise ValueError(f'decisions: duplicate id {entry["id"]}')
        choices[entry["id"]] = entry["choice"]
    return choices


LAYER_CHOICES = ("upper", "lower", "skip")


def decision_errors(choices: dict[str, str], offered: dict[str, tuple[str, ...]]) -> list[str]:
    errors = []
    for stop_id, choice in choices.items():
        if stop_id not in offered:
            errors.append(f"stop    decisions: unknown id {stop_id}  [decisions:{stop_id}:unknown-id]")
        elif choice not in offered[stop_id]:
            errors.append(f"stop    decisions: choice {choice} not offered for {stop_id}"
                          f"  [decisions:{stop_id}:choice-not-offered]")
    return errors


def _text(path: Path) -> str | None:
    raw = path.read_bytes()
    try:
        if raw.startswith((b"\xff\xfe", b"\xfe\xff")):
            return raw.decode("utf-16")
        if any(byte < 32 and byte not in (9, 10, 13) for byte in raw):
            return None
        return decode_text(raw, path)[0]
    except UnicodeError:
        return None


def _unknown_client_body(package: Path, name: str) -> str | None:
    path = package / "Schemas" / name / f"{name}.js"
    body = read_text(path)[0] if path.is_file() else ""
    code = mask(body)
    for match in re.finditer(r"(?:(?P<quote>['\"])(?:viewConfigDiff|diff)(?P=quote)|\b(?:viewConfigDiff|diff))\s*(?P<colon>:)", body):
        if code[match.start()] != " " and re.match(r":\s*\[", code[match.start("colon"):]):
            return None
    return " ".join(body.split())[:40]


def _project_items(path: Path) -> set[tuple[str, str]]:
    """Read source and reference includes from a package project."""
    items = set()
    for item in ElementTree.parse(path).iter():
        kind = item.tag.rsplit("}", 1)[-1]
        include = item.get("Include")
        if kind in ("Compile", "Reference", "PackageReference") and include:
            items.add((kind, include))
    return items


def _merge_entity_props(child_bytes: bytes, parent_bytes: bytes, child: str, parent: str) -> tuple[int, bytes]:
    """Union generated entity items when the rest of both props files agrees."""
    roots, groups, items = [], [], []
    for raw in (parent_bytes, child_bytes):
        root = ElementTree.fromstring(raw, parser=ElementTree.XMLParser(
            target=ElementTree.TreeBuilder(insert_comments=True, insert_pis=True)))
        namespace = root.tag.rpartition("}")[0] + "}" if "}" in root.tag else ""
        group, = [item for item in root.findall(namespace + "ItemGroup") if item.get("Label") == "Entity Files"]
        if any(item.tag != namespace + "Compile" or not item.get("Include") or len(item)
               or (item.text or "").strip() for item in group):
            raise ValueError("expected generated entity items")
        roots.append(root)
        groups.append(group)
        items.append(list(group))
        del group[:]
        for element in root.iter():
            for attr in ("text", "tail"):
                if not (getattr(element, attr) or "").strip():
                    setattr(element, attr, None)
    if ElementTree.canonicalize(ElementTree.tostring(roots[0]), with_comments=True) != ElementTree.canonicalize(
        ElementTree.tostring(roots[1]), with_comments=True
    ):
        raise ValueError("props differ outside the entity items")

    merged = {item.get("Include"): item for item in items[0]}
    added = 0
    for item in items[1]:
        item.attrib.update({key: value.replace(f"/{child}/", f"/{parent}/") for key, value in item.attrib.items()})
        include = item.get("Include")
        if include not in merged:
            merged[include] = item
            added += 1
    if not added:
        return 0, parent_bytes
    groups[0].extend(merged[include] for include in sorted(merged))
    ElementTree.indent(roots[0])
    original = parent_bytes.decode("utf-8-sig")
    declaration = re.match(r"<\?xml[^?]*\?>\s*", original)
    content = (declaration[0] if declaration else "") + ElementTree.tostring(roots[0], encoding="unicode").replace(
        "\n", newline_of(original))
    content += re.search(r"\s*$", original)[0]
    return added, content.encode("utf-8-sig" if parent_bytes.startswith(b"\xef\xbb\xbf") else "utf-8")


def _entry(desc: dict, replaced: dict | None = None) -> dict:
    """A DependsOn entry naming a package, from its own descriptor; `replaced` is the entry it takes the place of (8.3.x keeps its InstallBehavior)."""
    e = {"UId": desc.get("UId", ""), "PackageVersion": desc.get("PackageVersion", ""), "Name": desc.get("Name", "")}
    if desc.get("Type") is not None:
        e["Type"] = desc["Type"]
    if replaced and "InstallBehavior" in replaced:
        e["InstallBehavior"] = replaced["InstallBehavior"]
    return e


def merge_package(workspace: Path | str, child: str, parent: str, env=None, apply: bool = False,
                  decisions: Path | str | None = None, *, proof: bool = False,
                  layer_cache: dict[str, dict[str, list[dict]]] | None = None) -> tuple[str, int]:
    from ..schema import Descriptor
    from ..records import quote

    ctx = _context(workspace)
    if child not in ctx.folders or parent not in ctx.folders:
        missing = [p for p in (child, parent) if p not in ctx.folders]
        return f"no package {', '.join(missing)} in the workspace", 2
    cpkg, ppkg = ctx.folders[child], ctx.folders[parent]
    cdesc, pdesc = _descriptor(cpkg / "descriptor.json"), _descriptor(ppkg / "descriptor.json")
    mine, theirs = _schemas(cpkg), _schemas(ppkg)
    site_layers = {}
    custom_layers = set()
    if env is not None and mine:
        cache = {} if layer_cache is None else layer_cache
        if child not in cache:
            names = ", ".join(f"({quote(name)})" for name in sorted(mine))
            rows = env.sql(
                'select names."name", p."Name" as "package", s."ExtendParent"::text "extendParent", '
                's."ManagerName"::text "manager", p."HierarchyLevel"::text "hl" '
                f'from (values {names}) names("name") '
                'left join "SysSchema" s on s."Name" = names."name" '
                'left join "SysPackage" p on p."Id" = s."SysPackageId"'
            )
            if {row["name"] for row in rows} != mine.keys():
                raise RuntimeError("the package layers query did not return all requested schema names")
            by_name = {name: [] for name in mine}
            for row in rows:
                if row["package"] is not None:
                    by_name[row["name"]].append(row)
            cache[child] = by_name
        site_layers = cache[child]
        custom_layers = {name for name, rows in site_layers.items()
                         if any(row["package"].lower() == "custom" for row in rows)}
    choices = _decisions(decisions)
    lines, notes, layers, moves = [], [], [], []
    stops, offered, kept, bodies, merged_data = {}, {}, set(), {}, []

    def decide(stop_id: str, options: tuple[str, ...]) -> str | None:
        first = stop_id not in offered
        offered[stop_id] = options
        choice = choices.get(stop_id)
        if choice in options:
            if first:
                lines.append(f"decided {stop_id}: {choice}")
            return choice
        return None

    def skip(name: str, path: Path) -> None:
        kept.add(path)
        lines.append(f"skipped {name} (decision)")

    def stop(kind: str, name: str, reason: str, message: str, *,
             manual: bool = False, label: str | None = None, options=None) -> str | None:
        stop_id = f"{kind}:{name}:{reason}"
        choices_here = options if options is not None else (() if manual else ("accept",))
        choice = decide(stop_id, choices_here)
        if choice is None:
            stops[stop_id] = f'{_row("stop", kind, label or name, message)}  [{stop_id}]'
        return choice

    if parent not in ctx.reach.get(child, set()):
        stop("package", child, "not-a-parent", f"{child} does not depend on {parent}: it is not its parent", manual=True)

    for name, d in mine.items():
        kind, manager = _kind(cpkg, name), d.get("ManagerName", "")
        other = theirs.get(name)
        same_manager = other is not None and other.get("ManagerName", "") == manager
        if d.get("ExtendParent") and same_manager and (
            other.get("ExtendParent") or kind in ("object", "page", "classic", "related-page", "rules")
        ):
            if manager == CLIENT:
                shape = _unknown_client_body(cpkg, name)
                if shape is None:
                    shape = _unknown_client_body(ppkg, name)
                if shape is not None:
                    if not other.get("ExtendParent"):
                        if stop(kind, name, "layer-merge", f"body form unknown to the fold ({shape})",
                                options=("skip",)) == "skip":
                            skip(name, cpkg / "Schemas" / name)
                        continue
                    choice = stop("client", name, "unknown-body", f"body form unknown to the fold ({shape})",
                                  options=("upper", "lower", "skip"))
                    if choice == "skip":
                        skip(name, cpkg / "Schemas" / name)
                    elif choice:
                        bodies[name] = choice
                        lines.append(_row("layer", "classic", name, f"-> {parent}   {choice} body"))
                    continue
            if kind not in ORDER:
                if stop(kind, name, "unsupported-layer", f"a {kind} layer in both: its merge is not built (S24-T07 / T06)",
                        options=("skip",)) == "skip":
                    skip(name, cpkg / "Schemas" / name)
                continue
            layers.append((ORDER[kind], kind, name))
            continue
        if other is not None and (same_manager or other.get("UId", "").lower() != d.get("UId", "").lower()):
            choice = stop(kind, name, "name-clash", f"the parent has its own {name} (name clash, "
                                                  f"{'different UId' if other.get('UId', '').lower() != d.get('UId', '').lower() else 'the same UId'})", options=("skip",))
            if choice == "skip":
                skip(name, cpkg / "Schemas" / name)
            continue
        moves.append((kind, name, d))
        uid = d.get("UId", "").lower()
        if not d.get("ExtendParent"):
            third = sorted(p for p, folder in ctx.folders.items() if p not in (child, parent) and any(
                (x.get("Parent") or {}).get("UId", "").lower() == uid and x.get("ExtendParent") for x in _schemas(folder).values()))
            if third:
                notes.append(_row("note", kind, name, f"replaced by {', '.join(third)}: its ParentUId keeps pointing at the moved schema "
                                                      "(the UId does not change)"))
        if env is not None:
            if name in custom_layers:
                stop(kind, name, "custom-layer", "a Custom layer on the site (Custom) for a moved schema")
            if kind == "process":
                runs = env.sql(f'select count(*)::text "n" from "SysProcessLog" where "SysSchemaId" in '
                               f'(select "Id" from "SysSchema" where "UId" = \'{uid}\')')
                n = int((runs or [{"n": "0"}])[0].get("n") or 0)
                if n:
                    notes.append(_row("note", kind, name, f"{n} runs logged: the schema row keeps its Id when the parent is pushed "
                                                          "first, so they stay valid"))

    def items(folder: str, word: str):
        base = cpkg / folder
        for path in sorted(base.iterdir()) if base.is_dir() else []:
            if (ppkg / folder / path.name).exists():
                stop(word, path.name, "path-clash", f"the parent has {folder}/{path.name} too", manual=True)
            else:
                yield path
    scripts = list(items("SqlScripts", "sql"))
    for script in scripts:
        descriptor = script / "descriptor.json"
        parsed = json.loads(read_text(descriptor)[0]) if descriptor.is_file() else {}
        findings = [message for _, _, _, message in sql_backward_compatible(script.name, parsed)]
        lint = f" (lint: {'; '.join(findings)})" if findings else ""
        stop("sql", script.name, "reruns-on-install",
             f"moved scripts run again on install - make it idempotent or delete it after the first install (T07){lint}")
    data, binding_merges = [], {}
    child_data = cpkg / "Data"
    if child_data.is_dir():
        parent_bindings = {}
        try:
            for binding in DataBinding.all(ppkg):
                parent_bindings.setdefault(binding_identity(binding), []).append(binding)
        except (OSError, ValueError, KeyError) as e:
            stop("data", "Data", "parent-bindings", str(e), manual=True)
        for path in sorted(child_data.iterdir()):
            name = f"Data/{path.name}"
            try:
                matches = []
                if (path / "descriptor.json").is_file():
                    binding = DataBinding(cpkg, path.name)
                    matches = parent_bindings.get(binding_identity(binding), [])
                if len(matches) > 1:
                    raise ValueError(f"multiple parent bindings: {', '.join(b.name for b in matches)}")
                if matches:
                    target = copy.deepcopy(matches[0])
                    summary, changes, note = merge_bindings(target, binding)
                    matches[0] = target
                    binding_merges[target.name] = target
                    merged_data.append(path)
                    lines.append(f"merge   data    {name} -> Data/{target.name} {summary}"
                                 + (f"   {changes}" if apply else ""))
                    if note:
                        notes.append(f"note    filter  {note}")
                elif (ppkg / "Data" / path.name).exists():
                    raise ValueError(f"the parent has {name} too (name clash)")
                else:
                    data.append(path)
            except (OSError, ValueError, KeyError) as e:
                if stop("data", name, "binding-merge", str(e), options=("skip",)) == "skip":
                    skip(name, path)
    cs_dir = cpkg / "Files" / "cs"
    cs = sorted(p for p in cs_dir.rglob("*") if p.is_file()) if cs_dir.is_dir() else []
    if cs and pdesc.get("Type") != 1:
        stop("source", "Files/cs", "not-an-assembly", f"{len(cs)} files, and {parent} is not an assembly package")
    clashes = [p for p in cs if (ppkg / "Files" / "cs" / p.relative_to(cs_dir)).exists()]
    for p in clashes:
        stop("source", p.relative_to(cpkg).as_posix(), "path-clash", "the parent has it too", manual=True)
    child_project = cpkg / "Files" / f"{child}.csproj"
    parent_project = ppkg / "Files" / f"{parent}.csproj"
    for proj in (cpkg / "Files").glob("*.csproj") if cs else []:
        if proj == child_project and parent_project.is_file():
            continue
        if re.search(r'<Compile\s+Include="[^"*]*cs[\\/][^"*]+\.cs"', read_text(proj)[0]):
            stop("source", proj.name, "explicit-compile-items", "lists Files/cs files one by one: move them by hand")

    child_code = scan_csharp(cpkg)
    parent_code = scan_csharp(ppkg)
    for name in sorted(child_code.types.keys() & parent_code.types.keys()):
        cfile, cpartial = child_code.types[name]
        pfile, ppartial = parent_code.types[name]
        if cpartial and ppartial:
            notes.append(_row("note", "csharp", f"partial {name} in both: review the members", ""))
        else:
            stop("csharp", name, "defined-in-both", f"defined in both ({cfile}, {pfile})")
    for target in sorted(child_code.bindings.keys() | parent_code.bindings.keys()):
        if child_code.bindings.get(target, 0) + parent_code.bindings.get(target, 0) > 1:
            stop("csharp", target, "duplicate-binding", "twice", label=f"DefaultBinding {target}")

    child_only = ctx.reach.get(child, set()) - ctx.reach.get(parent, set()) - {parent}
    namespaces = {ns for pkg in sorted(child_only & ctx.folders.keys())
                  for ns in scan_csharp(ctx.folders[pkg]).namespaces}
    shared = parent_code.namespaces | child_code.namespaces
    for pkg in sorted(ctx.reach.get(parent, set()) & ctx.folders.keys()):
        shared.update(scan_csharp(ctx.folders[pkg]).namespaces)
    for ns in sorted(child_code.usings & (namespaces - shared)):
        notes.append(_row("note", "csharp", ns, "using is provided only by the child's dependencies"))

    files, merged_props, dropped_projects = [], {}, []
    has_sources = any(p.suffix.lower() == ".cs" for p in cs)
    build_output = {cpkg / "Files" / name: 0 for name in ("obj", "bin")}
    for path in sorted((cpkg / "Files").rglob("*")):
        rel = path.relative_to(cpkg)
        if not path.is_file() or rel.parts[1] == "cs":
            continue
        output = cpkg / "Files" / rel.parts[1]
        if output in build_output and len(rel.parts) > 2:
            build_output[output] += 1
            continue
        dest = ppkg / rel
        if path == child_project and parent_project.is_file():
            try:
                extra_items = _project_items(path) - _project_items(parent_project) if has_sources else set()
            except (OSError, ElementTree.ParseError):
                stop("files", rel.as_posix(), "path-clash", "cannot compare the project items", manual=True)
            else:
                if extra_items:
                    items = ", ".join(f"{kind} {include}" for kind, include in sorted(extra_items))
                    stop("files", rel.as_posix(), "path-clash", f"the parent project lacks {items}", manual=True)
                else:
                    lines.append(f"dropped {rel.as_posix()} (the parent builds {parent_project.relative_to(ppkg).as_posix()})")
                    dropped_projects.append(path)
            continue
        if path == child_project and cdesc.get("Type") == 1:
            dest = parent_project
            if not dest.exists():
                continue
        child_bytes = path.read_bytes() if dest.is_file() else b""
        parent_bytes = dest.read_bytes() if dest.is_file() else None
        if rel.as_posix() == "Files/Directory.Build.props" and parent_bytes is not None:
            try:
                added, content = _merge_entity_props(child_bytes, parent_bytes, child, parent)
            except (ValueError, ElementTree.ParseError):
                pass  # use the existing comparison and stop for other props files
            else:
                if added:
                    merged_props[path] = content
                    lines.append(f"merge   files   {rel.as_posix()} (+{added} entity items)")
                else:
                    merged_props[path] = None
                    lines.append(f"same    files   {rel.as_posix()} (entity items: the parent has them all)")
                continue
        if parent_bytes is not None and parent_bytes in (child_bytes, child_bytes.replace(child.encode(), parent.encode())):
            lines.append(_row("same", "files", rel.as_posix(), f"in {parent}"))
        elif dest.exists() or any(p.is_file() for p in dest.parents if ppkg in p.parents):
            stop("files", rel.as_posix(), "path-clash", "the parent has it too", manual=True)
        elif _text(path) is not None:
            files.append(path)
            lines.append(_row("move", "files", rel.as_posix(), f"-> {parent}"))
    for output, count in build_output.items():
        if count:
            lines.append(f"skipped build output: {output.relative_to(cpkg).as_posix()} ({count} files)")

    reference = re.compile(rf"Files/{re.escape(child)}/|/Files/{re.escape(child)}(?![\w.-])")
    root = Path(workspace)
    for directory, folders, filenames in os.walk(root):
        folders[:] = sorted(folder for folder in folders
                            if folder != ".git" and Path(directory) / folder not in build_output)
        for filename in sorted(filenames):
            path = Path(directory) / filename
            if path.is_symlink() or filename == ".git":
                continue
            body = _text(path)
            if body is not None and reference.search(body.replace(r"\/", "/")):
                rel = path.relative_to(root)
                stop("files", rel.as_posix(), "child-path", f"names Files/{child}/ - the path changes with the move")

    # the layer merges, as a dry run first: a stop of any of them stops the whole package
    def decide_layer(stop_id: str, options: tuple[str, ...]) -> str | None:
        choice = decide(stop_id, LAYER_CHOICES)
        return choice if choice in options else None

    active_layers = []
    for _, kind, name in sorted(layers):
        text, code = merge_schema(workspace, name, parent, env, False, {child, parent}, direction="down", decide=decide_layer,
                                  site_layers=site_layers.get(name))
        collisions = [key for key in offered if key.startswith((f"element:{name}:", f"method:{name}:", f"column:{name}:", f"cell:{name}:",
                                                                f"rule:{name}:"))]
        if any(choices.get(key) == "skip" for key in collisions):
            skip(name, cpkg / "Schemas" / name)
            continue
        order_notes = ORDER_NOTE_RE.findall(text)
        if code:
            why = STOP_RE.search(text)
            order_stops = ORDER_STOP_RE.findall(text)
            order_reasons = {line.split(": ", 1)[1] for line, _, _ in order_stops}
            raw_parts = why.group(1).split("; ") if why else [text.splitlines()[-1]]
            other_reasons = [part for part in raw_parts if part not in order_reasons]
            if order_stops and not other_reasons:
                all_skipped = True
                for line, _, pkg in order_stops:
                    oid = f"order:{name}:{pkg}"
                    if decide(oid, ("skip",)) != "skip":
                        stops[oid] = f"{line}  [{oid}]"
                        all_skipped = False
                if all_skipped:
                    skip(name, cpkg / "Schemas" / name)
                    continue
            else:
                stop_id = f"{kind}:{name}:layer-merge"
                if choices.get(stop_id) == "skip":
                    decide(stop_id, ("skip",))
                    skip(name, cpkg / "Schemas" / name)
                    continue
                for line, _, pkg in order_stops:
                    oid = f"order:{name}:{pkg}"
                    if decide(oid, ("skip",)) != "skip":
                        stops[oid] = f"{line}  [{oid}]"
                reason = "; ".join(other_reasons) if other_reasons else (why.group(1) if why else text.splitlines()[-1])
                pending = [key for key in collisions if choices.get(key) not in offered[key] and (key in choices or not key.startswith("cell:"))]
                if pending:
                    reason += " (" + ", ".join(f"[{key}]" for key in pending) + ")"
                stop(kind, name, "layer-merge", reason, options=("skip",))
            continue
        notes += order_notes
        n = text.splitlines()[0] if text else ""
        m = re.search(r": (\d+) layers?", n)
        lines.append(_row("layer", kind, name, f"-> {parent}   ({m.group(1) if m else '2'} layers: {child}, {parent})   merge"))
        active_layers.append((kind, name))
    for kind, name, d in moves:
        lines.append(_row("move", kind, name, f"-> {parent}   uid kept"))
    lines += [_row("move", "sql", p.name, f"-> {parent}") for p in scripts]
    lines += [_row("move", "data", f"Data/{p.name}", f"-> {parent}") for p in data]
    if cs:
        lines.append(_row("move", "source", "Files/cs", f"-> {parent}   {len(cs)} files"))

    depends = []
    for p, folder in sorted(ctx.folders.items()):
        if p in (child, parent):
            continue
        names = [x["Name"] for x in _descriptor(folder / "descriptor.json").get("DependsOn") or []]
        if child in names and not kept:
            depends.append(p)
            lines.append(f"depends {p}: DependsOn {child} -> {parent}")
    gains = [e for e in cdesc.get("DependsOn") or []
             if e["Name"] != parent and e["Name"] not in ctx.reach.get(parent, set()) and parent not in ctx.reach.get(e["Name"], set())]
    if gains:
        lines.append(f"depends {parent}: gains {', '.join(e['Name'] for e in gains)}")
    if depends or gains:
        notes.append("note    dependencies: push-pkg keeps an installed package's own (S24-T05) - apply the depends lines on the site too")
    lines += notes
    if proof:
        for line in lines[:]:
            parts = line.split()
            if len(parts) >= 3 and parts[0] in ("layer", "move") and parts[1] in ("object", "page", "classic"):
                offered[f"compare:{parts[2]}:differs"] = ("accept",)
    remaining = list(stops.values()) + decision_errors(choices, offered)
    if remaining:
        return "\n".join(lines + remaining + [f"stopped: {len(remaining)} stops - nothing written"]), 1
    if not apply:
        return "\n".join(lines + [f"would merge {child} into {parent} (dry run; --apply writes)"]), 0

    written = []
    for kind, name in active_layers:
        text, code = merge_schema(workspace, name, parent, env, True, {child, parent}, direction="down", decide=decide_layer,
                                  site_layers=site_layers.get(name))
        if code:
            return "\n".join(lines + [f"stopped at the layer {name}: {text.splitlines()[-1]}"] + [f"written before: {w}" for w in written]), 1
        written.append(f"layer {name}")
    for name, choice in bodies.items():
        src = cpkg / "Schemas" / name
        if choice == "upper":
            body = f"{name}.js"
            target = ppkg / "Schemas" / name / body
            if (src / body).is_file():
                shutil.copyfile(src / body, target)
            else:
                target.unlink(missing_ok=True)
        shutil.rmtree(src)
        for resource in (cpkg / "Resources").glob(f"{name}.*"):
            shutil.rmtree(resource)
    for kind, name, d in moves:
        shutil.move(str(cpkg / "Schemas" / name), str(ppkg / "Schemas" / name))
        for res in sorted((cpkg / "Resources").glob(f"{name}.*")) if (cpkg / "Resources").is_dir() else []:
            (ppkg / "Resources").mkdir(parents=True, exist_ok=True)
            shutil.move(str(res), str(ppkg / "Resources" / res.name))
    for binding in binding_merges.values():
        for path, (content, bom) in binding.files().items():
            write_text(path, content, bom)
    for folder, paths in (("SqlScripts", scripts), ("Data", data)):
        for p in paths:
            (ppkg / folder).mkdir(parents=True, exist_ok=True)
            shutil.move(str(p), str(ppkg / folder / p.name))
    for p in cs + files:
        dst = ppkg / p.relative_to(cpkg)
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(p), str(dst))
    for path, content in merged_props.items():
        if content is not None:
            (ppkg / path.relative_to(cpkg)).write_bytes(content)
        path.unlink()
    for path in dropped_projects:
        path.unlink()
    for p in depends:
        path = ctx.folders[p] / "descriptor.json"
        desc = Descriptor(path)
        new, seen = [], False
        for x in desc.data.get("DependsOn") or []:
            x = _entry(pdesc, x) if x["Name"] == child else x
            if x["Name"] == parent:
                if seen:  # it named both the child and the parent: one entry stays
                    continue
                seen = True
            new.append(x)
        desc.set("DependsOn", new)
        write_text(path, desc.text, read_text(path)[1])
    if gains:
        path = ppkg / "descriptor.json"
        desc = Descriptor(path)
        have = desc.data.get("DependsOn") or []
        names = {x["Name"] for x in have}  # a layer merge may have added some already
        desc.set("DependsOn", have + [e for e in gains if e["Name"] not in names])
        write_text(path, desc.text, read_text(path)[1])
    if kept:
        for path in merged_data:
            shutil.rmtree(path)
        lines.append(f"{child}: retained skipped items and their package dependencies")
    else:
        for entry in sorted(cpkg.iterdir()):
            if entry.name == "descriptor.json":
                continue
            shutil.rmtree(entry) if entry.is_dir() else entry.unlink()
    lines.append(f"merged {child} into {parent}: push {parent} first, then the packages that depended on {child}")
    if not kept:
        lines.append(f"{child}: empty - remove the application on the site, then delete the folder")
    return "\n".join(lines), 0
