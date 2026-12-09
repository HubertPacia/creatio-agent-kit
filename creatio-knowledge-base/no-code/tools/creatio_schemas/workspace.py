"""Packages and the workspace around them: schema lookup by name or UId, entity columns, page models."""

from __future__ import annotations

import os
import re
from pathlib import Path

from .files import DATA_VALUE_TYPES, is_uid, load_json, read_text

# Columns every entity inherits from BaseEntity; a package copy of an entity does not list them.
BASE_COLUMNS = {"Id": ("Guid", None), "CreatedOn": ("DateTime", None), "CreatedBy": ("Lookup", "Contact"), "ModifiedOn": ("DateTime", None),
                "ModifiedBy": ("Lookup", "Contact"), "ProcessListeners": ("Integer", None)}
DIFF_LINE_RE = re.compile(r"^([=+\-~]) (MetaData\.Schema\S*)(?: (.*))?$")

_CACHE: dict[Path, tuple[tuple, list[dict]]] = {}


def _fingerprint(root: Path) -> tuple:
    """Fingerprint of root folder and every */Schemas folder under it (based on directory mtimes)."""
    root = root.resolve()
    try:
        fp = [os.stat(root).st_mtime_ns]
    except (OSError, AttributeError):
        return None
    for schemas_dir in sorted(root.glob("*/Schemas")):
        try:
            fp.append(os.stat(schemas_dir).st_mtime_ns)
        except (OSError, AttributeError):
            return None
    return tuple(fp)


def _depth(text: str) -> int:
    """Brackets a JSON fragment leaves open (strings ignored)."""
    bare = re.sub(r'"(?:[^"\\]|\\.)*"', "", text)
    return sum(bare.count(c) for c in "{[") - sum(bare.count(c) for c in "}]")


def parse_diff(text: str) -> list[tuple[str, str, str]]:
    """Lines of a replacing schema's metadata.json (`op path value`, values may span lines) as (op, path, value), the lines
    of a value joined by CRLF. Two forms of the platform's own files are read as meant: an operation line met inside a value
    that has not closed (`~ MetaData.Schema.D2 [order]` before a column's last `}`) comes after that value, and blank lines
    after a value are not part of it. LF files read the same."""
    ops, deferred, depth = [], [], 0
    for line in text.replace("\r\n", "\n").split("\n"):
        m = DIFF_LINE_RE.match(line)
        if m and depth > 0:
            deferred.append(m)
            continue
        if m:
            ops.append([m.group(1), m.group(2), [m.group(3) or ""]])
            depth = _depth(m.group(3) or "")
        elif ops:
            ops[-1][2].append(line)
            depth += _depth(line)
            if depth <= 0 and deferred:
                ops += [[d.group(1), d.group(2), [d.group(3) or ""]] for d in deferred]
                deferred = []
    ops += [[d.group(1), d.group(2), [d.group(3) or ""]] for d in deferred]  # a value that never closed: keep them anyway
    for op in ops:
        while len(op[2]) > 1 and not op[2][-1].strip():
            op[2].pop()
    return [(op, path, "\r\n".join(v)) for op, path, v in ops]


class Package:
    """A package folder: descriptor.json, Schemas/, Resources/."""

    def __init__(self, path: Path):
        self.path = Path(path)
        self.descriptor = load_json(read_text(self.path / "descriptor.json")[0])["Descriptor"]

    @property
    def uid(self) -> str:
        return self.descriptor["UId"]

    @property
    def name(self) -> str:
        return self.descriptor["Name"]

    def created_in_uid(self) -> str:
        """A5 (CreatedInPackageId) as the package's existing schemas carry it; the package UId when it has none."""
        for meta in self.path.glob("Schemas/*/metadata.json"):
            hit = re.search(r'"A5": "([0-9a-f-]{36})"|MetaData\.Schema\.A5 "([0-9a-f-]{36})"', read_text(meta)[0][:2000])
            if hit:
                return hit.group(1) or hit.group(2)
        return self.uid


def _by_key(schemas: list[dict]) -> dict[str, list[dict]]:
    """{name (lower) | uid | base uid: schemas in list order} - what `find` answers from."""
    by_key: dict[str, list[dict]] = {}
    for s in schemas:
        for k in {s["name"].lower(), s["uid"], s["base"]}:
            by_key.setdefault(k, []).append(s)
    return by_key


class Workspace:
    """Every schema descriptor in the packages folder that holds a package (the clio workspace layout)."""

    scans: int = 0

    def __init__(self, package: Path):
        self.root = Path(package).parent
        fp = _fingerprint(self.root)
        
        if fp and fp in _CACHE:
            cached_schemas, by_key = _CACHE[fp]
            self.schemas = list(cached_schemas)
        else:
            self.schemas: list[dict] = []
            for desc in sorted(self.root.glob("*/Schemas/*/descriptor.json")):
                try:
                    d = load_json(read_text(desc)[0])["Descriptor"]
                except (ValueError, KeyError):
                    continue
                uid = d["UId"].lower()
                self.schemas.append({"name": d["Name"], "uid": uid, "manager": d.get("ManagerName"), "dir": desc.parent,
                                     "base": (d.get("Parent") or {}).get("UId", uid).lower() if d.get("ExtendParent") else uid,
                                     "caption": d.get("Caption", d["Name"])})
            Workspace.scans += 1
            by_key = _by_key(self.schemas)
            if fp:
                _CACHE[fp] = (self.schemas, by_key)
        self._by_key = (self.schemas, by_key)  # shared by every Workspace of the root: who_sets opens one per process

    @staticmethod
    def forget(root: Path | None = None) -> None:
        """Clear the cache (all roots when root is None)."""
        global _CACHE
        if root is None:
            _CACHE.clear()
        else:
            root = Path(root).resolve()
            fp = _fingerprint(root)
            if fp and fp in _CACHE:
                del _CACHE[fp]

    # -- schemas ------------------------------------------------------------- #

    def find(self, name_or_uid: str, manager: str | None = None) -> list[dict]:
        """Every copy of a schema (own and replacing), matched by name, UId or base UId."""
        if self._by_key[0] is not self.schemas:  # whoever assigns `schemas` gets a fresh index
            self._by_key = (self.schemas, _by_key(self.schemas))
        return [s for s in self._by_key[1].get(name_or_uid.lower(), []) if manager is None or s["manager"] == manager]

    _GUID_RE = re.compile(r"\b[0-9a-fA-F]{8}-(?:[0-9a-fA-F]{4}-){3}[0-9a-fA-F]{12}\b")

    def lookup_rows(self) -> dict[str, dict[str, str]]:
        """{schema name: {row Id (lower case): Name}} from the data bindings of every package in the workspace (read once per Workspace).
        A Name kept only in `Data/<B>/Localization/data.<culture>.json` is read too (`en-US` first, then the other cultures in name order);
        a row with an Id and no Name anywhere is listed with an empty Name, so its Id stays usable."""
        if getattr(self, "_rows", None) is None:
            rows_by_schema: dict[str, dict[str, str]] = {}
            for ddir in sorted(self.root.glob("*/Data/*")):
                try:
                    desc = load_json(read_text(ddir / "descriptor.json")[0])["Descriptor"]
                    by_uid = {str(c.get("ColumnUId", "")).lower(): c.get("ColumnName") for c in desc.get("Columns", [])}
                    files = [ddir / "data.json"] + sorted((ddir / "Localization").glob("data.*.json"), key=lambda f: (f.name != "data.en-US.json", f.name))
                    target = rows_by_schema.setdefault((desc.get("Schema") or {}).get("Name", ddir.name), {})
                except (OSError, ValueError, KeyError):
                    continue
                for i, f in enumerate(files):
                    try:
                        rows = load_json(read_text(f)[0])["PackageData"]
                    except (OSError, ValueError, KeyError):
                        continue
                    for row in rows:
                        cells = {(c.get("ColumnName") or by_uid.get(str(c.get("SchemaColumnUId", "")).lower())): c.get("Value") for c in row.get("Row", [])}
                        rid = str(cells.get("Id", "")).lower()
                        if self._GUID_RE.fullmatch(rid) and (cells.get("Name") or (i == 0 and rid not in target)):
                            if cells.get("Name") and target.get(rid):
                                continue  # first culture wins
                            target[rid] = str(cells.get("Name") or "")
            self._rows = rows_by_schema
        return self._rows

    def lookup_captions(self) -> dict[str, str]:
        """{row Id (lower case): Name} over every lookup the bindings hold."""
        rows = self.lookup_rows()
        if getattr(self, "_captions", (None,))[0] is not rows:  # keyed on the rows object: whoever assigns `_rows` (proc.py find: {}) resets the cache
            self._captions = (rows, {i: n for r in rows.values() for i, n in r.items() if n})
        return self._captions[1]

    def lookup_value(self, schema: str | None, text: str) -> tuple[str, str] | None:
        """(row Id, Name) of a lookup row given by its Id or its Name (case-blind) in the bindings of `schema` (any lookup when None), else None."""
        bound = self.lookup_rows()
        schema = schema if schema in bound else None  # no binding of that lookup here (a platform one): any lookup, as before
        for name, rows in bound.items():
            if schema and name != schema:
                continue
            if text.lower() in rows:
                return text, rows[text.lower()]
            for i, n in rows.items():
                if n.lower() == text.lower():
                    return i, n
        return None

    def captioned(self, text: str) -> str:
        """`text` with each lookup row Id the workspace's bindings know shown as `Done (<id>)`."""
        names = self.lookup_captions()
        return self._GUID_RE.sub(lambda m: f"{names[m.group(0).lower()]} ({m.group(0)})" if m.group(0).lower() in names else m.group(0), text) if names else text

    def name_of(self, uid: str | None) -> str | None:
        hits = self.find(uid) if uid else []
        return hits[0]["name"] if hits else None

    def uid_of(self, name_or_uid: str, manager: str) -> str:
        """The base UId of a schema (what references store); a UId is returned as given."""
        if is_uid(name_or_uid):
            return name_or_uid.lower()
        hits = self.find(name_or_uid, manager)
        if not hits:
            raise KeyError(f"{manager} schema {name_or_uid} not found in {self.root}; pass its UId instead "
                           f"(select \"UId\" from \"SysSchema\" where \"Name\" = '{name_or_uid}' and \"ExtendParent\" = false)")
        return hits[0]["base"]

    def cultures_of(self, name: str) -> list[str]:
        """Cultures the resource files of a schema exist in, over all its copies."""
        return sorted({p.name[len("resource."):-len(".xml")] for h in self.find(name)
                       for p in (h["dir"].parent.parent / "Resources").glob(f"{h['name']}.*/resource.*.xml")})

    # -- entities ------------------------------------------------------------ #

    def columns(self, entity: str, inherited: bool = True) -> dict[str, tuple[str, str | None]]:
        """name -> (data value type name, reference schema name), over every copy of the entity and, with `inherited`, its parent chain."""
        out = dict(BASE_COLUMNS)
        for s in self.find(entity, "EntitySchemaManager"):
            text = read_text(s["dir"] / "metadata.json")[0]
            if text.startswith("{"):
                cols = load_json(text)["MetaData"]["Schema"].get("D2", [])
            else:
                cols = [load_json(v) for op, path, v in parse_diff(text) if op in "+=" and path == "MetaData.Schema.D2" and v.startswith("{")]
            for c in cols:
                out[c["A2"]] = (DATA_VALUE_TYPES.get(c.get("S2", ""), c.get("S2")), self.ref_name(c.get("S4")))
        own = next((s for s in self.find(entity, "EntitySchemaManager") if s["uid"] == s["base"]), None) if inherited else None
        if own:
            from .entity import EntitySchema  # local: the entity package imports this module
            try:  # the parent chain's columns (a stock BaseLookup, a cached base, a parent of the workspace), as `objects.py inspect` lists them
                parents = EntitySchema(own["dir"].parent.parent, own["name"]).columns()
            except (OSError, ValueError, KeyError):
                parents = []
            for c in parents:
                out.setdefault(c["A2"], (DATA_VALUE_TYPES.get(c.get("S2", ""), c.get("S2")), self.ref_name(c.get("S4"))))
        return out

    def ref_name(self, uid: str | None) -> str | None:
        """The name of a referenced object: the workspace, else the stock catalogue (a platform object such as Account)."""
        if not uid:
            return None
        from .entity.catalog import STOCK_ENTITIES  # local: the catalogue loads its assets on import
        return self.name_of(uid) or next((n for n, u in STOCK_ENTITIES.items() if u == uid.lower()), None)

    def column_uids(self, entity: str) -> dict[str, str]:
        """name -> column UId, over every copy of the entity (what a signal's changed-column list stores)."""
        out = {}
        for s in self.find(entity, "EntitySchemaManager"):
            text = read_text(s["dir"] / "metadata.json")[0]
            if text.startswith("{"):
                cols = load_json(text)["MetaData"]["Schema"].get("D2", [])
            else:
                cols = [load_json(v) for op, path, v in parse_diff(text) if op in "+=" and path == "MetaData.Schema.D2" and v.startswith("{")]
            for c in cols:
                if c.get("UId"):
                    out[c["A2"]] = c["UId"].lower()
        return out

    def is_complete(self, name: str, manager: str) -> bool:
        """True when every copy is an own schema: the workspace then sees all of its members."""
        copies = self.find(name, manager)
        return bool(copies) and all(s["uid"] == s["base"] for s in copies)

    # -- Freedom UI pages ----------------------------------------------------- #

    def page_model(self, page: str) -> tuple[dict, dict, set]:
        """(attributes {name: "DS.Column"}, data sources {DS: entity}, element names) over every copy of the page."""
        attrs, sources, elements = {}, {}, set()
        for s in self.find(page, "ClientUnitSchemaManager"):
            for js in s["dir"].glob("*.js"):
                text = read_text(js)[0]
                for marker, value in re.findall(r"/\*\*(SCHEMA_[A-Z_]+)\*/(.*?)/\*\*\1\*/", text, re.S):
                    try:
                        data = load_json(value)
                    except ValueError:
                        continue
                    if marker == "SCHEMA_VIEW_CONFIG_DIFF":
                        elements |= {i["name"] for i in data if isinstance(i, dict) and i.get("name")}
                    elif marker in ("SCHEMA_VIEW_MODEL_CONFIG", "SCHEMA_VIEW_MODEL_CONFIG_DIFF"):
                        blocks = [data.get("attributes", {})] if isinstance(data, dict) else [i.get("values", {}) for i in data if i.get("path") == ["attributes"]]
                        for block in blocks:
                            for name, cfg in block.items():
                                attrs[name] = ((cfg or {}).get("modelConfig") or {}).get("path")
                    elif marker in ("SCHEMA_MODEL_CONFIG", "SCHEMA_MODEL_CONFIG_DIFF"):
                        blocks = [data] if isinstance(data, dict) else [i.get("values", {}) for i in data if i.get("operation") in ("merge", "insert") and i.get("path", []) in ([], ["dataSources"])]
                        for block in blocks:
                            ds = block.get("dataSources", block) if isinstance(block, dict) else {}
                            for k, v in ds.items():
                                if isinstance(v, dict) and (v.get("config") or {}).get("entitySchemaName"):
                                    sources[k] = v["config"]["entitySchemaName"]
        return attrs, sources, elements

    def data_source_paths(self, page: str) -> dict[str, dict[str, str]]:
        """{DS: {attribute: "Lookup.Column"}}: the attributes a data source declares with an entity path, over every copy of the
        page (`config.attributes`, a dict or a list of one-key dicts). A page attribute's `PDS.X` may name one of them (S20-T02)."""
        out: dict[str, dict[str, str]] = {}
        for s in self.find(page, "ClientUnitSchemaManager"):
            for js in s["dir"].glob("*.js"):
                for marker, value in re.findall(r"/\*\*(SCHEMA_MODEL_CONFIG(?:_DIFF)?)\*/(.*?)/\*\*\1\*/", read_text(js)[0], re.S):
                    try:
                        data = load_json(value)
                    except ValueError:
                        continue
                    blocks = [data] if isinstance(data, dict) else [i.get("values", {}) for i in data if isinstance(i, dict)]
                    for block in blocks:
                        ds = block.get("dataSources", block) if isinstance(block, dict) else {}
                        for name, cfg in ds.items() if isinstance(ds, dict) else []:
                            declared = ((cfg or {}).get("config") or {}).get("attributes") if isinstance(cfg, dict) else None
                            if isinstance(declared, list):
                                declared = {k: v for a in declared if isinstance(a, dict) for k, v in a.items()}
                            for attr, spec in (declared or {}).items() if isinstance(declared, dict) else []:
                                if isinstance(spec, dict) and spec.get("path"):
                                    out.setdefault(name, {})[attr] = spec["path"]
        return out
