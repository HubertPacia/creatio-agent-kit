"""The package architecture (S53): `architecture.json` names the level-1 package (the data model: objects and their columns,
nothing else) and the domain packages. `arch_check` lists every object defined in a domain package and every replacing layer
there that adds columns; `arch_split` moves them into level 1 - the definition with its UId, a new column with its UId - and
leaves the column's required flag and default behind as the domain layer's lines, so the effective object does not change.

Config:
    {"levels": [{"level": 1, "package": "UsrModel", "dependsOn": ["CrtBase"]},
                {"level": 4, "packages": ["UsrSales", "UsrService"]}],
     "exceptions": [{"schema": "UsrLegacy", "package": "UsrSales", "why": "retired next release"}]}

`dependsOn` of level 1: the packages it starts from (their UIds come from the workspace, or from another package's DependsOn
entry naming them); a lookup column moved to level 1 adds the package that defines the lookup, unless that package is a domain
(it will depend on level 1 itself): a cycle, a stop - move the lookup object first.
"""
from __future__ import annotations

import json
import re
import shutil
from pathlib import Path

from ..diff import SchemaDiff
from ..entity.schema import COLUMNS, EntitySchema, ordered_column
from ..files import new_uid, read_text, write_text
from ..resources import Resources
from ..schema import Descriptor
from ..workspace import Package

OBJECT = "EntitySchemaManager"
PACKAGE_UID = "MetaData.Schema.B6"
REQUIRED, DEFAULT = "E2", "E12"  # the column keys level 1 does not carry (catalog: required; the designer's default value)
IDENTITY = {"MetaData.Schema.UId", "MetaData.Schema.A2", "MetaData.Schema.A5", PACKAGE_UID, "MetaData.Schema.B7", "MetaData.Schema.B8",
            "MetaData.Schema.D8", "MetaData.Schema.D36.A3", "MetaData.Schema.D36.BS1", "MetaData.Schema.D20.A2"}


class Config:
    def __init__(self, data: dict, path: Path | None = None):
        levels = {int(x["level"]): x for x in data.get("levels") or []}
        if 1 not in levels or not levels[1].get("package"):
            raise ValueError(f"{path or 'the config'}: levels needs an entry {{\"level\": 1, \"package\": \"<name>\"}}")
        self.level1: str = levels[1]["package"]
        self.depends: list[str] = list(levels[1].get("dependsOn") or [])
        self.domains: list[str] = [p for n, x in sorted(levels.items()) if n != 1 for p in (x.get("packages") or ([x["package"]] if x.get("package") else []))]
        self.exceptions: dict[tuple[str, str], str] = {(e["schema"], e["package"]): e.get("why", "") for e in data.get("exceptions") or []}
        if self.level1 in self.domains:
            raise ValueError(f"{self.level1} is level 1 and a domain at once")

    @classmethod
    def load(cls, path: Path | str) -> "Config":
        path = Path(path)
        return cls(json.loads(read_text(path)[0]), path)


def _descriptor(pkg: Path) -> dict:
    return Descriptor(pkg / "descriptor.json").data


def _folders(workspace: Path) -> dict[str, Path]:
    return {p.name: p for p in sorted(workspace.iterdir()) if (p / "descriptor.json").is_file()}


def _reach(folders: dict[str, Path]) -> dict[str, set[str]]:
    direct = {n: {d["Name"] for d in _descriptor(p).get("DependsOn") or []} for n, p in folders.items()}
    out = {}
    for name in direct:
        seen, todo = set(), list(direct[name])
        while todo:
            x = todo.pop()
            if x not in seen:
                seen.add(x)
                todo += direct.get(x, ())
        out[name] = seen
    return out


def _objects(pkg: Path):
    for d in sorted((pkg / "Schemas").iterdir()) if (pkg / "Schemas").is_dir() else []:
        if (d / "descriptor.json").is_file() and _descriptor(d).get("ManagerName") == OBJECT and (d / "metadata.json").is_file():
            yield d.name


def _findings(workspace: Path, cfg: Config, folders: dict[str, Path]) -> tuple[list[tuple], list[str]]:
    """[(kind, schema, package, columns)] - kind `object` (a definition) or `columns` (a layer adding them) - and the keep lines."""
    found, keeps = [], []
    for pkg in cfg.domains:
        if pkg not in folders:
            keeps.append(f"missing {pkg}: not in the workspace")
            continue
        for name in _objects(folders[pkg]):
            why = cfg.exceptions.get((name, pkg))
            if why is not None:
                keeps.append(f"keep    {name} in {pkg} (exception: {why})")
                continue
            s = EntitySchema(folders[pkg], name)
            if s.full:
                keeps.append(f"keep    {name} in {pkg}: the layer stores the whole schema, not a diff - by hand")
            elif not s.replacing:
                found.append(("object", name, pkg, s.own_columns()))
            elif s.own_columns():
                found.append(("columns", name, pkg, s.own_columns()))
    return found, keeps


def _lines(found: list[tuple], cfg: Config) -> list[str]:
    out = []
    for kind, name, pkg, cols in found:
        if kind == "object":
            out.append(f"object  {name} defined in {pkg}: move to {cfg.level1} ({len(cols)} own columns)")
        else:
            rest = [c["A2"] + ("*" if c.get(REQUIRED) else "") + ("=" if DEFAULT in c else "") for c in cols]
            out.append(f"columns {name} in {pkg}: {len(cols)} new ({', '.join(rest)}): split to {cfg.level1}"
                       + ("   (* required, = default: stay in the domain layer)" if any(c.get(REQUIRED) or DEFAULT in c for c in cols) else ""))
    return out


def arch_check(workspace: Path | str, config: Path | str | Config) -> tuple[str, int]:
    """(text, exit code): every object definition and every column-adding layer in the domain packages; 1 when there is one."""
    workspace = Path(workspace)
    cfg = config if isinstance(config, Config) else Config.load(config)
    folders = _folders(workspace)
    found, keeps = _findings(workspace, cfg, folders)
    lines = _lines(found, cfg) + keeps
    objects, columns = sum(k == "object" for k, *_ in found), sum(k == "columns" for k, *_ in found)
    lines.append(f"{objects} object(s) defined outside {cfg.level1}, {columns} layer(s) adding columns; domains: {', '.join(cfg.domains) or '-'}"
                 + ("" if cfg.level1 in folders else f"; {cfg.level1} does not exist yet (arch-split --apply creates it)"))
    return "\n".join(lines), 1 if found else 0


# --------------------------------------------------------------------------- #
# split
# --------------------------------------------------------------------------- #

def _definitions(folders: dict[str, Path]) -> dict[str, tuple[str, str]]:
    """{schema UId: (package, name)} of every object the workspace defines (a platform object is absent)."""
    out = {}
    for pkg_name, pkg in folders.items():
        for obj in _objects(pkg):
            d = _descriptor(pkg / "Schemas" / obj)
            if not d.get("ExtendParent"):
                out[d.get("UId", "").lower()] = (pkg_name, obj)
    return out


def _entry(folders: dict[str, Path], name: str) -> dict | None:
    """A DependsOn entry for `name`: from its descriptor in the workspace, else from another package's DependsOn naming it."""
    if name in folders:
        return {"UId": _descriptor(folders[name])["UId"], "Name": name}
    for pkg in folders.values():
        for e in _descriptor(pkg).get("DependsOn") or []:
            if e["Name"] == name:
                return {k: v for k, v in e.items() if k in ("UId", "PackageVersion", "Name")}
    return None


def _clone_layer(src: EntitySchema, dst_pkg: Path) -> EntitySchema:
    """A replacing layer of the same base in `dst_pkg`, empty: the identity lines of a designer layer with new UIds."""
    pkg = Package(dst_pkg)
    uid, events_uid, created_in = new_uid(), new_uid(), pkg.created_in_uid()
    prefix = re.match(r"[a-z]*", pkg.name).group(0)
    d = SchemaDiff("")
    for path, value in (("UId", uid), ("A5", created_in), ("B6", pkg.uid), ("B8", src.version), ("EG1.UId", events_uid),
                        ("EG1.A2", f"{prefix}Entity_{events_uid.replace('-', '')[:7]}EventsProcess"), ("EG1.A5", created_in), ("EG1.B8", src.version),
                        ("EG1.BK8", src.delta.value("MetaData.Schema.EG1.BK8")), ("D36.A3", uid), ("D36.BS1", False)):
        if value is not None:
            d.put("=", "MetaData.Schema." + path, value)
    d.put("+", "MetaData.Schema.EG1.BK15", [])
    d.put("+", "MetaData.Schema.B7", True)
    d.put("=", "MetaData.Schema.D8", src.parent_uid)
    sdir = dst_pkg / "Schemas" / src.name
    sdir.mkdir(parents=True)
    write_text(sdir / "metadata.json", d.render(), False)
    desc = Descriptor.new(sdir / "descriptor.json", {"UId": uid, "Name": src.name, "ModifiedOnUtc": "", "Parent": src.descriptor.data.get("Parent"),
                                                      "ExtendParent": True, "ManagerName": OBJECT, "Caption": src.descriptor.data.get("Caption", src.name),
                                                      "DependsOn": []})
    write_text(desc.path, desc.text, True)
    for extra in ("properties.json", f"{src.name}.cs"):
        if (src.dir / extra).is_file():
            shutil.copy2(src.dir / extra, sdir / extra)
    ent = EntitySchema(dst_pkg, src.name)
    ent.resources = Resources.empty(ent.resources.folder, list(src.resources.cultures) or ["en-US"])
    ent.resources.set("EventsProcessSchema.Caption", "Business process", ["en-US"])
    return ent


def _move_definition(folders: dict[str, Path], name: str, src_pkg: str, dst_pkg: str) -> None:
    src, dst = folders[src_pkg], folders[dst_pkg]
    shutil.move(str(src / "Schemas" / name), str(dst / "Schemas" / name))
    res = src / "Resources" / f"{name}.Entity"
    if res.is_dir():
        (dst / "Resources").mkdir(exist_ok=True)
        shutil.move(str(res), str(dst / "Resources" / f"{name}.Entity"))
    old, new = _descriptor(src)["UId"], _descriptor(dst)["UId"]
    text, bom = read_text(dst / "Schemas" / name / "metadata.json")
    write_text(dst / "Schemas" / name / "metadata.json", re.sub(re.escape(old), new, text, flags=re.I), bom)


def _noise(op: str, path: str) -> bool:
    """A layer line that carries no customisation of its own: identity, the designer's E16 on inherited columns, an order, the
    inherited events process. Any other line on a column (`+`, `=` or `-` of a flag, a default, a type) is the layer's own."""
    if path.startswith(COLUMNS + '.["'):
        return path.endswith(".E16")
    if path == COLUMNS:
        return op == "~"
    if path.startswith("MetaData.Schema.EG1"):
        return op != "+" or "BK15" in path  # a new element of the events process is logic of its own
    return op in ("=", "~", "-") or path in IDENTITY or path == "MetaData.Schema.B7"


def _add_depends(folders: dict[str, Path], pkg: str, entry: dict) -> bool:
    d = Descriptor(folders[pkg] / "descriptor.json")
    have = d.data.get("DependsOn") or []
    if any(x["Name"] == entry["Name"] for x in have):
        return False
    d.set("DependsOn", have + [entry])
    d.touch()
    write_text(d.path, d.text, read_text(d.path)[1])
    return True


def arch_split(workspace: Path | str, config: Path | str | Config, schemas: list[str] | None = None, apply: bool = False) -> tuple[str, int]:
    """(text, exit code): the findings of `arch_check` moved into level 1 - definitions first (UId kept, package UId rewritten),
    then the columns of each layer (UId kept; required flag and default left in the domain layer as lines on the now
    inherited column; captions moved; a layer left with nothing of its own deleted). Prints the plan; writes with `apply`.
    Exit 1 (nothing written) on a stop: a cycle through a lookup, a config package missing, a definition that is in another
    domain while its layers are processed first."""
    workspace = Path(workspace)
    cfg = config if isinstance(config, Config) else Config.load(config)
    folders = _folders(workspace)
    found, keeps = _findings(workspace, cfg, folders)
    if schemas:
        found = [f for f in found if f[1] in schemas]
    found.sort(key=lambda f: (f[0] != "object", f[1], f[2]))  # definitions move before their layers' columns
    lines, stops = _lines(found, cfg), []
    if not found:
        return "\n".join(lines + keeps + ["nothing to split"]), 0
    level1 = folders.get(cfg.level1)
    gains: dict[str, set[str]] = {cfg.level1: set(), **{pkg: set() for _, _, pkg, _ in found}}
    if level1 is None:
        for name in cfg.depends:
            if _entry(folders, name) is None:
                stops.append(f"dependency {name} of {cfg.level1}: no UId in the workspace (not a package here, named by no DependsOn)")
        gains[cfg.level1] |= set(cfg.depends)
    reach = _reach(folders)
    losing = {pkg for _, _, pkg, _ in found}
    moved = {name for kind, name, _, _ in found if kind == "object"}
    for pkg in sorted(losing & reach.get(cfg.level1, set())):
        stops.append(f"cycle: {cfg.level1} depends on {pkg}, which loses schemas to it and must depend on it: level 1 depends on platform packages only")
    definitions = _definitions(folders)
    names: dict[str, dict[str, str]] = {}  # object -> column name (lower) -> the package that adds it, over the whole run
    for kind, name, pkg, cols in found:
        have = names.get(name)
        if have is None:  # what the target copy holds already: level 1's copy, a definition that stays where it is
            have = names[name] = {}
            seeds = [cfg.level1] if level1 is not None and (level1 / "Schemas" / name).is_dir() else []
            seeds += [p for p, n in definitions.values() if n == name and p not in losing and p != cfg.level1]
            for p in seeds:
                have.update({c["A2"].lower(): p for c in EntitySchema(folders[p], name).own_columns()})
        for c in cols:
            other = have.get(c["A2"].lower())
            if other and other != pkg:
                stops.append(f"conflict: {name}.{c['A2']} added by {other} and {pkg} (two UIds): one of them goes by hand first")
            have[c["A2"].lower()] = pkg
            ref = c.get("S4")
            if not ref:
                continue
            ref_pkg, ref_name = definitions.get(ref.lower(), (None, ref))
            if ref_pkg is None or ref_pkg == cfg.level1 or ref_name in moved or ref_pkg in reach.get(cfg.level1, set()):
                continue
            if ref_pkg in losing or ref_pkg in cfg.domains or cfg.level1 in reach.get(ref_pkg, set()):
                stops.append(f"cycle: {name}.{c['A2']} -> {ref_name} defined in {ref_pkg}, which must depend on {cfg.level1}: move {ref_name} first")
            else:
                gains[cfg.level1].add(ref_pkg)
    for pkg in losing:
        if cfg.level1 not in reach.get(pkg, set()):
            gains[pkg].add(cfg.level1)
    for pkg, names in gains.items():
        if names:
            lines.append(f"depends {pkg}: gains {', '.join(sorted(names))}")
    if level1 is None:
        lines.append(f"create  {cfg.level1} (a plain package)")
    lines += keeps
    if stops:
        return "\n".join(lines + [f"stop    {s}" for s in stops] + [f"stopped: {len(stops)} - nothing written"]), 1
    if not apply:
        return "\n".join(lines + [f"would split {len(found)} finding(s) into {cfg.level1} (dry run; --apply writes)"]), 0

    written = []
    if level1 is None:
        level1 = workspace / cfg.level1
        for sub in ("Schemas", "Resources", "Data", "SqlScripts"):
            (level1 / sub).mkdir(parents=True)
        maintainer = _descriptor(folders[found[0][2]]).get("Maintainer", "")
        desc = Descriptor.new(level1 / "descriptor.json", {"UId": new_uid(), "Name": cfg.level1, "Maintainer": maintainer, "DependsOn": []})
        write_text(desc.path, desc.text, True)
        folders = _folders(workspace)
        written.append(f"created {cfg.level1}")
    for pkg, names in gains.items():
        for n in sorted(names):
            entry = _entry(folders, n)
            if entry and _add_depends(folders, pkg, entry):
                written.append(f"{pkg}: DependsOn + {n}")
    for kind, name, pkg, cols in found:
        if kind == "object":
            _move_definition(folders, name, pkg, cfg.level1)
            written.append(f"moved {name}: {pkg} -> {cfg.level1} (uid kept)")
            continue
        layer = EntitySchema(folders[pkg], name)
        if (level1 / "Schemas" / name).is_dir():
            target = EntitySchema(level1, name)
        else:
            target = _clone_layer(layer, level1)
            written.append(f"{cfg.level1}: replacing layer of {name} created")
        for col in list(layer.own_columns()):
            c = dict(col)
            rest = {k: c.pop(k) for k in (REQUIRED, DEFAULT) if k in c}
            for key in ("A3", "A4"):
                if str(c.get(key, "")).lower() == layer.uid.lower():
                    c[key] = target.uid
            target.delta.add_item(COLUMNS, ordered_column(c))
            layer.delta.remove_item(COLUMNS, col["UId"])
            for key, value in rest.items():
                layer.delta.put("+", f'{COLUMNS}.["{col["UId"]}"].{key}', value)
            prefix = f"Columns.{col['A2']}."
            for culture, items in layer.resources.cultures.items():
                for key, value in list(items.items()):
                    if key.startswith(prefix):
                        target.resources.set(key, value, [culture])
            layer.resources.remove(lambda k, p=prefix: k.startswith(p))
            written.append(f"{name}.{col['A2']}: {pkg} -> {cfg.level1}" + (f" ({', '.join('required' if k == REQUIRED else 'default' for k in rest)} stay)" if rest else ""))
        target.save()
        if all(_noise(op, path) for op, path, _, _ in layer.delta.lines):
            shutil.rmtree(layer.dir)
            if layer.resources.folder.is_dir():
                shutil.rmtree(layer.resources.folder)
            written.append(f"{name} layer of {pkg}: nothing of its own left, deleted")
        else:
            layer.save()
            written.append(f"{name} layer of {pkg}: kept ({sum(not _noise(op, path) for op, path, _, _ in layer.delta.lines)} line(s) of its own)")
    return "\n".join(lines + written + [f"split {len(found)} finding(s) into {cfg.level1}"]), 0
