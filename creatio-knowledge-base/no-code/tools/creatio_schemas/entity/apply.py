"""Apply a dev DSL file (.toon) to a package: create or update objects and columns through EntitySchema."""

from __future__ import annotations

import json
import shutil
import tempfile
from dataclasses import dataclass, replace
from pathlib import Path

from ..describe.architecture import Config, place
from ..describe.lint import TASK_KEY, TASK_KEY_FORMS
from ..files import ALL_DATA_VALUE_TYPES, ONLY_83, read_text, write_text
from ..schema import Descriptor
from ..toon import ToonError, cells, flags, read_file
from ..workspace import Package, Workspace
from .catalog import COLUMN_FLAGS, OBJECT_FLAGS, PARENT_NAMES, stock, stock_parent
from .hierarchy import base_from_workspace, load_base, save_base
from .schema import DEFAULT_VERSION, NAME_RE, TEXT_WIDTH, EntitySchema, resolve_own_parent, system_default_word

TYPE_ALIASES: dict[str, str] = {
    "text": "ShortText",
    "mtext": "MediumText",
    "ltext": "LongText",
    "maxtext": "MaxSizeText",
    "int": "Integer",
    "float": "Float",
    "dec0": "Float0",
    "dec1": "Float1",
    "dec2": "Float2",
    "dec3": "Float3",
    "dec4": "Float4",
    "dec8": "Float8",
    "money": "Money",
    "money0": "Money0",
    "money1": "Money1",
    "money3": "Money3",
    "bool": "Boolean",
    "date": "Date",
    "datetime": "DateTime",
    "time": "Time",
    "guid": "Guid",
    "blob": "Binary",
    "rich": "RichText",
    "phone": "PhoneText",
    "email": "EmailText",
    "web": "WebText",
    "secure": "SecureText",
    "color": "Color",
    "file": "File",
    "image": "Image",
}

COLUMN_FLAG_LETTERS: dict[str, str] = {
    "r": "required",
    "i": "indexed",
    "s": "simple-lookup",
    "w": "weak-reference",
    "c": "cascade",
    "t": "track-changes",
    "x": "sensitive",
    "m": "multiline",
    "l": "localizable",
    "k": "masked",
    "f": "format-validated",
    "d": "copy-on-duplicate",
    "p": "display",
}

OBJECT_FLAG_LETTERS: dict[str, str] = {
    "v": "virtual",
    "V": "db-view",
    "t": "track-changes",
    "o": "admin-operations",
    "c": "admin-columns",
    "r": "admin-records",
    "n": "deny-rights",
    "a": "deactivation",
    "s": "ssp",
    "e": "live-editing",
}

PLATFORM_TYPES: set[str] = set(ALL_DATA_VALUE_TYPES.values())
STOCK_PARENTS: set[str] = set(PARENT_NAMES.values())
SYSTEM_DEFAULTS: set[str] = {"now", "user"}


@dataclass
class ColumnSpec:
    code: str
    caption: str
    type_name: str
    ref: str | None
    comment: str
    all_flags: list[str]
    flags: set[str]
    display: bool
    default: str | None
    raw_row: str


@dataclass
class ObjectSpec:
    code: str
    caption: str
    comment: str
    parent: str
    flags: list[str]
    columns: list[ColumnSpec]
    raw_row: str


def _is_83(version_str: str) -> bool:
    try:
        return tuple(int(x) for x in version_str.split(".")[:2]) >= (8, 3)
    except ValueError:
        return False


def _resolve_parent(raw: str) -> str:
    if not raw:
        return "BaseEntity"
    if raw == "lookup":
        return "BaseLookup"
    return raw


def _resolve_type(raw: str) -> tuple[str, str | None] | None:
    """(platform type name, lookup ref or None), or None when unknown."""
    if not raw:
        return None
    if raw in TYPE_ALIASES:
        return TYPE_ALIASES[raw], None
    if raw in PLATFORM_TYPES:
        return None if raw == "Lookup" else (raw, None)
    if raw[0].isupper() and NAME_RE.fullmatch(raw):
        return "Lookup", raw
    return None


def _current_flags(column: dict) -> dict[str, bool]:
    out: dict[str, bool] = {}
    for name, (key, on_value, off_value) in COLUMN_FLAGS.items():
        out[name] = (column.get(key) == on_value) if on_value is not None else (column.get(key) is not off_value)
    return out


def _current_default(column: dict) -> tuple[str | None, bool]:
    """(constant or recognised system default string or None, True if another non-constant default like FB1=3/4 is present)."""
    e12 = column.get("E12")
    if not isinstance(e12, dict):
        return None, False
    if e12.get("FB1") == 1 and "FB2" in e12:
        return str(e12["FB2"]), False
    word = system_default_word(e12)
    if word is not None:
        return word, False
    return None, True


def _parse_blocks(blocks: list[list[list[str]]]) -> tuple[list[ObjectSpec], list[str]]:
    specs: list[ObjectSpec] = []
    stops: list[str] = []
    seen_objects: set[str] = set()

    for block in blocks:
        head = block[0]
        raw_head = ",".join(head)
        for number, row in enumerate(block, 1):
            if getattr(row, "sub", None):
                stops.append(f"stop: row {number}: indented rows have no meaning in an objects file")
        try:
            code, caption, comment, parent_raw, obj_flags_raw = cells(head, 5)
        except ToonError as e:
            stops.append(f"stop: {e}")
            continue
        if not code or not NAME_RE.fullmatch(code):
            stops.append(f"stop: row {raw_head!r}: invalid object code {code!r}")
            continue
        if code.lower() in seen_objects:
            stops.append(f"stop: object {code} ({raw_head!r}): duplicate object block in file")
            continue
        seen_objects.add(code.lower())
        if not caption:
            stops.append(f"stop: object {code} ({raw_head!r}): caption is required")
            continue
        if not TASK_KEY.match(comment):
            stops.append(f"stop: object {code} ({raw_head!r}): comment {comment!r} lacks a task key ({TASK_KEY_FORMS} ...)")
            continue
        try:
            obj_flags = flags(obj_flags_raw, OBJECT_FLAG_LETTERS)
        except ToonError as e:
            stops.append(f"stop: object {code} ({raw_head!r}): {e}")
            continue

        parent = _resolve_parent(parent_raw)
        col_specs: list[ColumnSpec] = []
        seen_cols: set[str] = set()
        display_col: str | None = None

        for row in block[1:]:
            raw_row = ",".join(row)
            try:
                c_code, c_caption, c_type_raw, c_comment, c_flags_raw, c_default_raw = cells(row, 6)
            except ToonError as e:
                stops.append(f"stop: {code}: {e}")
                continue
            if not c_code or not NAME_RE.fullmatch(c_code):
                stops.append(f"stop: {code} ({raw_row!r}): invalid column code {c_code!r}")
                continue
            if c_code.lower() in seen_cols:
                stops.append(f"stop: {code}.{c_code} ({raw_row!r}): duplicate column in block")
                continue
            seen_cols.add(c_code.lower())
            resolved = _resolve_type(c_type_raw)
            if resolved is None:
                msg = (f"use the referenced object name instead of {c_type_raw!r}"
                       if c_type_raw == "Lookup" else f"unknown type {c_type_raw!r}")
                stops.append(f"stop: {code}.{c_code} ({raw_row!r}): {msg}")
                continue
            type_name, ref = resolved
            try:
                all_col_flags = flags(c_flags_raw, COLUMN_FLAG_LETTERS)
            except ToonError as e:
                stops.append(f"stop: {code}.{c_code} ({raw_row!r}): {e}")
                continue
            is_display = "display" in all_col_flags
            if is_display:
                if display_col is not None:
                    stops.append(f"stop: {code}.{c_code} ({raw_row!r}): display column already set on {display_col}")
                    continue
                display_col = c_code
            default: str | None = None
            if c_default_raw:
                if c_default_raw in SYSTEM_DEFAULTS:
                    if c_default_raw == "now" and type_name not in ("DateTime", "Date"):
                        stops.append(f"stop: {code}.{c_code} ({raw_row!r}): now needs a date or date-time column")
                        continue
                    if c_default_raw == "user" and (type_name != "Lookup" or ref not in ("Contact", "SysAdminUnit")):
                        stops.append(f"stop: {code}.{c_code} ({raw_row!r}): user needs a Contact or SysAdminUnit lookup")
                        continue
                    default = c_default_raw
                elif type_name == "Boolean":
                    low = c_default_raw.lower()
                    if low not in ("true", "false"):
                        stops.append(f"stop: {code}.{c_code} ({raw_row!r}): Boolean default must be true or false, got {c_default_raw!r}")
                        continue
                    default = "True" if low == "true" else "False"
                else:
                    default = c_default_raw

            col_specs.append(ColumnSpec(
                code=c_code,
                caption=c_caption,
                type_name=type_name,
                ref=ref,
                comment=c_comment or comment,
                all_flags=all_col_flags,
                flags={f for f in all_col_flags if f != "display"},
                display=is_display,
                default=default,
                raw_row=raw_row,
            ))

        specs.append(ObjectSpec(
            code=code,
            caption=caption,
            comment=comment,
            parent=parent,
            flags=obj_flags,
            columns=col_specs,
            raw_row=raw_head,
        ))
    return specs, stops


def _load_architecture(project: Path | None) -> Config | None:
    if project is None:
        return None
    data = json.loads(Path(project).read_text(encoding="utf-8-sig"))
    arch = (data.get("paths") or {}).get("architecture")
    if not arch:
        return None
    arch_path = Path(arch)
    if not arch_path.is_absolute():
        arch_path = Path(project).resolve().parent / arch_path
    return Config.load(arch_path)


def _packages_root(package: Path, workspace: Path | None) -> Path:
    if workspace is None:
        return package.resolve().parent
    ws = Path(workspace).resolve()
    return ws / "packages" if (ws / "packages").is_dir() else ws


def _find_package(packages_root: Path, name: str) -> Path | None:
    direct = packages_root / name
    if (direct / "descriptor.json").is_file():
        return direct
    if packages_root.is_dir():
        for d in sorted(packages_root.iterdir()):
            if (d / "descriptor.json").is_file() and Package(d).name == name:
                return d
    return None


def _structure_spec(obj: ObjectSpec) -> ObjectSpec:
    cols = [
        replace(
            col,
            all_flags=[f for f in col.all_flags if f != "required"],
            flags=col.flags - {"required"},
            default=None,
        )
        for col in obj.columns
    ]
    return replace(obj, columns=cols)


def _resolve_targets(
    feature_pkg: Path,
    packages_root: Path,
    specs: list[ObjectSpec],
    arch_cfg: Config | None,
) -> tuple[dict[str, Path], list[str]]:
    """Map each object code to its structure package (equal to `feature_pkg` when not split)."""
    targets: dict[str, Path] = {}
    stops: list[str] = []
    feature_name = Package(feature_pkg).name
    for obj in specs:
        if arch_cfg is None:
            targets[obj.code] = feature_pkg
            continue
        try:
            struct_name = place(arch_cfg, "object", obj.code)
        except ValueError as e:
            stops.append(f"stop: object {obj.code}: {e}")
            continue
        if struct_name == feature_name:
            targets[obj.code] = feature_pkg
            continue
        struct_pkg = _find_package(packages_root, struct_name)
        if struct_pkg is None:
            stops.append(f"stop: object {obj.code}: structure package {struct_name!r} not found in {packages_root}")
            continue
        targets[obj.code] = struct_pkg
    return targets, stops


def _check_specs(
    feature_pkg: Path,
    packages_root: Path,
    specs: list[ObjectSpec],
    targets: dict[str, Path],
    version: dict,
) -> list[str]:
    """Check every parsed block against the target package(s), workspace and stock catalogue before writing anything."""
    stops: list[str] = []
    Workspace.forget(packages_root)
    if feature_pkg.resolve().parent != packages_root.resolve():
        Workspace.forget(feature_pkg.resolve().parent)
    ver_str = version.get("version") or DEFAULT_VERSION
    catalogue = stock(version.get("version") or "")
    stock_entities = catalogue.entities
    defined: dict[str, tuple[Path, set[str]]] = {}

    for obj in specs:
        struct_pkg = targets[obj.code]
        is_split = struct_pkg.resolve() != feature_pkg.resolve()
        ws = Workspace(struct_pkg)
        meta_path = struct_pkg / "Schemas" / obj.code / "metadata.json"
        existing = EntitySchema(struct_pkg, obj.code) if meta_path.is_file() else None

        if existing is None:
            target_is_83 = _is_83(ver_str)
            existing_cols: dict[str, dict] = {}
            if obj.parent in STOCK_PARENTS:
                parent_uid = next((u for u, n in PARENT_NAMES.items() if n == obj.parent), None)
                base_cols = {c["A2"].lower() for c in (stock_parent(parent_uid) or {}).get("D2", [])} if parent_uid else set()
            elif obj.parent.lower() in defined:
                p_pkg, p_cols = defined[obj.parent.lower()]
                if p_pkg.resolve() != struct_pkg.resolve():
                    p_pkg_name = Package(p_pkg).name
                    deps = {d.get("Name") for d in (Package(struct_pkg).descriptor.get("DependsOn") or [])}
                    if p_pkg_name not in deps:
                        stops.append(
                            f"stop: parent {obj.parent} lives in {p_pkg_name}: "
                            f"run push.py deps {struct_pkg.name} -e <env> --add {p_pkg_name} first"
                        )
                base_cols = p_cols
            else:
                try:
                    parent_ent, _ = resolve_own_parent(struct_pkg, obj.parent)
                except ValueError as e:
                    msg = str(e)
                    stops.append(msg if msg.startswith("stop:") else f"stop: {msg}")
                    base_cols = set()
                else:
                    base_cols = {c["A2"].lower() for c in parent_ent.columns()}
        else:
            if existing.full:
                stops.append(f"stop: object {obj.code}: stores its whole schema (not a diff); cannot edit")
                continue
            if existing.parent_name != obj.parent:
                stops.append(f"stop: object {obj.code} ({obj.raw_row!r}): parent is {existing.parent_name}, file says {obj.parent}")
            target_is_83 = existing.is_83
            existing_cols = {c["A2"].lower(): c for c in existing.columns()}
            base_cols = set()
            if existing.effective is None and obj.flags:
                stops.append(f"stop: object {obj.code}: base {existing.parent_name} is not known here; cannot check object flags")

        defined[obj.code.lower()] = (
            struct_pkg,
            (set(existing_cols) if existing is not None else base_cols) | {c.code.lower() for c in obj.columns},
        )

        if is_split:
            repl_meta = feature_pkg / "Schemas" / obj.code / "metadata.json"
            if repl_meta.is_file():
                repl_existing = EntitySchema(feature_pkg, obj.code)
                if repl_existing.full:
                    stops.append(f"stop: object {feature_pkg.name}/{obj.code}: stores its whole schema (not a diff); cannot edit")
                elif not repl_existing.replacing:
                    stops.append(
                        f"stop: object {feature_pkg.name}/{obj.code}: exists as a non-replacing object in "
                        f"{feature_pkg.name}; move it to {struct_pkg.name} first"
                    )

        for col in obj.columns:
            if existing is None and col.code.lower() in base_cols:
                stops.append(f"stop: {obj.code}.{col.code} ({col.raw_row!r}): column already inherited from {obj.parent}")
            if col.type_name in ONLY_83 and not target_is_83:
                stops.append(f"stop: {obj.code}.{col.code} ({col.raw_row!r}): {col.type_name} exists only from Creatio 8.3")
            if col.type_name == "Lookup":
                ref = col.ref or ""
                known_ws = ws.find(ref, "EntitySchemaManager")
                known_stock = ref in stock_entities
                known_earlier = ref.lower() in defined
                if not (known_ws or known_stock or known_earlier):
                    stops.append(f"stop: {obj.code}.{col.code} ({col.raw_row!r}): lookup target {ref!r} not found in package, workspace, stock or earlier blocks")
            if existing is not None and col.code.lower() in existing_cols:
                cur = existing_cols[col.code.lower()]
                have_type = ALL_DATA_VALUE_TYPES.get(cur.get("S2"))
                if have_type != col.type_name:
                    can_widen = (have_type in TEXT_WIDTH and col.type_name in TEXT_WIDTH
                                 and TEXT_WIDTH[col.type_name] > TEXT_WIDTH[have_type])
                    if not can_widen:
                        stops.append(f"stop: {obj.code}.{col.code} ({col.raw_row!r}): type {have_type} -> {col.type_name} is refused")
                elif col.type_name == "Lookup" and col.ref:
                    have_uid = (cur.get("S4") or "").lower()
                    want_uid = None
                    hits = ws.find(col.ref, "EntitySchemaManager")
                    if hits:
                        want_uid = hits[0]["base"]
                    elif col.ref in stock_entities:
                        want_uid = stock_entities[col.ref].lower()
                    if want_uid is None or want_uid != have_uid:
                        have_name = existing.ref_name(have_uid)
                        stops.append(f"stop: {obj.code}.{col.code} ({col.raw_row!r}): ref is {have_name}, file says {col.ref}")
                if existing.effective is None and (not existing.is_own(cur) or col.display):
                    stops.append(f"stop: {obj.code}.{col.code}: base {existing.parent_name} is not known here")

    return stops


def _format_add_column(label: str, col: ColumnSpec) -> str:
    parts = [f"+ column {label}.{col.code}", col.type_name]
    if col.type_name == "Lookup" and col.ref:
        parts.extend(["->", col.ref])
    if col.default is not None:
        parts.append(f"default={col.default}")
    parts.extend(col.all_flags)
    return " ".join(parts)


def _apply_one_new(package: Path, obj: ObjectSpec, version: dict, prefix: str = "") -> tuple[EntitySchema, list[str]]:
    ent = EntitySchema.create(package, obj.code, obj.caption, obj.parent, **version)
    label = f"{prefix}{obj.code}"
    head_parts = [f"+ object {label} ({obj.parent})", *obj.flags]
    lines = [" ".join(head_parts)]
    for col in obj.columns:
        flag_kwargs = {name.replace("-", "_"): (name in col.flags) for name in COLUMN_FLAGS}
        ent.add_column(col.code, col.type_name, col.caption, col.ref, col.default, **flag_kwargs)
        if col.display:
            ent.set_display_column(col.code)
        lines.append(_format_add_column(label, col))
    want_flags = set(obj.flags)
    for flag in OBJECT_FLAGS:
        if bool(ent.flag(flag)) != (flag in want_flags):
            ent.set_flag(flag, flag in want_flags)
    ent.resources.set("Description", obj.comment)
    ent.save()
    Workspace.forget(package.parent)
    return ent, lines


def _apply_one_existing(package: Path, obj: ObjectSpec, prefix: str = "") -> tuple[EntitySchema | None, list[str]]:
    ent = EntitySchema(package, obj.code)
    label = f"{prefix}{obj.code}"
    lines: list[str] = []
    changed = False

    have_caption = ent.resources.get("Caption")
    if have_caption != obj.caption:
        ent.set_caption("Object", obj.caption)
        lines.append(f"~ object {label} caption {have_caption!r} -> {obj.caption!r}")
        changed = True

    have_desc = ent.resources.get("Description")
    if have_desc != obj.comment:
        ent.resources.set("Description", obj.comment)
        lines.append(f"~ object {label} description {have_desc!r} -> {obj.comment!r}")
        changed = True

    if ent.effective is not None:
        want_obj_flags = set(obj.flags)
        obj_flag_diff = []
        for flag in OBJECT_FLAGS:
            have_on = bool(ent.flag(flag))
            want_on = flag in want_obj_flags
            if have_on != want_on:
                ent.set_flag(flag, want_on)
                obj_flag_diff.append(f"+{flag}" if want_on else f"-{flag}")
        if obj_flag_diff:
            lines.append(f"~ object {label} flags {' '.join(obj_flag_diff)}")
            changed = True

    existing_cols = {c["A2"].lower(): c for c in ent.columns()}
    file_cols = {col.code.lower() for col in obj.columns}

    for col in obj.columns:
        cur = existing_cols.get(col.code.lower())
        if cur is None:
            flag_kwargs = {name.replace("-", "_"): (name in col.flags) for name in COLUMN_FLAGS}
            ent.add_column(col.code, col.type_name, col.caption, col.ref, col.default, **flag_kwargs)
            if col.display:
                ent.set_display_column(col.code)
            lines.append(_format_add_column(label, col))
            changed = True
            continue

        col_name = cur["A2"]
        have_type = ALL_DATA_VALUE_TYPES.get(cur.get("S2"))
        if have_type != col.type_name:
            ent.set_type(col_name, col.type_name)
            lines.append(f"~ column {label}.{col_name} type {have_type} -> {col.type_name}")
            changed = True

        have_flags = _current_flags(cur)
        diff_flags = {f: (f in col.flags) for f in COLUMN_FLAGS if (f in col.flags) != have_flags[f]}
        if diff_flags:
            ent.set_column(col_name, **{f.replace("-", "_"): on for f, on in diff_flags.items()})
            parts = " ".join(f"+{f}" if on else f"-{f}" for f, on in diff_flags.items())
            lines.append(f"~ column {label}.{col_name} flags {parts}")
            changed = True

        if col.display:
            eff = ent.effective
            if eff is not None and eff.get("D4") != cur["UId"]:
                ent.set_display_column(col_name)
                lines.append(f"~ column {label}.{col_name} display")
                changed = True

        have_default, non_constant = _current_default(cur)
        if not (non_constant and col.default is None) and col.default != have_default:
            ent.set_default(col_name, col.default)
            old_s = have_default if have_default is not None else "-"
            new_s = col.default if col.default is not None else "-"
            lines.append(f"~ column {label}.{col_name} default {old_s} -> {new_s}")
            changed = True

        want_caption = col.caption or col_name
        have_col_caption = ent.resources.get(f"Columns.{col_name}.Caption")
        if want_caption != have_col_caption:
            ent.set_caption(col_name, want_caption, ["en-US"])
            lines.append(f"~ column {label}.{col_name} caption {have_col_caption!r} -> {want_caption!r}")
            changed = True

    for own_col in ent.own_columns():
        if own_col["A2"].lower() not in file_cols:
            lines.append(f"note column {label}.{own_col['A2']} not in the file")

    if changed:
        ent.save()
        Workspace.forget(package.parent)
        return ent, lines

    count = len(obj.columns)
    lines.append(f"= {label}: {count} column{'s' if count != 1 else ''} unchanged")
    return None, lines


def _ensure_depends(feature_pkg: Path, struct_pkg: Path) -> str | None:
    """Add `struct_pkg` to `feature_pkg`'s descriptor.json DependsOn when absent; return the change line or None."""
    struct_desc = Package(struct_pkg).descriptor
    struct_name = struct_desc["Name"]
    path = feature_pkg / "descriptor.json"
    text, bom = read_text(path)
    desc = Descriptor(path, text)
    entries = list(desc.data.get("DependsOn") or [])
    if any(e.get("Name") == struct_name for e in entries):
        return None
    entries.append({
        "UId": struct_desc["UId"],
        "PackageVersion": struct_desc.get("PackageVersion") or "7.8.0",
        "Name": struct_name,
    })
    desc.set("DependsOn", entries)
    desc.touch()
    write_text(path, desc.text, bom)
    return f"+ depends {desc.data['Name']} -> {struct_name}"


def _sync_base(packages_root: Path, feature_pkg: Path, feature_pkg_name: str, obj_code: str) -> None:
    """Build the workspace base for `obj_code` and write `.creatio-bases` only when absent or changed."""
    base = base_from_workspace(packages_root, obj_code, package=feature_pkg_name, package_path=feature_pkg)
    cached = load_base(feature_pkg, obj_code)
    if (cached is None
            or cached.get("schema") != base["schema"]
            or cached.get("chain") != base["chain"]
            or cached.get("uid") != base["uid"]
            or cached.get("caption") != base["caption"]):
        save_base(feature_pkg, base)


def _apply_replacing(
    packages_root: Path,
    feature_pkg: Path,
    feature_pkg_name: str,
    obj: ObjectSpec,
    version: dict,
) -> tuple[EntitySchema | None, list[str]]:
    """Create or update the level-4 replacing object holding `required` flags and defaults."""
    needs = any(("required" in col.flags) or (col.default is not None) for col in obj.columns)
    repl_exists = (feature_pkg / "Schemas" / obj.code / "metadata.json").is_file()
    if not needs and not repl_exists:
        return None, []

    _sync_base(packages_root, feature_pkg, feature_pkg_name, obj.code)
    label = f"{feature_pkg_name}/{obj.code}"

    if not repl_exists:
        repl = EntitySchema.create_replacing(feature_pkg, obj.code, **version)
        repl.resources.set("Description", obj.comment)
        lines = [f"+ replacing {label}"]
        for col in obj.columns:
            if "required" in col.flags:
                repl.set_column(col.code, required=True)
                lines.append(f"~ replacing {label}.{col.code} required")
            if col.default is not None:
                repl.set_default(col.code, col.default)
                lines.append(f"~ replacing {label}.{col.code} default={col.default}")
        repl.save()
        Workspace.forget(feature_pkg.parent)
        return repl, lines

    repl = EntitySchema(feature_pkg, obj.code)
    lines = []
    changed = False

    eff = repl.effective
    if eff is not None:
        for _flag, (key, prop) in OBJECT_FLAGS.items():
            if prop and prop in repl.properties:
                want_prop = "True" if eff.get(key) else "False"
                if repl.properties[prop] != want_prop:
                    repl.properties[prop] = want_prop
                    changed = True

    have_desc = repl.resources.get("Description")
    if have_desc != obj.comment:
        repl.resources.set("Description", obj.comment)
        lines.append(f"~ replacing {label} description {have_desc!r} -> {obj.comment!r}")
        changed = True

    existing_cols = {c["A2"].lower(): c for c in repl.columns()}
    for col in obj.columns:
        cur = existing_cols.get(col.code.lower())
        if cur is None:
            continue
        col_name = cur["A2"]
        have_req = _current_flags(cur)["required"]
        want_req = "required" in col.flags
        if have_req != want_req:
            repl.set_column(col_name, required=want_req)
            lines.append(f"~ replacing {label}.{col_name} {'required' if want_req else '-required'}")
            changed = True

        have_default, non_constant = _current_default(cur)
        if not (non_constant and col.default is None) and col.default != have_default:
            repl.set_default(col_name, col.default)
            old_s = have_default if have_default is not None else "-"
            new_s = col.default if col.default is not None else "-"
            lines.append(f"~ replacing {label}.{col_name} default {old_s} -> {new_s}")
            changed = True

    if changed:
        repl.save()
        return repl, lines
    return None, [f"= {label}: replacing unchanged"]


def _scratch_workspace(
    feature_pkg: Path,
    packages_root: Path,
    writable: set[Path],
) -> tuple[Path, Path, Path, dict[Path, Path]]:
    """Copy writable packages (full) and workspace metadata into a temp folder for --dry-run."""
    feature_pkg = feature_pkg.resolve()
    packages_root = packages_root.resolve()
    writable_resolved = {p.resolve() for p in writable}
    tmp = Path(tempfile.mkdtemp())
    if packages_root.name == "packages":
        scratch_ws = tmp / "ws"
        scratch_pkgs = scratch_ws / "packages"
        bases_src = packages_root.parent / ".creatio-bases"
        bases_dst = scratch_ws / ".creatio-bases"
    else:
        scratch_pkgs = tmp / packages_root.name
        bases_src = packages_root / ".creatio-bases"
        bases_dst = scratch_pkgs / ".creatio-bases"
    scratch_pkgs.mkdir(parents=True, exist_ok=True)
    if bases_src.is_dir():
        shutil.copytree(bases_src, bases_dst)

    path_map: dict[Path, Path] = {}
    if packages_root.is_dir():
        for other in packages_root.iterdir():
            if not (other / "descriptor.json").is_file():
                continue
            resolved = other.resolve()
            dst = scratch_pkgs / other.name
            if resolved in writable_resolved:
                shutil.copytree(resolved, dst)
            else:
                dst.mkdir(parents=True, exist_ok=True)
                shutil.copy2(resolved / "descriptor.json", dst / "descriptor.json")
                for f in resolved.glob("Schemas/*/*"):
                    if f.name in ("descriptor.json", "metadata.json"):
                        (dst / f.parent.relative_to(resolved)).mkdir(parents=True, exist_ok=True)
                        shutil.copy2(f, dst / f.relative_to(resolved))
            path_map[resolved] = dst

    if feature_pkg not in path_map:
        feat_parent = tmp / "external" / feature_pkg.parent.name
        feat_dst = feat_parent / feature_pkg.name
        shutil.copytree(feature_pkg, feat_dst)
        ext_bases = (feature_pkg.parent.parent if feature_pkg.parent.name == "packages" else feature_pkg.parent) / ".creatio-bases"
        if ext_bases.is_dir():
            dst_bases = (feat_parent.parent if feat_parent.name == "packages" else feat_parent) / ".creatio-bases"
            shutil.copytree(ext_bases, dst_bases, dirs_exist_ok=True)
        path_map[feature_pkg] = feat_dst
    return tmp, scratch_pkgs, path_map[feature_pkg], path_map


def apply_file(
    package: Path,
    path: Path,
    *,
    dry_run: bool = False,
    version: dict | None = None,
    project: Path | None = None,
    workspace: Path | None = None,
) -> list[str]:
    """Parse a dev DSL file, check every block, apply to `package` (or split across architecture levels) and validate."""
    feature_pkg = Path(package).resolve()
    version = dict(version or {})
    try:
        blocks = read_file(path)
    except ToonError as e:
        return [f"stop: {e}"]
    if not blocks:
        return []

    specs, stops = _parse_blocks(blocks)
    if stops:
        return stops

    try:
        arch_cfg = _load_architecture(project)
    except (OSError, ValueError) as e:
        return [f"stop: {e}"]

    packages_root = _packages_root(feature_pkg, workspace)
    targets, stops = _resolve_targets(feature_pkg, packages_root, specs, arch_cfg)
    if stops:
        return stops
    stops = _check_specs(feature_pkg, packages_root, specs, targets, version)
    if stops:
        return stops

    tmp_root: Path | None = None
    if dry_run:
        writable = {feature_pkg, *targets.values()}
        tmp_root, work_pkgs, work_feature, path_map = _scratch_workspace(feature_pkg, packages_root, writable)
        work_targets = {code: path_map[pkg.resolve()] for code, pkg in targets.items()}
    else:
        work_pkgs = packages_root
        work_feature = feature_pkg
        work_targets = targets

    try:
        feature_name = Package(work_feature).name
        lines: list[str] = []
        touched: list[tuple[EntitySchema, bool]] = []
        ensured_deps: set[Path] = set()

        for obj in specs:
            struct_pkg = work_targets[obj.code]
            is_split = struct_pkg.resolve() != work_feature.resolve()
            if is_split:
                if struct_pkg not in ensured_deps:
                    dep_line = _ensure_depends(work_feature, struct_pkg)
                    if dep_line:
                        lines.append(dep_line)
                    ensured_deps.add(struct_pkg)

                struct_name = Package(struct_pkg).name
                struct_obj = _structure_spec(obj)
                exists = (struct_pkg / "Schemas" / obj.code / "metadata.json").is_file()
                if exists:
                    ent, obj_lines = _apply_one_existing(struct_pkg, struct_obj, prefix=f"{struct_name}/")
                else:
                    ent, obj_lines = _apply_one_new(struct_pkg, struct_obj, version, prefix=f"{struct_name}/")
                lines.extend(obj_lines)
                if ent is not None:
                    touched.append((ent, True))

                repl, repl_lines = _apply_replacing(work_pkgs, work_feature, feature_name, obj, version)
                lines.extend(repl_lines)
                if repl is not None:
                    touched.append((repl, True))
            else:
                exists = (work_feature / "Schemas" / obj.code / "metadata.json").is_file()
                if exists:
                    ent, obj_lines = _apply_one_existing(work_feature, obj)
                else:
                    ent, obj_lines = _apply_one_new(work_feature, obj, version)
                lines.extend(obj_lines)
                if ent is not None:
                    touched.append((ent, False))

        validation_stops = [
            f"stop: {f'{ent.package.name}/{ent.name}' if split else ent.name}: {err}"
            for ent, split in touched
            for err in ent.errors()
        ]
        if validation_stops:
            lines.extend(validation_stops)
            if not dry_run:
                lines.append("note: files stay written; validate() found the error(s) above after writing")
        return lines
    finally:
        if tmp_root is not None:
            Workspace.forget(work_pkgs)
            if work_feature.parent != work_pkgs:
                Workspace.forget(work_feature.parent)
            shutil.rmtree(tmp_root, ignore_errors=True)
