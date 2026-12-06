"""An entity (object) schema: Schemas/<Name>/ (EntitySchemaManager) and Resources/<Name>.Entity/.

metadata.json is a diff against the parent schema (BaseEntity, BaseLookup, or the base object a
replacing schema extends); `effective` is parent + diff. Columns this package adds are the
`+ MetaData.Schema.D2 {column}` lines and are edited in place; changes to inherited columns and
to object flags become `= / + / -` lines picked by comparing with the parent, so they need a
known parent: BaseEntity / BaseLookup ship as assets, own objects of the workspace are read,
and any other base (a replacing Contact, an object derived from Account) is fetched from an
environment once and cached (entity.hierarchy, `objects.py base`). Without one, only the columns
this package adds can be changed.

After a push the platform updates the table itself (columns, indexes, constraints) - unless the
object is virtual or a DB view: then it leaves the table alone. `entity.database.check` compares.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

from ..diff import SchemaDiff, path_of
from ..files import ALL_DATA_VALUE_TYPES, ONLY_83, dump_json, is_uid, new_uid, read_text, write_text
from ..resources import Resources
from ..schema import WARNING, Descriptor, Schema
from ..workspace import Package, Workspace
from .hierarchy import fetch_base, load_base, save_base
from .catalog import (BASE_ENTITY_UID, BASE_LOOKUP_UID, COLUMN_FLAGS, OBJECT_FLAGS, PARENT_NAMES, STOCK_ENTITIES, column_flags,
                      ordered_column, stock_parent, template)

COLUMNS = "MetaData.Schema.D2"
NAME_RE = re.compile(r"[A-Za-z][A-Za-z0-9_]*")
TEXT_WIDTH = {"ShortText": 50, "MediumText": 250, "LongText": 500, "MaxSizeText": 10 ** 9}  # a type may only grow along this
DEFAULT_VERSION = "8.2.3.1351"

# Designer-exported E12 blocks for system-variable defaults (objects/tests/fixtures/system_defaults.json)
SYSTEM_DEFAULT_BLOCKS: dict[tuple[str, str], dict] = {
    ("now", "DateTime"): {"FB1": 3, "FB2": "d7c295d3-3146-4ee1-ac49-3a7bd0edc45d"},
    ("now", "Date"): {"FB1": 3, "FB2": "91bd3856-9686-4eb2-9e7c-99f1e6ca0f02"},
    ("user", "Contact"): {"FB1": 3, "FB2": "4f367ca9-549b-4a1a-b64e-a40123f52ac0"},
    ("user", "SysAdminUnit"): {"FB1": 3, "FB2": "b70afa32-18c9-4e69-949e-89ddac35ca98"},
}
_USER_DEFAULT_REFS: dict[str, str] = {
    STOCK_ENTITIES["Contact"].lower(): "Contact",
    STOCK_ENTITIES["SysAdminUnit"].lower(): "SysAdminUnit",
}
_SYSTEM_DEFAULT_BY_FB2: dict[str, str] = {
    block["FB2"].lower(): word for (word, _), block in SYSTEM_DEFAULT_BLOCKS.items()
}


def system_default_word(e12: dict) -> str | None:
    """Return 'now' or 'user' when `e12` matches one of the four system-variable default blocks, else None."""
    if not isinstance(e12, dict) or e12.get("FB1") != 3 or set(e12) != {"FB1", "FB2"}:
        return None
    return _SYSTEM_DEFAULT_BY_FB2.get(str(e12.get("FB2", "")).lower())


def default_block(col: dict, value) -> dict | None:
    """Build the E12 default dict for `col` from `value` (None removes, 'now'/'user' -> system variable, else constant)."""
    if value is None:
        return None
    if value == "now":
        col_type = ALL_DATA_VALUE_TYPES.get(col.get("S2"))
        if col_type not in ("DateTime", "Date"):
            raise ValueError("now needs a date or date-time column")
        return dict(SYSTEM_DEFAULT_BLOCKS[("now", col_type)])
    if value == "user":
        col_type = ALL_DATA_VALUE_TYPES.get(col.get("S2"))
        target = _USER_DEFAULT_REFS.get((col.get("S4") or "").lower()) if col_type == "Lookup" else None
        if target is None:
            raise ValueError("user needs a Contact or SysAdminUnit lookup")
        return dict(SYSTEM_DEFAULT_BLOCKS[("user", target)])
    return {"FB1": 1, "FB2": str(value)}  # booleans as "True" / "False", the designer's spelling


def entity_uid(workspace, ref: str, env: str | None = None) -> str:
    """The base UId of the object `ref` (a UId is returned as given): the workspace, the stock catalogue, then `env`."""
    if is_uid(ref):
        return ref.lower()
    hits = workspace.find(ref, "EntitySchemaManager")
    if hits:
        return hits[0]["base"]
    if ref in STOCK_ENTITIES:
        return STOCK_ENTITIES[ref]
    if env:
        from ..clio import Clio
        from ..records import quote
        rows = Clio(env).sql(f'select "UId"::text uid from "SysSchema" where "Name" = {quote(ref)} '
                             """and "ManagerName" = 'EntitySchemaManager' and not "ExtendParent" limit 1""")
        if rows:
            return rows[0]["uid"].lower()
    raise KeyError(f"object {ref!r} is neither in the workspace nor a stock object"
                   + (f" nor on {env}" if env else "; pass its UId or --env <env>"))


def resolve_own_parent(package: Path, parent: str) -> tuple["EntitySchema", Path]:
    """Resolve an own parent object in `package` or its workspace; check DependsOn when in another package."""
    target = Path(package)
    pkg = Package(target)
    parent_pkg: Path | None = None
    parent_name = parent
    pkg_sdir = target / "Schemas" / parent
    if (pkg_sdir / "metadata.json").is_file() and (pkg_sdir / "descriptor.json").is_file():
        cand = EntitySchema(target, parent)
        if not cand.replacing and cand.descriptor.data.get("ManagerName") == "EntitySchemaManager":
            parent_pkg, parent_name = target, cand.name
    if parent_pkg is None:
        ws = Workspace(target)
        own_hits = [s for s in ws.find(parent, "EntitySchemaManager") if s["uid"] == s["base"]]
        hit = next((s for s in own_hits if s["name"] == parent), own_hits[0] if own_hits else None)
        if hit is not None:
            parent_pkg, parent_name = hit["dir"].parent.parent, hit["name"]
    if parent_pkg is None:
        if parent in STOCK_ENTITIES:
            raise ValueError(f"parent {parent}: objects.py new knows BaseEntity and BaseLookup templates; "
                             "other parents need an offline asset or --env <env> (also see objects.py base)")
        raise ValueError(f"parent {parent}: not an object of the package or its workspace; "
                         "use an offline stock asset or fetch the parent with --env <env> (also see objects.py base)")
    if parent_pkg.resolve() != target.resolve():
        parent_pkg_name = Package(parent_pkg).name
        deps = {d.get("Name") for d in (pkg.descriptor.get("DependsOn") or [])}
        if parent_pkg_name not in deps:
            raise ValueError(
                f"stop: parent {parent_name} lives in {parent_pkg_name}: "
                f"run push.py deps {target.name} -e <env> --add {parent_pkg_name} first"
            )
    parent_ent = EntitySchema(parent_pkg, parent_name)
    if parent_ent.effective is None:
        raise ValueError(
            f"parent {parent_name}: base {parent_ent.parent_name} is not known here; "
            f"fetch it first: objects.py base {parent_pkg} {parent_name} --env <env>"
        )
    return parent_ent, parent_pkg


class EntitySchema(Schema):
    RESOURCE_SUFFIX = "Entity"

    def load_metadata(self, text: str) -> None:
        self.full = text.lstrip().startswith("{")  # one package in the corpus stores the whole schema
        self.delta = None if self.full else SchemaDiff(text, self.newline)
        self.meta = json.loads(text) if self.full else None
        self.properties_path = self.dir / "properties.json"
        self.properties_text, self.properties_bom = read_text(self.properties_path) if self.properties_path.is_file() else ("", True)
        self.properties = json.loads(self.properties_text)["Properties"] if self.properties_text else {}
        self._parent: dict | None | bool = False  # False = not resolved yet
        self._base_info: dict | None = None

    def render_metadata(self) -> str:
        return dump_json(self.meta, self.newline) if self.full else self.delta.render()

    def files(self):
        out = super().files()
        if self.properties_text:
            text = dump_json({"Properties": self.properties}, self.newline)
            out[self.properties_path] = (self.properties_text if json.loads(self.properties_text)["Properties"] == self.properties else text, self.properties_bom)
        return out

    # ======================================================================= #
    # Reading
    # ======================================================================= #

    @property
    def uid(self) -> str:
        return self.descriptor.data["UId"]

    @property
    def replacing(self) -> bool:
        return bool(self.descriptor.data.get("ExtendParent"))

    @property
    def parent_uid(self) -> str | None:
        parent = self.descriptor.data.get("Parent") or {}
        return (parent.get("UId") or "").lower() or None

    @property
    def parent_name(self) -> str | None:
        return (self.descriptor.data.get("Parent") or {}).get("Name")

    @property
    def version(self) -> str:
        return (self.meta["MetaData"]["Schema"] if self.full else {}).get("B8") or (self.delta.value("MetaData.Schema.B8") if self.delta else None) or DEFAULT_VERSION

    @property
    def is_83(self) -> bool:
        return tuple(int(x) for x in self.version.split(".")[:2]) >= (8, 3)

    @property
    def parent(self) -> dict | None:
        """The effective parent schema, when it can be known here."""
        if self._parent is False:
            self._parent = stock_parent(self.parent_uid) if self.parent_uid in PARENT_NAMES else None
            cached = load_base(self.package, self.parent_name) if self._parent is None and self.parent_name else None
            if cached:
                self._parent = cached["schema"]
                self._base_info = {k: v for k, v in cached.items() if k != "schema"}
            if self._parent is None and self.parent_uid:
                for s in self.workspace.find(self.parent_uid, "EntitySchemaManager"):
                    if s["uid"] == s["base"] and s["dir"] != self.dir:  # an own object of the workspace
                        self._parent = EntitySchema(s["dir"].parent.parent, s["name"]).effective
                        break
            if self._parent is None and self.parent_uid not in PARENT_NAMES:
                self._parent = stock_parent(self.parent_uid)
        return self._parent

    @property
    def base_info(self) -> dict | None:
        """Where a fetched base came from (env, date, merge chain), or None."""
        self.parent
        return self._base_info

    @property
    def effective(self) -> dict | None:
        if self.full:
            return self.meta["MetaData"]["Schema"]
        return self.delta.apply(self.parent) if self.parent is not None else None

    def own_columns(self) -> list[dict]:
        """Columns this package adds (live dicts)."""
        return self.meta["MetaData"]["Schema"].get("D2", []) if self.full else self.delta.added_items(COLUMNS)

    def columns(self) -> list[dict]:
        """Every column when the parent is known, else the ones this package adds."""
        eff = self.effective
        return eff.get("D2", []) if eff is not None else self.own_columns()

    def column(self, name: str) -> dict:
        for c in self.columns():
            if c["A2"] == name:
                return c
        raise KeyError(f"no column {name!r} in {self.name}; have {[c['A2'] for c in self.columns()]}")

    def is_own(self, column: dict) -> bool:
        return any(c["UId"] == column["UId"] for c in self.own_columns())

    def flag(self, name: str) -> bool | None:
        """An object flag (OBJECT_FLAGS) in the effective schema; None when the parent is unknown."""
        eff = self.effective
        return None if eff is None else bool(eff.get(OBJECT_FLAGS[name][0]))

    def ref_name(self, uid: str | None) -> str | None:
        if not uid:
            return None
        return self.workspace.name_of(uid) or next((n for n, u in STOCK_ENTITIES.items() if u == uid.lower()), uid)

    def _ref_uid(self, ref: str, env: str | None = None) -> str:
        return entity_uid(self.workspace, ref, env)

    # ======================================================================= #
    # Changing
    # ======================================================================= #

    def _require_diff(self) -> None:
        if self.full:
            raise ValueError(f"{self.name} stores its whole schema (not a diff); edit it in the designer")

    def _require_parent(self, what: str) -> dict:
        if self.parent is None:
            raise ValueError(f"{what} needs the base of {self.name} ({self.parent_name}); fetch it once: "
                             f"objects.py base {self.package} {self.name} --env <env>")
        return self.parent

    def add_column(self, name: str, type_name: str, caption: str = "", ref: str | None = None, default=None, **flags) -> dict:
        """A new column the way the designer writes it; a lookup is indexed and a simple list unless the flags say otherwise."""
        self._require_diff()
        if not NAME_RE.fullmatch(name):
            raise ValueError(f"{name!r} is not a valid column name")
        clash = next((c for c in self.columns() if c["A2"].lower() == name.lower()), None)
        if clash is not None:
            info = None if self.is_own(clash) else self.base_info
            if info:  # D71: a day-old cache may still list a column the site has dropped
                raise ValueError(f"column {name} exists in the base cached {info['fetched'][:10]} from {info['env']}; "
                                 f"objects.py base {self.package} {self.name} --env {info['env']} fetches it again "
                                 f"(or column add ... --refresh --env {info['env']})")
            raise ValueError(f"column {name} exists")
        types = {v: k for k, v in ALL_DATA_VALUE_TYPES.items()}
        if type_name not in types:
            raise ValueError(f"unknown type {type_name}; one of {sorted(types)}")
        if type_name in ONLY_83 and not self.is_83:
            raise ValueError(f"{type_name} exists only from Creatio 8.3 (the schema says {self.version})")
        col = {"UId": new_uid(), "A2": name, "A3": self.uid, "A4": self.uid, "A5": self.delta.value("MetaData.Schema.A5") or self.uid,
               "S2": types[type_name]}
        if type_name == "Lookup":
            if not ref:
                raise ValueError("a lookup needs ref (the referenced object)")
            col.update({"S4": self._ref_uid(ref), "E6": True, "E20": True, "E17": f"{name}Id", "E18": f"{name}Name"})
        if default is not None:
            col["E12"] = default_block(col, default)
        self._apply_flags(col, flags)
        self.delta.add_item(COLUMNS, ordered_column(col))
        self.resources.set(f"Columns.{name}.Caption", caption or name, ["en-US"])  # the designer writes column captions to en-US
        return col

    @staticmethod
    def _reorder(col: dict) -> None:
        ordered = ordered_column(col)
        col.clear()
        col.update(ordered)

    @staticmethod
    def _apply_flags(col: dict, flags: dict) -> None:
        for flag, on in flags.items():
            if flag.replace("_", "-") not in COLUMN_FLAGS:
                raise ValueError(f"unknown column flag {flag}; one of {sorted(COLUMN_FLAGS)}")
            key, on_value, off_value = COLUMN_FLAGS[flag.replace("_", "-")]
            value = on_value if on else off_value
            if value is None:
                col.pop(key, None)
            else:
                col[key] = value

    def set_column(self, name: str, **flags) -> None:
        """Change flags of a column: in place for a column this package adds, as diff lines for an inherited one."""
        self._require_diff()
        col = self.column(name)
        own = next((c for c in self.own_columns() if c["UId"] == col["UId"]), None)
        if own is not None:
            self._apply_flags(own, flags)
            self._reorder(own)
            return
        parent = self._require_parent(f"changing the inherited column {name}")
        for flag, on in flags.items():
            key, on_value, off_value = COLUMN_FLAGS[flag.replace("_", "-")]
            value = on_value if on else off_value
            path = path_of("D2", (col["UId"],), key)
            if value is None:
                self.delta.delete(parent, path)
            else:
                self.delta.set(parent, path, value)

    def set_default(self, name: str, value) -> None:
        """A constant or system-variable ('now'/'user') default (None removes it): in place for an own column, a diff line for an inherited one."""
        self._require_diff()
        col = self.column(name)
        own = next((c for c in self.own_columns() if c["UId"] == col["UId"]), None)
        default = default_block(col, value)
        if own is not None:
            if default is None:
                own.pop("E12", None)
            else:
                own["E12"] = default
                self._reorder(own)
            return
        parent, path = self._require_parent(f"changing the default of {name}"), path_of("D2", (col["UId"],), "E12")
        if default is None:
            self.delta.delete(parent, path)
        else:
            self.delta.set(parent, path, default)

    def set_type(self, name: str, type_name: str) -> None:
        """Widen a text column (ShortText -> MediumText -> LongText -> MaxSizeText); anything else could cut or lose
        the data already in the table, so it is refused."""
        self._require_diff()
        col = self.column(name)
        current = ALL_DATA_VALUE_TYPES.get(col.get("S2"))
        if current not in TEXT_WIDTH or type_name not in TEXT_WIDTH or TEXT_WIDTH[type_name] <= TEXT_WIDTH[current]:
            raise ValueError(f"{name}: {current} -> {type_name} is refused; only a text column can grow "
                             f"({' -> '.join(TEXT_WIDTH)})")
        uid = {v: k for k, v in ALL_DATA_VALUE_TYPES.items()}[type_name]
        own = next((c for c in self.own_columns() if c["UId"] == col["UId"]), None)
        if own is not None:
            own["S2"] = uid
        else:
            self.delta.set(self._require_parent(f"changing the type of {name}"), path_of("D2", (col["UId"],), "S2"), uid)

    def set_ref(self, name: str, ref: str, env: str | None = None) -> str:
        """Point a lookup column this package adds at another object, in place: same UId, caption and flags. Returns the new UId."""
        self._require_diff()
        col = next((c for c in self.own_columns() if c["A2"] == name), None)
        if col is None:
            raise ValueError(f"{name} is not a column this package adds; the reference of an inherited column belongs to the base")
        if "S4" not in col:
            raise ValueError(f"{name} is not a lookup")
        col["S4"] = self._ref_uid(ref, env)
        return col["S4"]

    def remove_column(self, name: str) -> str:
        """Remove a column this package adds; returns its UId. The table column and its data are the platform's business."""
        self._require_diff()
        col = next((c for c in self.own_columns() if c["A2"] == name), None)
        if col is None:
            raise ValueError(f"{name} is not a column this package adds; inherited columns cannot be removed")
        if self.delta.value("MetaData.Schema.D4") == col["UId"]:
            raise ValueError(f"{name} is the display column; set another one first")
        self.delta.remove_item(COLUMNS, col["UId"])
        self.resources.remove_prefix(f"Columns.{name}")
        return col["UId"]

    def set_flag(self, name: str, on: bool) -> None:
        """An object flag (OBJECT_FLAGS): metadata and properties.json together."""
        self._require_diff()
        if name not in OBJECT_FLAGS:
            raise ValueError(f"unknown object flag {name}; one of {sorted(OBJECT_FLAGS)}")
        key, prop = OBJECT_FLAGS[name]
        parent = self._require_parent(f"changing {name}")
        path = path_of(key)
        if on:
            self.delta.set(parent, path, True)
        else:
            self.delta.delete(parent, path)
        if prop and prop in self.properties:
            self.properties[prop] = "True" if on else "False"

    def set_display_column(self, name: str) -> None:
        self._require_diff()
        self.delta.set(self._require_parent("changing the display column"), path_of("D4"), self.column(name)["UId"])

    def set_caption(self, target: str, value: str, cultures: list[str] | None = None) -> str:
        """'' / 'Object' for the object (every culture of the schema by default, and the descriptor), else a column name."""
        if target in ("", "Object", "Caption"):
            self.resources.set("Caption", value, cultures)
            if cultures is None or "en-US" in cultures:
                self.descriptor.set_caption(value)
            return "Caption"
        self.column(target)
        key = f"Columns.{target}.Caption"
        self.resources.set(key, value, cultures or ["en-US"])
        return key

    # ======================================================================= #
    # Checks and reports
    # ======================================================================= #

    def validate(self) -> list[str]:
        problems = []
        cols = self.columns()
        names = [c["A2"].lower() for c in cols]
        problems += [f"duplicate column name {n}" for n in sorted({n for n in names if names.count(n) > 1})]
        prefix = re.match(r"[a-z]+", self.name)
        for c in self.own_columns():
            t = ALL_DATA_VALUE_TYPES.get(c.get("S2"))
            if t is None:
                problems.append(f"column {c['A2']}: unknown data value type {c.get('S2')}")
            elif t in ONLY_83 and not self.is_83:
                problems.append(f"column {c['A2']}: {t} exists only from Creatio 8.3 (the schema says {self.version})")
            if t == "Lookup" and not c.get("S4"):
                problems.append(f"column {c['A2']}: a lookup without a referenced object (S4)")
            if c.get("E8") and c.get("E9"):
                problems.append(f"{WARNING}column {c['A2']}: weak reference (no foreign key) together with cascade delete")
            if not self.resources.get(f"Columns.{c['A2']}.Caption"):
                problems.append(f"{WARNING}column {c['A2']} has no en-US caption")
            if prefix and not self.replacing and not c["A2"].startswith(prefix.group(0)):
                problems.append(f"{WARNING}column {c['A2']} lacks the prefix {prefix.group(0)!r} of the object")
        if self.delta:
            order = self.delta.find(COLUMNS, "~")
            uids = {c["UId"] for c in cols}
            if order and self.effective is not None and set(order[3]) != uids:
                problems.append(f"the column order (~ D2) lists {len(order[3])} columns, the object has {len(uids)}")
        eff = self.effective
        if eff is not None:
            for flag, (key, prop) in OBJECT_FLAGS.items():
                if prop and prop in self.properties and (self.properties[prop] == "True") != bool(eff.get(key)):
                    problems.append(f"{flag}: properties.json says {self.properties[prop]}, the metadata says {bool(eff.get(key))}")
            if (eff.get("D1") or eff.get("D10")) and not self.replacing:
                problems.append(f"{WARNING}the object is {'virtual' if eff.get('D1') else 'a DB view'}: the platform does not create or "
                                f"change its table, so columns, indexes and constraints are not applied on push")
        if not self.resources.get("Caption") and not self.replacing:
            problems.append("the object has no en-US caption")
        missing = [c for c, items in self.resources.cultures.items() if "Caption" not in items]
        if missing and not self.replacing:
            problems.append(f"{WARNING}no object caption in {len(missing)} culture(s) ({', '.join(missing[:3])}...): they show the parent's caption")
        return problems

    def describe_column(self, c: dict, culture: str | None = None) -> str:
        """One column line. With `culture` the caption of that culture follows the name (`UsrDate  'Date'  DateTime`; nothing when the
        culture has none); without it the en-US caption closes the line, as `inspect` and `column` print it."""
        t = ALL_DATA_VALUE_TYPES.get(c.get("S2"), c.get("S2"))
        ref = f" -> {self.ref_name(c.get('S4'))}" if c.get("S4") else ""
        default = f" default={c['E12'].get('FB2', c['E12'])!r}" if isinstance(c.get("E12"), dict) else ""
        flags = column_flags(c)
        tail = f"{t}{ref}{default}{'  [' + ', '.join(flags) + ']' if flags else ''}"
        if culture:
            caption = self.resources.get(f"Columns.{c['A2']}.Caption", culture)
            return f"    {c['A2']:<28} " + (f"{caption!r}  " if caption else "") + tail
        caption = self.resources.get(f"Columns.{c['A2']}.Caption")
        return f"    {c['A2']:<28} {tail}{'  ' + repr(caption) if caption else ''}"

    def describe(self) -> str:
        kind = "replacing" if self.replacing else "own"
        caption = self.resources.get("Caption") or self.descriptor.data.get("Caption")
        lines = [f"{self.name}: {caption!r}  {kind} object, parent {self.parent_name}, created in {self.version}, uid={self.uid}"]
        eff = self.effective
        if eff is None:
            lines.append(f"  base {self.parent_name} is not known here (objects.py base ... --env): showing the columns this package adds")
        else:
            if self.base_info:
                lines.append(f"  base: fetched from {self.base_info['env']} on {self.base_info['fetched']}, merged from {' > '.join(self.base_info['chain'])}")
            on = [f for f in OBJECT_FLAGS if self.flag(f)]
            lines.append(f"  flags: {', '.join(on) or '-'}")
            display = next((c["A2"] for c in eff.get("D2", []) if c["UId"] == eff.get("D4")), None)
            lines.append(f"  display column: {display or '-'}")
        own = self.own_columns()
        lines.append(f"  columns added here ({len(own)}):")
        lines += [self.describe_column(c) for c in own]
        if eff is not None:
            inherited = [c["A2"] for c in eff.get("D2", []) if not self.is_own(c)]
            lines.append(f"  inherited ({len(inherited)}): {', '.join(inherited)}")
        problems = self.validate()
        if problems:
            lines.append("  problems:")
            lines += [f"    - {p}" for p in problems]
        return "\n".join(lines)

    # ======================================================================= #
    # New object
    # ======================================================================= #

    @classmethod
    def create(cls, package: Path, name: str, caption: str, parent: str = "BaseEntity", version: str = DEFAULT_VERSION,
               cultures: list[str] | None = None, *, env: str | None = None) -> "EntitySchema":
        """A new object as the 8.2.3 designer writes it (no columns yet). Its caption goes to every culture of the
        package: a culture without one shows the parent's caption ("Base object")."""
        package = Path(package)
        if not NAME_RE.fullmatch(name):
            raise ValueError(f"{name!r} is not a valid schema name")
        sdir = package / "Schemas" / name
        if sdir.exists():
            raise FileExistsError(sdir)
        parent_uid = {v: k for k, v in PARENT_NAMES.items()}.get(parent)
        parent_eff = None
        pkg = Package(package)
        if parent_uid is None:
            workspace = Workspace(package)
            if any(s["uid"] == s["base"] for s in workspace.find(parent, "EntitySchemaManager")):
                parent_ent, _ = resolve_own_parent(package, parent)
                parent_uid, parent, parent_eff = parent_ent.uid, parent_ent.name, parent_ent.effective
            else:
                base = load_base(package, parent)
                if base is None:
                    parent_uid = STOCK_ENTITIES.get(parent)
                    parent_eff = stock_parent(parent_uid)
                if base is None and parent_eff is None and env:
                    from ..clio import Clio

                    base = fetch_base(Clio(env), parent, pkg.name)
                    save_base(package, base)
                if base:
                    parent_uid, parent_eff = base["uid"], base["schema"]
                if parent_eff is None:
                    resolve_own_parent(package, parent)  # raises the missing-parent diagnostic
        uid, events_uid = new_uid(), new_uid()
        created_in = pkg.created_in_uid()
        prefix = re.match(r"[a-z]*", name).group(0)
        events_name = f"{prefix}Entity_{events_uid.replace('-', '')[:7]}EventsProcess"
        if parent_eff is None:
            meta = template(parent)
            for k, v in {"uid": uid, "name": name, "created_in": created_in, "package": pkg.uid, "version": version,
                         "events_uid": events_uid, "events_name": events_name}.items():
                meta = meta.replace("{" + k + "}", v)
            props = {
                "AdministratedByColumns": "False", "AdministratedByOperations": "False", "AdministratedByRecords": "False",
                "CreatedInVersion": version, "IsSSPAvailable": "False", "IsTrackChangesInDB": "False",
                "IsVirtual": "False", "UseLiveEditing": "False",
            }
        else:
            d = SchemaDiff("")
            for key, val in (
                ("UId", uid), ("A2", name), ("A5", created_in), ("B6", pkg.uid), ("B8", version),
                ("EG1.UId", events_uid), ("EG1.A2", events_name), ("EG1.A5", created_in),
            ):
                d.put("=", "MetaData.Schema." + key, val)
            d.set(parent_eff, "MetaData.Schema.EG1.B8", version)
            if isinstance(parent_eff.get("EG1"), dict) and "UId" in parent_eff["EG1"]:
                d.set(parent_eff, "MetaData.Schema.EG1.BK8", parent_eff["EG1"]["UId"])
            d.put("=", "MetaData.Schema.D8", parent_uid)
            d.put("~", COLUMNS, [c["UId"] for c in parent_eff.get("D2", [])])
            d.set(parent_eff, "MetaData.Schema.D20.A2", f"{name}Events")
            if "D36" in parent_eff:
                d.set(parent_eff, "MetaData.Schema.D36.A3", uid)
                d.set(parent_eff, "MetaData.Schema.D36.BS1", False)
            d.delete(parent_eff, "MetaData.Schema.D1")
            if parent_eff.get("B7") is not False:
                d.set(parent_eff, "MetaData.Schema.B7", False)
            meta = d.render()
            eff_preview = d.apply(parent_eff)
            props = {prop: "True" if eff_preview.get(key) else "False" for key, prop in OBJECT_FLAGS.values() if prop}
            props["CreatedInVersion"] = version
            props = dict(sorted(props.items()))
        write_text(sdir / "metadata.json", meta, False)
        desc = Descriptor.new(sdir / "descriptor.json", {"UId": uid, "Name": name, "ModifiedOnUtc": "", "Parent": {"UId": parent_uid, "Name": parent},
                                                          "ManagerName": "EntitySchemaManager", "Caption": caption, "DependsOn": []})
        write_text(desc.path, desc.text, True)
        write_text(sdir / "properties.json", dump_json({"Properties": props}), True)
        write_text(sdir / f"{name}.cs", "", False)
        ent = cls(package, name)
        known = sorted({p.name[len("resource."):-len(".xml")] for p in package.glob("Resources/*/resource.*.xml")})
        ent.resources = Resources.empty(ent.resources.folder, cultures or known or ["en-US"])
        ent.resources.set("Caption", caption)
        ent.resources.set("EventsProcessSchema.Caption", "Business process", ["en-US"])
        ent.save()
        Workspace.forget(package.parent)
        return ent

    @classmethod
    def create_replacing(cls, package: Path, name: str, version: str = DEFAULT_VERSION) -> "EntitySchema":
        """A replacing copy of `name` in `package`, written like the 8.2.3 designer does: its own events process
        (EG1, inheriting the base's one through BK8), B7 true, D8 the base. Needs the base fetched (load_base)."""
        package = Path(package)
        sdir = package / "Schemas" / name
        if sdir.exists():
            raise FileExistsError(sdir)
        base = load_base(package, name)
        if base is None:
            raise ValueError(f"fetch the base of {name} first: objects.py base {package} {name} --env <env>")
        parent, pkg = base["schema"], Package(package)
        uid, events_uid, created_in = new_uid(), new_uid(), pkg.created_in_uid()
        prefix = re.match(r"[a-z]*", pkg.name).group(0)
        d = SchemaDiff("")
        for path, value in (("UId", uid), ("A5", created_in), ("B6", pkg.uid), ("B8", version),
                            ("EG1.UId", events_uid), ("EG1.A2", f"{prefix}Entity_{events_uid.replace('-', '')[:7]}EventsProcess"),
                            ("EG1.A5", created_in), ("EG1.B8", version), ("EG1.BK8", parent["EG1"]["UId"]), ("EG1.BK15", []),
                            ("D36.A3", uid), ("D36.BS1", False)):
            d.set(parent, "MetaData.Schema." + path, value)
        d.put("+", "MetaData.Schema.B7", True)  # the designer writes both although the merged base already has them
        d.put("=", "MetaData.Schema.D8", base["uid"])
        write_text(sdir / "metadata.json", d.render(), False)
        desc = Descriptor.new(sdir / "descriptor.json", {"UId": uid, "Name": name, "ModifiedOnUtc": "", "Parent": {"UId": base["uid"], "Name": name},
                                                          "ExtendParent": True, "ManagerName": "EntitySchemaManager", "Caption": base["caption"], "DependsOn": []})
        write_text(desc.path, desc.text, True)
        props = {prop: "True" if parent.get(key) else "False" for key, prop in OBJECT_FLAGS.values() if prop}
        props["CreatedInVersion"] = version
        write_text(sdir / "properties.json", dump_json({"Properties": dict(sorted(props.items()))}), True)
        write_text(sdir / f"{name}.cs", "", False)
        ent = cls(package, name)
        ent.resources = Resources.empty(ent.resources.folder, ["en-US"])
        ent.resources.set("EventsProcessSchema.Caption", "Business process", ["en-US"])
        ent.save()
        return ent
