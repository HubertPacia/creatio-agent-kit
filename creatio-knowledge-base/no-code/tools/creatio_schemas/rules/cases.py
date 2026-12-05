"""Business rules folded over add-on layers -> UI test DSL blocks (S59-T04).

    folded_rules(workspace, target, env=None) -> (rules, kind, target_name)
    rule_to_lines(entry, elements, col_to_code, lookups, columns, page_name) -> (lines, stops)
    rules_case(package, target, env=None, page_file=None, user="Supervisor") -> (case_text, stops, page_schema)

Each enabled rule becomes one block in an `.act` script: a `# rule <name> (<uid>, layer <pkg>): when ... then ...`
comment, the positive half (conditions set true, actions asserted) and the negative half (conditions made false,
opposite assertions for required/readonly/show/hide and reset check for set). A disabled rule is a `# skipped` line.
Anything that cannot be driven reliably without a browser lookup window or runtime value (filter rules, `sys:` /
`setting:` / `attr:` comparisons, columns absent from the page file, unresolved lookups) is a `# stop:` line.
"""

from __future__ import annotations

import copy
import json
import re
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation
from pathlib import Path

from ..expressions import Group, describe
from ..files import is_uid
from .actions import ACTION_BY_CLASS, ENTITY, PAGE
from .builder import package_lookup_rows
from .model import (OP_NAMES, RULES_PATH, T_ATTR, T_EMPTY, T_GROUP, T_SETTING, T_SYS,
                    condition_of, short_type)
from .schema import MANAGERS, RuleSchema
from .storage import load_storage

_FILTER_STOP = "filter rules need a lookup window step - edit"
_RULE_PATH_RE = re.compile(
    r'^MetaData\.Schema\.AD4\.BRS1\.\["([^"]+)"\]'
    r'(?:\.(BR4)'
    r'|\.(BR1)(?:\.\["([^"]+)"\](?:\.(BRC1|BRC2)(?:\.\["([^"]+)"\](?:\.(\w+))?)?)?)?)?$'
)
_OPPOSITE_PROP = {
    "required": ("is required", "is not required"),
    "optional": ("is not required", "is required"),
    "readonly": ("is readonly", "is not readonly"),
    "editable": ("is not readonly", "is readonly"),
    "show": ("is shown", "is not shown"),
    "hide": ("is not shown", "is shown"),
}
_PROP_ACTIONS = set(_OPPOSITE_PROP)


@dataclass
class FoldedRule:
    """One effective rule after folding its add-on layers, carrying the package that introduced it."""
    rule: dict
    layer: str
    caption: str = ""
    kind: str = ENTITY

    @property
    def uid(self) -> str:
        return str(self.rule.get("UId", ""))

    @property
    def name(self) -> str:
        return str(self.rule.get("BR3") or self.uid)

    @property
    def enabled(self) -> bool:
        return self.rule.get("BR4", True) is not False


def _apply_diff_op(by_uid: dict[str, FoldedRule], op: str, path: str, value: str) -> None:
    """Apply one `DiffStorage` base-rule op (`-`, `+`, `=`, `~`) to the folded rule map."""
    if op == "~" and path == RULES_PATH:
        try:
            order = [str(u).lower() for u in json.loads(value)]
        except ValueError:
            return
        reordered = {u: by_uid[u] for u in order if u in by_uid}
        for u, entry in by_uid.items():
            reordered.setdefault(u, entry)
        by_uid.clear()
        by_uid.update(reordered)
        return
    m = _RULE_PATH_RE.match(path)
    if not m:
        return
    ruid, br4, br1, cuid, branch, auid, field = m.groups()
    ruid = ruid.lower()
    if not br4 and not br1:
        if op == "-":
            by_uid.pop(ruid, None)
        return
    entry = by_uid.get(ruid)
    if entry is None:
        return
    rule = entry.rule
    if br4:
        if op == "-":
            rule.pop("BR4", None)
        elif op in ("+", "="):
            rule["BR4"] = json.loads(value)
        return
    cases = rule.setdefault("BR1", [])
    if not cuid:
        if op == "+":
            cases.append(json.loads(value))
        return
    cuid = cuid.lower()
    if not branch:
        if op == "-":
            rule["BR1"] = [c for c in cases if str(c.get("UId", "")).lower() != cuid]
        return
    case = next((c for c in cases if str(c.get("UId", "")).lower() == cuid), None)
    if case is None:
        if op == "-":
            return
        case = {"UId": cuid, "BRC2": []}
        cases.append(case)
    if branch == "BRC1":
        if not auid:
            if op == "-":
                case.pop("BRC1", None)
            elif op in ("+", "="):
                case["BRC1"] = json.loads(value)
        return
    actions = case.setdefault("BRC2", [])
    if not auid:
        if op == "+":
            actions.append(json.loads(value))
        return
    auid = auid.lower()
    if not field:
        if op == "-":
            case["BRC2"] = [a for a in actions if str(a.get("UId", "")).lower() != auid]
        return
    action = next((a for a in actions if str(a.get("UId", "")).lower() == auid), None)
    if action is None:
        if op == "-":
            return
        action = {"UId": auid}
        actions.append(action)
    if op == "-":
        action.pop(field, None)
    elif op in ("+", "="):
        action[field] = json.loads(value)


def _workspace_of(path: Path | str) -> Path:
    p = Path(path).resolve()
    return p.parent if (p / "descriptor.json").is_file() else p


def _addon_name(target: str) -> str:
    return target if target.endswith(RuleSchema.SUFFIX) else target + RuleSchema.SUFFIX


def _target_name(target: str) -> str:
    return target[:-len(RuleSchema.SUFFIX)] if target.endswith(RuleSchema.SUFFIX) else target


def folded_rules(workspace: Path | str, target: str, env=None) -> tuple[list[FoldedRule], str | None, str]:
    """Fold `<target>BusinessRule` over every add-on layer in `workspace` (and the site with `env`).

    Returns `(folded_rules, kind, target_name)` where `kind` is `"entity"`, `"page"`, or `None` when no layer exists.
    """
    from ..describe.body import copies, read
    from ..describe.merge import layers_in_order

    ws = _workspace_of(workspace)
    addon = _addon_name(target)
    layers = layers_in_order(ws, addon, env, "AddonSchemaManager")
    if not layers:
        return [], None, _target_name(target)
    site_ids = {r["package"]: r["id"] for r in copies(env, addon)} if env is not None and any(x.folder is None for x in layers) else {}
    by_uid: dict[str, FoldedRule] = {}
    kind: str | None = None
    resolved_target = _target_name(target)
    for layer in layers:
        captions: dict[str, str] = {}
        layer_kind = kind
        if layer.folder is not None and (layer.folder / "properties.json").is_file():
            rs = RuleSchema(layer.folder.parent.parent, addon)
            storage = rs.storage
            layer_kind = rs.kind
            kind = kind or rs.kind
            if rs.target:
                resolved_target = rs.target
            captions = {str(r.get("UId", "")).lower(): rs.caption(r) or "" for r in rs.rules}
        elif layer.package in site_ids:
            text = read(env, site_ids[layer.package]).lstrip("\ufeff")
            if not text.strip():
                continue
            storage = load_storage(text, "\r\n")
            if not storage.replacing:
                mgr = storage.schema.get("AD2")
                if mgr == MANAGERS[ENTITY]:
                    layer_kind = kind = ENTITY
                elif mgr == MANAGERS[PAGE]:
                    layer_kind = kind = PAGE
        else:
            continue
        for rule in storage.rules:
            uid = str(rule.get("UId", "")).lower()
            if uid:
                by_uid[uid] = FoldedRule(copy.deepcopy(rule), layer.package, captions.get(uid, ""), layer_kind or ENTITY)
        if storage.replacing:
            for op, path, value, rule, _ in storage.ops:
                if rule is None and (path.startswith(RULES_PATH + ".") or op in ("-", "~") and path.startswith(RULES_PATH)):
                    _apply_diff_op(by_uid, op, path, value)
    if kind is None:
        kind = PAGE if resolved_target.endswith("_FormPage") else ENTITY
    for entry in by_uid.values():
        entry.kind = kind
    return list(by_uid.values()), kind, resolved_target


# --------------------------------------------------------------------------- #
# Lookup resolution (package bindings first, then site via --env)
# --------------------------------------------------------------------------- #


class _LookupResolver:
    """Resolve lookup GUIDs to display names and find alternate rows from package bindings or `--env`."""

    def __init__(self, packages: list[Path], env=None):
        self.env = env
        self._rows: dict[str, list[tuple[str, str]]] = {}  # schema -> [(uid_lower, name)]
        self._by_id: dict[tuple[str | None, str], str] = {}
        self._queried_other: set[str] = set()
        seen: dict[str, set[str]] = {}
        for pkg in packages:
            for schema_name, rid, names in package_lookup_rows(pkg):
                if not names:
                    continue
                uid_l = rid.lower()
                self._by_id.setdefault((schema_name, uid_l), names[0])
                self._by_id.setdefault((None, uid_l), names[0])
                bucket = seen.setdefault(schema_name, set())
                if uid_l not in bucket:
                    bucket.add(uid_l)
                    self._rows.setdefault(schema_name, []).append((uid_l, names[0]))

    def _record_row(self, schema: str, rid: str, name: str) -> None:
        uid_l = rid.lower()
        self._by_id.setdefault((schema, uid_l), name)
        self._by_id.setdefault((None, uid_l), name)
        existing = self._rows.setdefault(schema, [])
        if not any(u == uid_l for u, _ in existing):
            existing.append((uid_l, name))

    def name_of(self, schema: str | None, uid: str) -> str | None:
        uid_l = uid.lower()
        found = self._by_id.get((schema, uid_l)) or self._by_id.get((None, uid_l))
        if found:
            return found
        if self.env is None or not schema:
            return None
        name = self._fetch_name(schema, uid_l)
        if name:
            self._record_row(schema, uid_l, name)
        return name

    def _fetch_name(self, schema: str, uid_l: str) -> str | None:
        if hasattr(self.env, "odata"):
            try:
                rows = self.env.odata(schema, ["Id", "Name"], filter=f"Id eq {uid_l}", top=1)
                if rows and rows[0].get("Name"):
                    return str(rows[0]["Name"])
            except (RuntimeError, KeyError, ValueError, OSError):
                pass
        if hasattr(self.env, "sql"):
            try:
                from ..records import names_of
                found = names_of(self.env, schema, [uid_l])
                if found.get(uid_l):
                    return str(found[uid_l])
            except (RuntimeError, KeyError, ValueError, OSError):
                pass
        return None

    def other_name(self, schema: str | None, exclude_uid: str | None = None) -> str | None:
        if not schema:
            return None
        ex = exclude_uid.lower() if exclude_uid else ""
        for uid_l, name in self._rows.get(schema, ()):
            if uid_l != ex and name:
                return name
        if self.env is None or schema in self._queried_other:
            return None
        self._queried_other.add(schema)
        rows = self._fetch_sample_rows(schema, ex)
        for uid_l, name in rows:
            self._record_row(schema, uid_l, name)
        for uid_l, name in self._rows.get(schema, ()):
            if uid_l != ex and name:
                return name
        return None

    def _fetch_sample_rows(self, schema: str, exclude_uid: str) -> list[tuple[str, str]]:
        if hasattr(self.env, "odata"):
            try:
                flt = f"Id ne {exclude_uid}" if exclude_uid else None
                rows = self.env.odata(schema, ["Id", "Name"], filter=flt, top=5)
                out = [(str(r["Id"]).lower(), str(r["Name"])) for r in rows if r.get("Id") and r.get("Name")]
                if out:
                    return out
            except (RuntimeError, KeyError, ValueError, OSError):
                pass
        if hasattr(self.env, "sql"):
            try:
                from ..records import ident
                where = f' where "Id" <> \'{exclude_uid}\' and "Name" is not null' if exclude_uid else ' where "Name" is not null'
                rows = self.env.sql(f'select "Id", "Name" from "{ident(schema)}"{where} limit 5')
                return [(str(r["Id"]).lower(), str(r["Name"])) for r in rows if r.get("Id") and r.get("Name")]
            except (RuntimeError, KeyError, ValueError, OSError):
                pass
        return []


# --------------------------------------------------------------------------- #
# Condition and action translation -> DSL lines
# --------------------------------------------------------------------------- #


def _quote(text: str) -> str:
    return '"' + text.replace("\\", "\\\\").replace('"', '\\"') + '"'


def _fmt_number(value: Decimal) -> str:
    normalized = value.normalize()
    text = format(normalized, "f")
    return "0" if text in ("-0", "-0.0") else text


def _step_number(raw, delta: int) -> tuple[str, str] | None:
    """(formatted value, value + delta) or None if not parseable as a Decimal."""
    try:
        num = Decimal(str(raw))
    except InvalidOperation:
        return None
    return _fmt_number(num), _fmt_number(num + Decimal(delta))


def _step_temporal(raw: str, elem_type: str, delta: int) -> tuple[str, str] | None:
    text = str(raw).strip()
    try:
        if elem_type == "Time":
            base = datetime.strptime(text[:8], "%H:%M:%S")
            return base.strftime("%H:%M:%S"), (base + timedelta(hours=delta)).strftime("%H:%M:%S")
        if elem_type == "Date" or (len(text) == 10 and "T" not in text):
            d = date.fromisoformat(text[:10])
            return d.isoformat(), (d + timedelta(days=delta)).isoformat()
        dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
        suffix = "Z" if text.endswith("Z") else ""
        return dt.strftime("%Y-%m-%dT%H:%M:%S") + suffix, (dt + timedelta(days=delta)).strftime("%Y-%m-%dT%H:%M:%S") + suffix
    except ValueError:
        return None


def _sample_value(elem_type: str) -> str:
    return {
        "Integer": "1",
        "Decimal": "1",
        "Boolean": "true",
        "Date": "2026-01-15",
        "DateTime": "2026-01-15T12:00:00",
        "Time": "12:00:00",
        "Email": "test@example.com",
        "Phone": "+15551230000",
        "Link": "https://example.com",
    }.get(elem_type, "sample")


def _different_text(value: str, elem_type: str) -> str:
    if elem_type == "Email":
        return "other@example.com" if value != "other@example.com" else "alt@example.com"
    if elem_type == "Phone":
        return "+15559990000" if value != "+15559990000" else "+15558880000"
    if elem_type == "Link":
        return "https://other.example.com" if value != "https://other.example.com" else "https://alt.example.com"
    return f"{value}_other" if value else "other"


def _non_containing_text(needle: str, elem_type: str) -> str:
    candidate = _different_text("zzz", elem_type)
    if needle and needle.lower() in candidate.lower():
        candidate = "x" * (len(needle) + 1)
    return candidate


def _condition_commands(
    cond: dict,
    elements: dict[str, dict],
    col_to_code: dict[str, str],
    lookups: _LookupResolver,
    columns: dict[str, tuple[str | None, str | None]],
    page_name: str,
) -> tuple[str | None, str | None, str | None]:
    """(positive DSL line, negative DSL line, stop reason) for one BusinessRuleCondition."""
    left_expr = cond.get("BCO1") or {}
    left = str(left_expr.get("BRX1") or "")
    if not left or "." in left:
        return None, None, f"condition column {left or '?'} has no element on {page_name} - edit"
    right = cond.get("BCO2") or {}
    right_type = right.get("JI0", "")
    if right_type == T_SYS:
        return None, None, f"condition on {left} uses sys:{right.get('BSV1')} - edit"
    if right_type == T_SETTING:
        return None, None, f"condition on {left} uses setting:{right.get('BSS1')} - edit"
    if right_type == T_ATTR:
        return None, None, f"condition on {left} compares with attribute {right.get('BRX1')} - edit"
    code = col_to_code.get(left)
    if not code or code not in elements:
        return None, None, f"condition column {left} has no element on {page_name} - edit"
    elem_type = elements[code].get("type", "Text")
    op = OP_NAMES.get(cond.get("BCO3"), "")
    col_dvt, col_ref = columns.get(left, (None, None))
    ref = right.get("BRE3") or col_ref

    # Unary operators: empty / filled
    if op in ("empty", "filled"):
        if elem_type == "Boolean":
            filled_cmd, empty_cmd = f'set {code} "true"', f'set {code} "false"'
        elif elem_type == "Lookup" or col_dvt == "Lookup":
            any_row = lookups.other_name(ref)
            if not any_row:
                return None, None, f"lookup {left} has no known row (pass --env or bind {ref or 'lookup'}) - edit"
            filled_cmd, empty_cmd = f"set {code} {_quote(any_row)}", f"clear {code}"
        else:
            filled_cmd, empty_cmd = f"set {code} {_quote(_sample_value(elem_type))}", f"clear {code}"
        return (filled_cmd, empty_cmd, None) if op == "filled" else (empty_cmd, filled_cmd, None)

    # Empty right-hand side (lookup equals / not-equals empty)
    if right_type == T_EMPTY:
        any_row = lookups.other_name(ref)
        if not any_row:
            return None, None, f"lookup {left} has no known row (pass --env or bind {ref or 'lookup'}) - edit"
        if op == "equal":
            return f"clear {code}", f"set {code} {_quote(any_row)}", None
        if op == "not-equal":
            return f"set {code} {_quote(any_row)}", f"clear {code}", None
        return None, None, f"condition {left} {op} <empty> is not supported - edit"

    if "BVE1" not in right:
        return None, None, f"condition on {left} has unsupported right-hand side ({short_type(right_type)}) - edit"
    val = right["BVE1"]

    # Boolean
    if elem_type == "Boolean" or isinstance(val, bool):
        want = bool(val) if isinstance(val, bool) else str(val).lower() == "true"
        t_str, f_str = ("true", "false") if want else ("false", "true")
        if op == "equal":
            return f'set {code} "{t_str}"', f'set {code} "{f_str}"', None
        if op == "not-equal":
            return f'set {code} "{f_str}"', f'set {code} "{t_str}"', None
        return None, None, f"boolean condition {left} {op} is not supported - edit"

    # Lookup
    if elem_type == "Lookup" or right.get("BRE1") == "Lookup" or ref:
        uid = str(val)
        name = lookups.name_of(ref, uid) if is_uid(uid) else uid
        if not name:
            return None, None, f"lookup {left} value {uid} not resolved (pass --env or bind {ref or 'lookup'}) - edit"
        other = lookups.other_name(ref, uid if is_uid(uid) else None)
        other_cmd = f"set {code} {_quote(other)}" if other else f"clear {code}"
        if op == "equal":
            return f"set {code} {_quote(name)}", other_cmd, None
        if op == "not-equal":
            return other_cmd, f"set {code} {_quote(name)}", None
        return None, None, f"lookup condition {left} {op} is not supported - edit"

    # Numeric
    if elem_type in ("Integer", "Decimal") or (isinstance(val, (int, float)) and not isinstance(val, bool)):
        up = _step_number(val, 1)
        down = _step_number(val, -1)
        if not up or not down:
            return None, None, f"condition {left} has non-numeric value {val!r} - edit"
        base_s, up_s, down_s = up[0], up[1], down[1]
        if op == "equal":
            return f"set {code} {_quote(base_s)}", f"set {code} {_quote(up_s)}", None
        if op == "not-equal":
            return f"set {code} {_quote(up_s)}", f"set {code} {_quote(base_s)}", None
        if op == "greater":
            return f"set {code} {_quote(up_s)}", f"set {code} {_quote(base_s)}", None
        if op == "greater-or-equal":
            return f"set {code} {_quote(base_s)}", f"set {code} {_quote(down_s)}", None
        if op == "less":
            return f"set {code} {_quote(down_s)}", f"set {code} {_quote(base_s)}", None
        if op == "less-or-equal":
            return f"set {code} {_quote(base_s)}", f"set {code} {_quote(up_s)}", None
        return None, None, f"numeric condition {left} {op} is not supported - edit"

    # Temporal (Date, DateTime, Time)
    if elem_type in ("Date", "DateTime", "Time"):
        up = _step_temporal(str(val), elem_type, 1)
        down = _step_temporal(str(val), elem_type, -1)
        if not up or not down:
            return None, None, f"condition {left} has unparseable date/time {val!r} - edit"
        base_s, up_s, down_s = up[0], up[1], down[1]
        if op == "equal":
            return f"set {code} {_quote(base_s)}", f"set {code} {_quote(up_s)}", None
        if op == "not-equal":
            return f"set {code} {_quote(up_s)}", f"set {code} {_quote(base_s)}", None
        if op == "greater":
            return f"set {code} {_quote(up_s)}", f"set {code} {_quote(base_s)}", None
        if op == "greater-or-equal":
            return f"set {code} {_quote(base_s)}", f"set {code} {_quote(down_s)}", None
        if op == "less":
            return f"set {code} {_quote(down_s)}", f"set {code} {_quote(base_s)}", None
        if op == "less-or-equal":
            return f"set {code} {_quote(base_s)}", f"set {code} {_quote(up_s)}", None
        return None, None, f"date condition {left} {op} is not supported - edit"

    # Text
    text_val = str(val)
    if op == "equal":
        return f"set {code} {_quote(text_val)}", f"set {code} {_quote(_different_text(text_val, elem_type))}", None
    if op == "not-equal":
        return f"set {code} {_quote(_different_text(text_val, elem_type))}", f"set {code} {_quote(text_val)}", None
    if op == "contain":
        return f"set {code} {_quote(text_val)}", f"set {code} {_quote(_non_containing_text(text_val, elem_type))}", None
    if op == "not-contain":
        return f"set {code} {_quote(_non_containing_text(text_val, elem_type))}", f"set {code} {_quote(text_val)}", None
    return None, None, f"condition {left} {op} is not supported - edit"


def _set_expected(item: dict, elem_type: str, lookups: _LookupResolver, col_ref: str | None) -> tuple[str | None, str | None]:
    """(expected string for `check-value`, stop reason) for one `BusinessRuleSetValueItem`."""
    target = str((item.get("BRA2") or {}).get("BRX1") or "")
    expr = item.get("BRA3") or {}
    t = expr.get("JI0", "")
    if t == T_SYS:
        return None, f"set {target} uses sys:{expr.get('BSV1')} - edit"
    if t == T_SETTING:
        return None, f"set {target} uses setting:{expr.get('BSS1')} - edit"
    if t == T_ATTR:
        return None, f"set {target} copies attribute {expr.get('BRX1')} - edit"
    if t == T_EMPTY:
        return "", None
    if "BVE1" not in expr:
        return None, f"set {target} has unsupported value ({short_type(t)}) - edit"
    val = expr["BVE1"]
    if elem_type == "Boolean" or isinstance(val, bool):
        return ("true" if (val if isinstance(val, bool) else str(val).lower() == "true") else "false"), None
    ref = expr.get("BRE3") or col_ref
    if elem_type == "Lookup" or expr.get("BRE1") == "Lookup" or ref:
        uid = str(val)
        name = lookups.name_of(ref, uid) if is_uid(uid) else uid
        if not name:
            return None, f"set {target} lookup value {uid} not resolved (pass --env or bind {ref or 'lookup'}) - edit"
        return name, None
    if elem_type in ("Integer", "Decimal") or (isinstance(val, (int, float)) and not isinstance(val, bool)):
        step = _step_number(val, 0)
        return (step[0], None) if step else (str(val), None)
    return str(val), None


def _rule_summary(entry: FoldedRule, lookups: _LookupResolver) -> tuple[str, str]:
    """(when_text, then_text) for the rule comment header."""
    lookup_fn = lambda schema, uid: lookups.name_of(schema, uid)
    when_parts, then_parts = [], []
    for case in entry.rule.get("BR1") or []:
        c = case.get("BRC1")
        if c:
            parts = c["BGC2"] if c.get("JI0") == T_GROUP else [c]
            when_parts.append(describe(Group(tuple(condition_of(p, lookup_fn) for p in parts), "or" if c.get("BGC1") == 2 else "and")))
        for a in case.get("BRC2") or []:
            if a.get("BRA5", True) is False:
                continue
            action = ACTION_BY_CLASS.get(a.get("JI0"))
            then_parts.append(action.describe(a, lookup_fn) if action else short_type(a.get("JI0", "")))
    return ("; ".join(when_parts) if when_parts else "always"), ("; ".join(then_parts) if then_parts else "(no actions)")


def rule_to_lines(
    entry: FoldedRule,
    elements: dict[str, dict],
    col_to_code: dict[str, str],
    lookups: _LookupResolver,
    columns: dict[str, tuple[str | None, str | None]],
    page_name: str,
) -> tuple[list[str], list[str]]:
    """Translate one folded rule into DSL lines and stop messages."""
    if entry.rule.get("BR5"):  # autogenerated child rule of a filter-lookup parent
        return [], []
    if not entry.enabled:
        return [f"# skipped {entry.name} ({entry.uid}, layer {entry.layer}): disabled"], []
    when_text, then_text = _rule_summary(entry, lookups)
    header = f"# rule {entry.name} ({entry.uid}, layer {entry.layer}): when {when_text} then {then_text}"
    lines = [header]
    stops: list[str] = []

    for case in entry.rule.get("BR1") or []:
        active_actions = [a for a in (case.get("BRC2") or []) if a.get("BRA5", True) is not False]
        if not active_actions:
            continue
        action_names = [getattr(ACTION_BY_CLASS.get(a.get("JI0")), "name", None) for a in active_actions]
        if any(n in ("filter-lookup", "static-filter") for n in action_names):
            lines.append(f"# stop: {_FILTER_STOP}")
            stops.append(f"{entry.name}: {_FILTER_STOP}")
            continue

        # Conditions -> positive and negative setup commands
        c_node = case.get("BRC1")
        pos_setup: list[str] = []
        neg_setup: list[str] = []
        cond_stops: list[str] = []
        has_cond = bool(c_node)
        if c_node:
            raw_conds = c_node.get("BGC2") or [] if c_node.get("JI0") == T_GROUP else [c_node]
            is_or = c_node.get("JI0") == T_GROUP and c_node.get("BGC1") == 2
            pairs: list[tuple[str, str]] = []
            for cond in raw_conds:
                pos_cmd, neg_cmd, stop = _condition_commands(cond, elements, col_to_code, lookups, columns, page_name)
                if stop:
                    cond_stops.append(stop)
                elif pos_cmd and neg_cmd:
                    pairs.append((pos_cmd, neg_cmd))
            if cond_stops:
                for s in cond_stops:
                    lines.append(f"# stop: {s}")
                    stops.append(f"{entry.name}: {s}")
                continue
            if pairs:
                if is_or:
                    pos_setup = [pairs[0][0]]
                    neg_setup = [neg for _, neg in pairs]
                else:
                    pos_setup = [pos for pos, _ in pairs]
                    neg_setup = [pairs[0][1]]

        # Actions -> positive and negative assertions
        pos_asserts: list[str] = []
        neg_asserts: list[str] = []
        neg_resets: list[str] = []
        action_stops: list[str] = []
        for a, aname in zip(active_actions, action_names):
            if aname in _PROP_ACTIONS:
                pos_phrase, neg_phrase = _OPPOSITE_PROP[aname]
                for item_name in [x for x in str(a.get("BRA4", "")).split(",") if x]:
                    code = item_name if item_name in elements else col_to_code.get(item_name)
                    if not code or code not in elements:
                        action_stops.append(f"action target {item_name} has no element on {page_name} - edit")
                        continue
                    pos_asserts.append(f"check {code} {pos_phrase}")
                    neg_asserts.append(f"check {code} {neg_phrase}")
            elif aname == "set":
                for item in a.get("BSVS1") or []:
                    col = str((item.get("BRA2") or {}).get("BRX1") or "")
                    code = col_to_code.get(col)
                    if not code or code not in elements:
                        action_stops.append(f"action target {col or '?'} has no element on {page_name} - edit")
                        continue
                    elem_type = elements[code].get("type", "Text")
                    col_ref = columns.get(col, (None, None))[1]
                    expected, stop = _set_expected(item, elem_type, lookups, col_ref)
                    if stop:
                        action_stops.append(stop)
                        continue
                    pos_asserts.append(f"check-value {code} eq {_quote(expected)}")
                    if has_cond and expected != "":
                        if elem_type == "Boolean":
                            neg_resets.append(f'set {code} "{"false" if expected == "true" else "true"}"')
                        else:
                            neg_resets.append(f"clear {code}")
                        neg_asserts.append(f"check-value {code} ne {_quote(expected)}")
            else:
                action_stops.append(f"unsupported action {aname or short_type(a.get('JI0', ''))} - edit")

        if pos_asserts:
            lines.extend(pos_setup)
            lines.extend(pos_asserts)
        for s in action_stops:
            lines.append(f"# stop: {s}")
            stops.append(f"{entry.name}: {s}")
        if has_cond and neg_setup and neg_asserts:
            lines.extend(neg_setup)
            lines.extend(neg_resets)
            lines.extend(neg_asserts)

    return lines, stops


# --------------------------------------------------------------------------- #
# Page resolution and full `.act` case assembly
# --------------------------------------------------------------------------- #


def _find_form_page_for_entity(workspace: Path, entity: str) -> str | None:
    """Locate a Freedom UI form page bound to `entity` in `workspace` (preferring `<entity>_FormPage`)."""
    from ..describe.index import packages_of
    from ..page.fold import is_freedom
    from ..page.schema import PageSchema

    preferred = f"{entity}_FormPage"
    fallback: str | None = None
    for pkg in packages_of(workspace):
        schemas = pkg / "Schemas"
        if not schemas.is_dir():
            continue
        for folder in sorted(schemas.iterdir()):
            if not (folder / "descriptor.json").is_file() or not is_freedom(folder, folder.name):
                continue
            if folder.name == preferred:
                return folder.name
            if fallback is None and folder.name.endswith("_FormPage"):
                try:
                    if PageSchema(pkg, folder.name).entity == entity:
                        fallback = folder.name
                except (OSError, ValueError, KeyError):
                    continue
    return fallback


def _bindings_of_page(workspace: Path, page_schema: str, env=None) -> tuple[dict[str, str], str | None, dict]:
    """({attribute_or_column: element_code}, primary_entity, fallback_page_file) from the folded layers of `page_schema`."""
    from ..describe.body import copies, read
    from ..describe.merge import layers_in_order
    from ..page.catalog import FRAMEWORK_TYPE, PICKER_TYPE, TEMPLATE_ELEMENTS
    from ..page.fold import CLIENT, _deep, _parse_freedom_body, fold
    from ..page.schema import PageSchema

    layers = layers_in_order(workspace, page_schema, env, CLIENT)
    if not layers:
        return {}, None, {}
    site_ids = {r["package"]: r["id"] for r in copies(env, page_schema)} if env is not None and any(x.folder is None for x in layers) else {}
    all_ops: list[dict] = []
    attrs: dict = {}
    sources: dict = {}
    primary_ds = "PDS"
    base_parent = None
    for layer in layers:
        if layer.folder is not None and (layer.folder / f"{page_schema}.js").is_file():
            pg = PageSchema(layer.folder.parent.parent, page_schema)
            if not layer.replacing and base_parent is None:
                base_parent = (pg.descriptor.data.get("Parent") or {}).get("Name")
            all_ops.extend(pg.view_config_diff)
            _deep(attrs, pg.attributes)
            _deep(sources, pg.data_sources)
            primary_ds = pg.primary or primary_ds
        elif layer.package in site_ids:
            body = read(env, site_ids[layer.package])
            ops, l_attrs, l_sources = _parse_freedom_body(body) if body.strip() else ([], {}, {})
            all_ops.extend(ops)
            _deep(attrs, l_attrs)
            _deep(sources, l_sources)
    primary_entity = ((sources.get(primary_ds) or {}).get("config") or {}).get("entitySchemaName")
    folded = fold(all_ops)
    entries = {e["code"]: copy.deepcopy(e) for e in TEMPLATE_ELEMENTS.get(base_parent, [])}
    mapping: dict[str, str] = {}
    for code, el in folded.items():
        if el.get("removed"):
            entries.pop(code, None)
            continue
        values = el.get("values") or {}
        control = values.get("control")
        if isinstance(control, str) and control.startswith("$"):
            attr_name = control[1:]
            mapping.setdefault(attr_name, code)
            attr = attrs.get(attr_name)
            path = ((attr.get("modelConfig") or {}).get("path") or "") if isinstance(attr, dict) else ""
            ds, _, col = path.partition(".")
            if col and (ds == primary_ds or not primary_ds):
                mapping.setdefault(col, code)
        kind = values.get("type")
        if kind in FRAMEWORK_TYPE:
            ftype = FRAMEWORK_TYPE[kind]
            if kind == "crt.NumberInput":
                ftype = "Decimal"
            elif kind == "crt.DateTimePicker":
                ftype = PICKER_TYPE.get(values.get("pickerType"), "DateTime")
            entries[code] = {"code": code, "label": "", "type": ftype}
    name = page_schema[:-len("_FormPage")] + "Form" if page_schema.endswith("_FormPage") else page_schema
    fallback = {"name": name, "elements": list(entries.values())}
    return mapping, primary_entity, fallback


def rules_case(
    package: Path | str,
    target: str,
    env=None,
    page_file: dict | Path | str | None = None,
    user: str = "Supervisor",
    header: str | None = None,
) -> tuple[str, list[str], str]:
    """Build the `.act` case for every folded rule of `target` over its add-on layers.

    Returns `(case_text, stops, page_schema_or_target)`.
    """
    from ..describe.index import packages_of
    from ..page.fold import folded_page_file
    from ..workspace import Workspace

    pkg = Path(package).resolve()
    ws = _workspace_of(pkg)
    rules, kind, target_name = folded_rules(ws, target, env=env)
    if not rules:
        raise KeyError(f"no business rules found for {_addon_name(target)} in {ws}" + ("" if env is not None else " (pass --env for site layers)"))

    # Resolve the page schema name and page file
    page_schema: str | None = None
    if kind == PAGE:
        page_schema = target_name
    elif kind == ENTITY:
        page_schema = _find_form_page_for_entity(ws, target_name)

    bound_map: dict[str, str] = {}
    page_entity: str | None = None
    fallback_pf: dict = {}
    if page_schema:
        bound_map, page_entity, fallback_pf = _bindings_of_page(ws, page_schema, env=env)

    if isinstance(page_file, dict):
        pf = page_file
    elif page_file is not None:
        pf = json.loads(Path(page_file).read_text(encoding="utf-8-sig"))
    else:
        if not page_schema:
            raise KeyError(f"no Freedom UI form page found for {target_name} in {ws}; pass --page-file <file>")
        try:
            pf, _ = folded_page_file(ws, page_schema, env=env)
        except KeyError:
            if not fallback_pf:
                raise
            pf = fallback_pf

    page_name = str(pf.get("name") or page_schema or target_name)
    elements = {e["code"]: e for e in pf.get("elements") or [] if e.get("code")}

    # Map attribute / column names -> element codes on the page
    col_to_code: dict[str, str] = {code: code for code in elements}
    entity_name: str | None = target_name if kind == ENTITY else None
    for key, code in bound_map.items():
        if code in elements:
            col_to_code[key] = code
    if page_entity and not entity_name:
        entity_name = page_entity

    pkgs = packages_of(ws)
    ordered_pkgs = ([pkg] if (pkg / "descriptor.json").is_file() else []) + [p for p in pkgs if p != pkg]
    lookups = _LookupResolver(ordered_pkgs, env=env)
    columns = Workspace(ordered_pkgs[0]).columns(entity_name) if (ordered_pkgs and entity_name) else {}

    out_lines: list[str] = []
    if header:
        out_lines.append(header)
    out_lines += [f"use {user}", f"open {page_name}"]
    stops: list[str] = []
    mutated = False
    for entry in rules:
        block, rule_stops = rule_to_lines(entry, elements, col_to_code, lookups, columns, page_name)
        if not block:
            continue
        out_lines.append("")
        out_lines.extend(block)
        stops.extend(rule_stops)
        if any(line.startswith(("set ", "clear ")) for line in block):
            mutated = True

    if mutated:
        out_lines.append("")
        if "BackButton" in elements:
            out_lines += ["click BackButton no-answer", 'answer "Don\'t save"']
        elif "CancelButton" in elements:
            out_lines.append("click CancelButton")

    return "\n".join(out_lines) + "\n", stops, page_schema or target_name
