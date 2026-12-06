"""Process expressions: the designer's UId meta paths <-> readable names (`{Parameter:Name}`, `{Element:El.Parameter:P}`,
`{SysVariable.CurrentUserContact}` for the designer's macro `[#SysVariable.CurrentUserContact#]`).

The codec itself is `expressions.metapath`; `ExpressionCodec` is its `Names` for one process and adds `check`.
"""

from __future__ import annotations

import re

from ..entity.catalog import stock_columns
from ..expressions import metapath
from ..expressions.metapath import LEFTOVER_RE, META_PATH_RE, SUGAR_RE
from ..files import GUID_RE
from .catalog import with_items

SYS_VARIABLE_RE = re.compile(r"\{SysVariable\.([A-Za-z0-9_]+)\}")  # decode needs nothing: metapath turns [#X#] back into {X}
# a field of a collection parameter (the designer's `[Parameter:{field}]` alone, e.g. what a for-each item maps from)
ITEM_RE = re.compile(r"\{Parameter:([A-Za-z0-9_]+)\.Parameter:([A-Za-z0-9_]+)\}")
# a column of a Read data collection, per item: the designer stores [Element:{read}].[Parameter:{nested}] (no collection step)
ELEMENT_ITEM_RE = re.compile(r"\{Element:([A-Za-z0-9_]+)\.Parameter:(ResultCompositeObjectList)\.Parameter:([A-Za-z0-9_-]+)\}")


class ExpressionCodec:
    def __init__(self, proc):
        self.proc = proc

    def _names(self) -> dict[str, str]:
        p = self.proc
        names = {e["UId"]: e["A2"] for e in p.elements}
        for e in p.elements:
            for x in with_items(p.element_params(e)):
                names[x["UId"]] = x["A2"]
            for x in p.element_params(e):  # decodes to {Element:Read.Parameter:ResultCompositeObjectList.Parameter:Col}
                if x["A2"] == "ResultCompositeObjectList":
                    names.update({f["UId"]: f"ResultCompositeObjectList.Parameter:{f['A2']}" for f in x.get("L18") or []})
        for x in p.params:
            names[x["UId"]] = x["A2"]
            names.update({f["UId"]: f"{x['A2']}.Parameter:{f['A2']}" for f in x.get("L18") or []})  # decodes to {Parameter:X.Parameter:F}
        names[p.uid] = p.name
        return names

    def name_of(self, uid: str) -> str | None:
        return self._names().get(uid)

    def uid_of(self, kind: str, name: str, parent: str | None = None) -> str:
        """The `Names` of the codec: a process parameter, an element, an element's parameter, a column of the entity it reads."""
        p = self.proc
        if kind == "Parameter" and parent is None:
            by_name = {x["A2"]: x["UId"] for x in p.params}
            if name not in by_name:
                raise KeyError(f"no process parameter {name!r}")
            return by_name[name]
        if kind == "Element":
            return p.element(name)["UId"]
        if kind == "Parameter":
            return p.element_param(p.element(parent), name)["UId"]
        element, _, pname = parent.partition(".")
        el = p.element(element)
        return self._column_uid(el, p.element_param(el, pname), name)

    def decode(self, text):
        """Meta paths -> {Element:Name.Parameter:Name}; unknown ids are kept; non-strings pass through."""
        return metapath.decode(text, self)

    def _column_uid(self, element: dict, param: dict, ref: str) -> str:
        """A column of the entity a parameter reads: its UId as given, or its name resolved through the workspace."""
        if GUID_RE.fullmatch(ref):
            return ref.lower()
        if param["A2"] == "ResultCompositeObjectList":  # T07's live proof: the platform reads a nested parameter, not a column
            raise ValueError(f"a per-item column of {element['A2']} is {{Element:{element['A2']}.Parameter:ResultCompositeObjectList.Parameter:{ref}}}")
        # a Read data collection names no entity: its records are those of ResultEntity
        entity_uid = param.get("L9") or next((x.get("L9") for x in self.proc.element_params(element) if x["A2"] == "ResultEntity"), None)
        entity = self.proc.workspace.name_of(entity_uid) if entity_uid else None
        uids = self.proc.workspace.column_uids(entity) if entity else {}
        if entity_uid:
            uids = {**(stock_columns("BaseEntity") or {}), **uids}
        if ref not in uids:
            raise KeyError(f"{element['A2']}.{param['A2']}: no column {ref!r}" + (f" on {entity}" if entity else "; the parameter names no entity, give the column's UId"))
        return uids[ref]

    def encode(self, text: str) -> str:
        """{Parameter:Name} / {Element:El.Parameter:P[.EntityColumn:C]} -> meta paths, {SysVariable.X} -> [#SysVariable.X#];
        the rest of the text is kept. A `{...}` reference the codec cannot resolve raises - it would reach the platform as text."""
        text = ITEM_RE.sub(lambda m: f"{metapath.PREFIX}.[Parameter:{{{self._item_uid(*m.groups())}}}]#]", text)
        text = ELEMENT_ITEM_RE.sub(self._read_item, text)
        return metapath.encode(SYS_VARIABLE_RE.sub(r"[#SysVariable.\1#]", text), self)

    def _read_item(self, m) -> str:
        """A per-item column of a collection Read data; the nested parameter is added on first use (`read_column`)."""
        el = self.proc.element(m.group(1))
        return f"{metapath.PREFIX}.[Element:{{{el['UId']}}}].[Parameter:{{{self.proc.read_column(el, m.group(3))['UId']}}}]#]"

    def _item_uid(self, collection: str, field: str) -> str:
        items = {f["A2"]: f["UId"] for f in self.proc.param(collection).get("L18") or []}
        if field not in items:
            raise KeyError(f"process parameter {collection} has no item field {field!r}; fields: {', '.join(items) or '(none)'}")
        return items[field]

    def check(self, text, where: str) -> list[str]:
        """Problems of a stored expression: a name reference left unencoded, a meta path to an element or parameter
        the process does not have (the platform fails at run time with "Expression expected")."""
        if not isinstance(text, str) or not text or text == "null":
            return []
        problems = [f"{where}: {m.group(0)} is not encoded (a meta path was expected)" for m in LEFTOVER_RE.finditer(text)]
        names = self._names()
        for m in META_PATH_RE.finditer(text):
            kind, uid = m.group(1), m.group(2)
            if kind in ("Element", "Parameter") and uid not in names:
                problems.append(f"{where}: [{kind}:{uid}] is not in the process")
            elif kind == "EntityColumn" and not GUID_RE.fullmatch(uid):
                problems.append(f"{where}: [EntityColumn:{uid}] is not a column UId")
        return problems

    @staticmethod
    def has_names(text) -> bool:
        return isinstance(text, str) and bool(SUGAR_RE.search(text) or SYS_VARIABLE_RE.search(text) or LEFTOVER_RE.search(text))  # an unknown reference form stops in encode, never a constant
