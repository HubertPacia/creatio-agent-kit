"""Terrasoft filter groups - the JSON the designer stores for "the record must meet conditions" (signal starts,
catch signals, DCM cases, data elements): read one back as text, build one from the same text.

Two serialisations exist side by side: the designer's (`className` on every node, captions, keys) and the
runtime's (`dataSourceFilters`, the same tree without class names). A signal keeps both inside one outer
object; a DCM case keeps only the designer form.

The text (`parse_filter`, `filter_text`; the table is in process/README.md "Record filter grammar"):
`UsrState in (Open, Paid) and (UsrAmount > 100 or UsrClient.UsrRegion = {Parameter:Region}) and
exists UsrOrderItem where (UsrOrderItem.UsrOrder = Id and UsrOrderItem.UsrDone = false)`.
"""

from __future__ import annotations

import json
import re
import uuid
from dataclasses import dataclass, replace
from datetime import datetime

from .expressions import Const, Group, operand_text, parse
from .expressions.conditions import operand
from .expressions.metapath import SUGAR_RE

# Terrasoft.Core.Entities.FilterComparisonType (= the client's Terrasoft.ComparisonType): 5 is Less, 7 Greater, 1 IsNull,
# 15 Exists. The first form of this table had >/< and the null/exists pairs swapped, so `filter "X > 100"` wrote Less and
# describe read it back as ">" - a signal then started on the opposite side (S40-T07, read from Terrasoft.Core.dll 8.2.3).
COMPARISON = {0: "between", 1: "is null", 2: "is not null", 3: "=", 4: "!=", 5: "<", 6: "<=", 7: ">", 8: ">=", 9: "starts with", 10: "not starts with",
              11: "contains", 12: "not contains", 13: "ends with", 14: "not ends with", 15: "exists", 16: "not exists"}
OP_CODE = {"=": 3, "!=": 4, "<>": 4, "<": 5, "<=": 6, ">": 7, ">=": 8, "starts with": 9, "contains": 11, "not contains": 12, "ends with": 13}
_SPELLING = {"eq": "=", "ne": "!=", "gt": ">", "ge": ">=", "lt": "<", "le": "<=", "starts": "starts with", "contains": "contains",
             "not-contains": "not contains", "ends": "ends with", "empty": "is null", "filled": "is not null"}
# Terrasoft.DataValueType of the client (Resources/ui/Terrasoft/core/enums/sysenums.js); texts the enum does not name are TEXT.
CLIENT_TYPE = {"Guid": 0, "Text": 1, "ShortText": 27, "MediumText": 28, "MaxSizeText": 29, "RichText": 43, "SecureText": 24, "HashText": 23,
               "Integer": 4, "Float": 5, "Float1": 5, "Float2": 5, "Float3": 5, "Float4": 5, "Float8": 5, "Money": 6,
               "DateTime": 7, "Date": 8, "Time": 9, "Lookup": 10, "Boolean": 12, "Binary": 13, "Color": 18, "LocalizableString": 19}
_COMPACT = {"separators": (",", ":")}
UNARY_OPS = ("is null", "is not null")
_SUFFIX_RE = re.compile(r"\s*\((disabled|date only)\)\s*$", re.I)
_IN_RE = re.compile(r"^\s*([\w.]+)\s+(not\s+in|in)\s*\((.*)\)\s*$", re.I | re.S)
_BETWEEN_RE = re.compile(r"^\s*([\w.]+)\s+between\s+(.+?)\s+and\s+(.+?)\s*$", re.I | re.S)
_BETWEEN_HEAD_RE = re.compile(r"\s*[\w.]+\s+between\s", re.I)
_EXISTS_RE = re.compile(r"(not\s+)?exists\s+(\w+)\s+where(?![\w])\s*", re.I)
_JOIN_RE = re.compile(r"(and|or)(?=[\s(]|$)", re.I)
_BACK_REF_RE = re.compile(r"((?:\[\w+:\w+\]\.)+)Id")
_NEEDS_QUOTES_RE = re.compile(r"[;,]|^\s|\s$|^[\"']|\s(?:and|or)\s|^$", re.I)


@dataclass(frozen=True)
class Cond:
    """`<column or forward path> <op> <values>`; `op` is a key of OP_CODE, `is null`, `is not null`, `in`, `not in` or `between`."""
    column: str
    op: str
    values: tuple = ()
    enabled: bool = True
    date_only: bool = False  # the designer's trimDateTimeParameterToDate


@dataclass(frozen=True)
class Exists:
    """`[not] exists <obj> where (<obj>.<link> = Id and <sub>)`: records of `obj` that reach the outer record through `link`."""
    obj: str
    link: tuple
    sub: Group
    negated: bool = False
    enabled: bool = True


def load(raw) -> dict | None:
    """The designer's FilterGroup as a dict, from a DCM `Filters` string or a signal's outer object (string or dict)."""
    if not raw:
        return None
    try:
        f = json.loads(raw) if isinstance(raw, str) else raw
    except ValueError:
        return {"raw": raw}
    if isinstance(f, dict) and "serializedFilterEditData" in f:
        try:
            f = json.loads(f["serializedFilterEditData"])
        except ValueError:
            return {"raw": raw}
    return f if isinstance(f, dict) else None


# -- the stored tree -> text --------------------------------------------------- #

def _right_text(r: dict, decode) -> str:
    if "parameter" not in r and r.get("expressionType") == 1:  # a date macro (FunctionExpression)
        return f"(macro {r.get('macrosType')})"
    p = r.get("parameter") or {}
    v = p.get("value")
    if isinstance(v, dict):
        if decode and p.get("dataValueType") == PARAMETER_VALUE_TYPE and str(v.get("value", "")).startswith("["):
            return decode(f"[#{v['value']}#]")
        return str(v.get("displayValue", v.get("value")))
    if isinstance(v, str) and len(v) > 1 and v[0] == v[-1] == '"':  # a date constant: Terrasoft.encodeDate's quoted text
        return v[1:-1]
    return str(v)


def read_tree(g: dict, decode=None) -> Group:
    """A stored FilterGroup (designer form) as the tree `parse_filter` gives; with `decode` (a process's) a parameter right side
    reads `{Parameter:X}`, else its caption."""
    items = []
    for item in (g.get("items") or {}).values():
        if "items" in item:
            items.append(read_tree(item, decode))
            continue
        left = (item.get("leftExpression") or {}).get("columnPath", "?")
        enabled, date_only, code = item.get("isEnabled", True), bool(item.get("trimDateTimeParameterToDate")), item.get("comparisonType")
        if item.get("filterType") == 5 or item.get("className") == "Terrasoft.ExistsFilter":
            m = _BACK_REF_RE.fullmatch(left)
            hops = re.findall(r"\[(\w+):(\w+)\]", m.group(1)) if m else []
            items.append(Exists(hops[-1][0] if hops else left, tuple(c for _, c in reversed(hops)), read_tree(item.get("subFilters") or {}, decode),
                                code == 16, enabled))
            continue
        if item.get("className") == "Terrasoft.IsNullFilter" or "isNull" in item:
            items.append(Cond(left, "is null" if item.get("isNull") else "is not null", (), enabled, date_only))
            continue
        if item.get("filterType") == 4 or "rightExpressions" in item:
            op, rights = ("not in" if code == 4 else "in"), item.get("rightExpressions") or []
        elif item.get("filterType") == 3:
            op, rights = "between", [item.get("rightLessExpression") or {}, item.get("rightGreaterExpression") or {}]
        else:
            op, rights = COMPARISON.get(code, str(code)), ([item["rightExpression"]] if item.get("rightExpression") else [])
        items.append(Cond(left, op, tuple(_right_text(r, decode) for r in rights), enabled, date_only))
    return Group(tuple(items), "or" if g.get("logicalOperation") == 1 else "and")


def _quote(value: str) -> str:
    return json.dumps(value, ensure_ascii=False) if _NEEDS_QUOTES_RE.search(value) else value


def filter_text(tree: Group, prefix: str = "") -> str:
    """The tree in the grammar `parse_filter` reads; a group inside a group in parentheses."""
    parts = []
    for item in tree.items:
        if isinstance(item, Group):
            inner = filter_text(item, prefix)
            parts.append(f"({inner})" if inner else "")
        elif isinstance(item, Exists):
            own = item.obj + "."
            where = [f"{own}{'.'.join(item.link)} = Id"] if item.link else []
            sub = filter_text(item.sub, own)
            if sub:
                where.append(f"({sub})" if item.sub.logic == "or" and len(item.sub.items) > 1 else sub)
            parts.append(f"{'not ' if item.negated else ''}exists {item.obj} where ({' and '.join(where)})" + ("" if item.enabled else " (disabled)"))
        else:
            col, values = prefix + item.column, [_quote(v) for v in item.values]
            if item.op in UNARY_OPS:
                text = f"{col} {item.op}"
            elif item.op in ("in", "not in"):
                text = f"{col} {item.op} ({', '.join(values)})"
            elif item.op == "between":
                text = f"{col} between {values[0]} and {values[1]}"
            else:
                text = f"{col} {item.op} {values[0] if values else ''}".rstrip()
            parts.append(text + (" (date only)" if item.date_only else "") + ("" if item.enabled else " (disabled)"))
    return f" {tree.logic} ".join(p for p in parts if p)


def summarize(f: dict | None, root: str | None = None, decode=None) -> str:
    """`UsrOrder where UsrAmount > 100 and UsrState in (Open, Paid)`: the whole filter in the grammar `parse_filter` reads."""
    if not f:
        return "every record"
    if "raw" in f and len(f) == 1:
        return f"(unreadable filter: {str(f['raw'])[:60]})"
    return f"{f.get('rootSchemaName') or root} where " + (filter_text(read_tree(f, decode)) or "(empty filter)")


# -- text -> tree ---------------------------------------------------------------- #

def _value(text: str) -> str:
    """One right side as written, quotes dropped."""
    r = operand(text.strip())
    return r.text if isinstance(r, Const) else operand_text(r)


def _items(text: str) -> list[str]:
    """`A, "B, C", D` -> the parts, split on commas outside quotes and parentheses."""
    parts, start, quote, depth = [], 0, "", 0
    for i, ch in enumerate(text):
        if quote:
            quote = "" if ch == quote else quote
        elif ch in "\"'" and not (i and text[i - 1].isalnum()):
            quote = ch
        elif ch in "()":
            depth += 1 if ch == "(" else -1
        elif ch == "," and not depth:
            parts.append(text[start:i])
            start = i + 1
    return [p.strip() for p in parts + [text[start:]] if p.strip()]


def _condition(piece: str) -> Cond:
    enabled, date_only = True, False
    while m := _SUFFIX_RE.search(piece):
        enabled, date_only = (False, date_only) if m.group(1).lower() == "disabled" else (enabled, True)
        piece = piece[:m.start()]
    m = _IN_RE.match(piece)
    if m:
        values = tuple(_value(v) for v in _items(m.group(3)))
        if not values:
            raise ValueError(f"{piece.strip()!r}: an in list needs a value")
        return Cond(m.group(1), "in" if m.group(2).lower() == "in" else "not in", values, enabled, date_only)
    m = _BETWEEN_RE.match(piece)
    if m:
        return Cond(m.group(1), "between", (_value(m.group(2)), _value(m.group(3))), enabled, date_only)
    found = parse(piece)
    if len(found) != 1:
        raise ValueError(f"cannot read condition {piece.strip()!r}")
    c = found[0]
    op = _SPELLING[c.op]
    return Cond(c.left, op, () if op in UNARY_OPS else (c.right.text if isinstance(c.right, Const) else operand_text(c.right),), enabled, date_only)


def _relative(item, prefix: str):
    """The sub-filter of an exists names its object's columns as `<obj>.<Column>`; stored, they are bare."""
    if isinstance(item, Group):
        return Group(tuple(_relative(x, prefix) for x in item.items), item.logic)
    if isinstance(item, Cond) and item.column.startswith(prefix):
        return replace(item, column=item.column[len(prefix):])
    return item


def _exists(obj: str, g: Group, negated: bool) -> Exists:
    own = obj + "."
    link = next((c for c in g.items if isinstance(c, Cond) and c.op == "=" and c.values == ("Id",) and c.column.startswith(own)), None) \
        if g.logic == "and" else None
    if link is None:
        raise ValueError(f"exists {obj} where (...): name the link to the outer record, {obj}.<Column> = Id, ANDed with the rest")
    rest = tuple(_relative(x, own) for x in g.items if x is not link)
    sub = rest[0] if len(rest) == 1 and isinstance(rest[0], Group) else Group(rest, "and")
    return Exists(obj, tuple(link.column[len(own):].split(".")), sub, negated)


class _Parser:
    def __init__(self, text: str):
        self.text, self.pos = text, 0

    def fail(self, what: str):
        raise ValueError(f"filter {self.text!r}: {what} at character {self.pos + 1}")

    def skip(self) -> None:
        while self.pos < len(self.text) and self.text[self.pos].isspace():
            self.pos += 1

    def close(self) -> None:
        self.skip()
        if not self.text.startswith(")", self.pos):
            self.fail("expected )")
        self.pos += 1

    def expr(self) -> Group:
        """Conditions joined by `and` / `;` / `or`; `and` binds first, so `a or b and c` is `a or (b and c)`."""
        branches, current = [], []
        while True:
            self.skip()
            current.append(self.atom())
            self.skip()
            if self.pos >= len(self.text) or self.text[self.pos] == ")":
                break
            m = _JOIN_RE.match(self.text, self.pos)
            if self.text[self.pos] == ";":
                self.pos += 1
            elif m:
                self.pos = m.end()
                if m.group(1).lower() == "or":
                    branches.append(current)
                    current = []
            else:
                self.fail("expected and, or, ; or )")
        if not branches:
            return Group(tuple(current), "and")
        return Group(tuple(b[0] if len(b) == 1 else Group(tuple(b), "and") for b in branches + [current]), "or")

    def atom(self):
        if self.text.startswith("(", self.pos):
            self.pos += 1
            g = self.expr()
            self.close()
            return g
        m = _EXISTS_RE.match(self.text, self.pos)
        if m:
            self.pos = m.end()
            if self.text.startswith("(", self.pos):
                self.pos += 1
                g = self.expr()
                self.close()
            else:
                g = self.expr()  # without parentheses the sub-filter runs to the end of the enclosing group
            return _exists(m.group(2), g, bool(m.group(1)))
        return _condition(self.condition_text())

    def condition_text(self) -> str:
        """One condition: up to `;`, `and`, `or` or `)` outside quotes and parentheses (`between a and b` keeps its `and`)."""
        t, start, depth, quote, between = self.text, self.pos, 0, "", False
        i = start
        while i < len(t):
            ch = t[i]
            if quote:
                quote = "" if ch == quote else quote
            elif ch in "\"'" and not (i and t[i - 1].isalnum()):
                quote = ch
            elif ch == "(":
                depth += 1
            elif ch == ")":
                if not depth:
                    break
                depth -= 1
            elif not depth and ch == ";":
                break
            elif not depth and i > start and t[i - 1].isspace() and _JOIN_RE.match(t, i):
                if _JOIN_RE.match(t, i).group(1).lower() == "and" and not between and _BETWEEN_HEAD_RE.match(t, start):
                    between = True
                else:
                    break
            i += 1
        self.pos = i
        if not t[start:i].strip():
            self.fail("expected a condition")
        return t[start:i]


def parse_filter(text: str) -> Group:
    """The filter text -> a `Group` of `Cond`, `Exists` and nested `Group`s; empty text = every record."""
    if not text.strip():
        return Group(())
    p = _Parser(text)
    tree = p.expr()
    if p.pos < len(text):
        p.fail("unexpected )")
    return tree


def parse_conditions(text: str) -> list[tuple[str, str, str]]:
    """`"UsrAmount > 100; UsrStatus is not null; UsrType = Parcel"` -> [(column, op, value)], ANDed; quotes around a value are dropped.
    The grammar is `expressions.parse`; `op` is the spelling `OP_CODE` knows."""
    return [(c.left, _SPELLING[c.op], c.right.text if isinstance(c.right, Const) else operand_text(c.right)) for c in parse(text)]


# -- tree -> stored JSON ------------------------------------------------------- #

def _iso(value: str) -> str:
    """`2026-01-31` / `2026-01-31T10:00` -> `2026-01-31T10:00:00.000`, the text Terrasoft.encodeDate writes (quotes added by the caller)."""
    try:
        d = datetime.fromisoformat(value.strip())
    except ValueError:
        raise ValueError(f"{value!r} is neither an ISO date (2026-01-31, 2026-01-31T10:00:00) nor a {{Parameter:X}}") from None
    return f"{d:%Y-%m-%dT%H:%M:%S}.{d.microsecond // 1000:03d}"


def _typed(value: str, type_name: str, ref: str | None = None, lookup=None):
    if type_name == "Boolean":
        return value.strip().lower() in ("true", "1", "yes")
    if type_name == "Integer":
        return int(value)
    if type_name == "Money" or type_name.startswith("Float"):
        return float(value)
    if type_name in ("DateTime", "Date"):  # the client's Parameter serialises a date as a JSON string inside the string
        return f'"{_iso(value)}"'
    if type_name == "Lookup":  # a lookup value is its record id; the designer shows the name
        if lookup is None:
            return {"value": value, "displayValue": value}
        found = lookup(ref, value)
        if not found:
            raise KeyError(f"no row {value!r} in the data bindings of {ref or 'any lookup'}: give its Id, or add the binding to the workspace")
        return {"value": found[0], "displayValue": found[1]}
    return value


PARAMETER_VALUE_TYPE = 26  # the right side is a process parameter (a meta path), whatever the column's type


def _expression(dvt: int, edit_value, run_value) -> tuple[dict, dict]:
    return ({"className": "Terrasoft.ParameterExpression", "expressionType": 2,
             "parameter": {"className": "Terrasoft.Parameter", "dataValueType": dvt, "value": edit_value}},
            {"expressionType": 2, "parameter": {"dataValueType": dvt, "value": run_value}})


class _Builder:
    def __init__(self, columns_of, encode, lookup):
        self.columns_of, self.encode, self.lookup = columns_of, encode, lookup

    def column(self, root: str, path: str) -> tuple[str, str | None]:
        """(type name, referenced object) of a column or a forward path `A.B.C`; a hop no object knows stops, naming it."""
        entity, hops = root, path.split(".")
        for i, hop in enumerate(hops):
            cols = self.columns_of(entity)
            if hop not in cols:
                where = f"{root} has no column {hop}" if not i else f"{path}: {entity} (hop {i + 1}) has no column {hop}"
                from .describe.columns_resolve import unknown_column  # local: the describe package imports this module
                raise unknown_column(where.removesuffix(f" has no column {hop}"), hop, cols)
            type_name, ref = cols[hop]
            if i < len(hops) - 1:
                if not ref:
                    raise KeyError(f"{path}: {entity}.{hop} is not a lookup, the path cannot go on")
                entity = ref
        return type_name, ref

    def right(self, val: str, type_name: str | None, ref: str | None, code: int, listed: bool = False) -> tuple[dict, dict]:
        val = val.strip()
        if self.encode and SUGAR_RE.fullmatch(val):
            path = self.encode(val)[2:-2]  # `[#...#]` -> the bare meta path a filter parameter holds
            edit, run = {"value": path, "displayValue": ".".join(x for x in SUGAR_RE.fullmatch(val).groups()[1:] if x)}, {"value": path}
            if listed:  # an `in` item: the designer gives each its own Id, in both forms
                edit["Id"] = run["Id"] = str(uuid.uuid4())
            return _expression(PARAMETER_VALUE_TYPE, edit, run)
        value = _typed(val, type_name or "", ref, self.lookup)
        if listed and type_name == "Lookup":  # the designer's list item: the row in four keys; the runtime form keeps the bare Id
            return _expression(code, {"Name": value["displayValue"], "Id": value["value"], "value": value["value"], "displayValue": value["displayValue"]},
                               value["value"])
        return _expression(code, value, value)

    def condition(self, c: Cond, root: str, key: str) -> tuple[dict, dict]:
        type_name, ref = self.column(root, c.column)
        code = CLIENT_TYPE.get(type_name or "", 1)
        if c.op in UNARY_OPS:
            cls, ftype, ctype = "Terrasoft.IsNullFilter", 2, 1 if c.op == "is null" else 2
        elif c.op in ("in", "not in"):
            cls, ftype, ctype = "Terrasoft.InFilter", 4, 3 if c.op == "in" else 4
        elif c.op == "between":
            cls, ftype, ctype = "Terrasoft.BetweenFilter", 3, 0
        else:
            cls, ftype, ctype = "Terrasoft.CompareFilter", 1, OP_CODE[c.op]
        edit = {"className": cls, "filterType": ftype, "comparisonType": ctype, "isEnabled": c.enabled, "trimDateTimeParameterToDate": c.date_only,
                "leftExpression": {"className": "Terrasoft.ColumnExpression", "expressionType": 0, "columnPath": c.column},
                "isAggregative": False, "key": key, "dataValueType": code, "leftExpressionCaption": c.column}
        run = {"filterType": ftype, "comparisonType": ctype, "isEnabled": c.enabled, "trimDateTimeParameterToDate": c.date_only,
               "leftExpression": {"expressionType": 0, "columnPath": c.column}}
        if ref:
            edit["referenceSchemaName"] = ref
        if c.op in UNARY_OPS:
            edit["isNull"] = run["isNull"] = c.op == "is null"
        elif ftype == 4:
            pairs = [self.right(v, type_name, ref, code, listed=True) for v in c.values]
            edit["rightExpressions"], run["rightExpressions"] = [e for e, _ in pairs], [r for _, r in pairs]
        elif ftype == 3:
            for name, v in zip(("rightLessExpression", "rightGreaterExpression"), c.values):
                edit[name], run[name] = self.right(v, type_name, ref, code)
        else:
            edit["rightExpression"], run["rightExpression"] = self.right(c.values[0] if c.values else "", type_name, ref, code)
        return edit, run

    def exists(self, x: Exists, root: str, key: str) -> tuple[dict, dict]:
        hops, entity = [], x.obj
        for col in x.link:  # from the object back to the outer record: Contact.City.TimeZone -> [City:TimeZone].[Contact:City].Id
            cols = self.columns_of(entity)
            if col not in cols:
                from .describe.columns_resolve import unknown_column
                raise unknown_column(f"exists {x.obj}: {entity}", col, cols)
            hops.append((entity, col))
            entity = cols[col][1]
            if not entity:
                raise KeyError(f"exists {x.obj}: {hops[-1][0]}.{col} is not a lookup")
        if entity != root:
            raise KeyError(f"exists {x.obj}: {x.obj}.{'.'.join(x.link)} leads to {entity}, not to {root}")
        hops.reverse()
        path = ".".join(f"[{e}:{c}]" for e, c in hops) + ".Id"
        sub_edit, sub_run = self.group(x.sub, x.obj, str(uuid.uuid4()))
        ctype = 16 if x.negated else 15
        edit = {"className": "Terrasoft.ExistsFilter", "filterType": 5, "comparisonType": ctype, "isEnabled": x.enabled, "trimDateTimeParameterToDate": False,
                "leftExpression": {"className": "Terrasoft.ColumnExpression", "expressionType": 0, "columnPath": path}, "isAggregative": True,
                "key": key, "dataValueType": 0, "leftExpressionCaption": ".".join(f"{e} (by column {c})" for e, c in hops), "subFilters": sub_edit}
        run = {"filterType": 5, "comparisonType": ctype, "isEnabled": x.enabled, "trimDateTimeParameterToDate": False,
               "leftExpression": {"expressionType": 0, "columnPath": path}, "subFilters": sub_run}
        return edit, run

    def group(self, g: Group, root: str, key: str) -> tuple[dict, dict]:
        edit_items, run_items = {}, {}
        for item in g.items:
            k = str(uuid.uuid4())
            make = self.group if isinstance(item, Group) else self.exists if isinstance(item, Exists) else self.condition
            edit_items[k], run_items[k] = make(item, root, k)
        logic = 1 if g.logic == "or" else 0
        return ({"className": "Terrasoft.FilterGroup", "items": edit_items, "logicalOperation": logic, "isEnabled": True, "filterType": 6,
                 "rootSchemaName": root, "key": key},
                {"items": run_items, "logicalOperation": logic, "isEnabled": True, "filterType": 6, "rootSchemaName": root})


def build(root: str, conditions, columns, encode=None, lookup=None) -> str:
    """The outer object a signal or a data element stores (designer form + runtime form), as the compact JSON string the
    platform expects. `conditions` is the filter text (`parse_filter`) or [(column, op, value)] ANDed. `columns` is
    `Workspace.columns(root)` (name -> (data value type name, referenced schema)) or a function object -> that dict, which
    resolves column paths and exists. With `encode` (a process's `expressions.encode`), a value that is one `{Parameter:X}` /
    `{Element:E.Parameter:P[.EntityColumn:C]}` reference becomes the designer's parameter right side: the meta path, the name
    as its display value. With `lookup(schema, text) -> (id, name) | None` (`Workspace.lookup_value`), a lookup value given as
    a name is written as its Id with the name as `displayValue`, and an Id gets its name too; a value it cannot find is an
    error, never an Id written as the caption."""
    tree = parse_filter(conditions) if isinstance(conditions, str) else \
        Group(tuple(Cond(c, op, () if op in UNARY_OPS else (v,)) for c, op, v in conditions))
    columns_of = columns if callable(columns) else (lambda entity: columns if entity == root else {})
    edit, run = _Builder(columns_of, encode, lookup).group(tree, root, "")
    return json.dumps({"className": "Terrasoft.FilterGroup", "serializedFilterEditData": json.dumps(edit, **_COMPACT),
                       "dataSourceFilters": json.dumps(run, **_COMPACT)}, **_COMPACT)
