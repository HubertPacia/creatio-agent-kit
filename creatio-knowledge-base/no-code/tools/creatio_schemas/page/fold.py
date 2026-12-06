"""A page over its layers (S24-T05): the fold of each layer's diff operations, the snapshot lines, the fold of a Classic method.

    fold(ops)                     name -> element after insert / merge / remove / move, applied in order
    folded_page_file(ws, page)    the UI test utility's page file over every layer of `layers_in_order` (site copies with `env`)
    classic_page_file(ws, page)   the same for a Classic page: the `diff` of its parent pages' layers, then of its own (S59-T02)
    disk_lines(workspace, page)   the snapshot lines of a page on disk (Freedom or Classic), over `layers_in_order`
    page_file_lines(path)         the site lines from the page file the UI test utility's `analyse` writes
    fold_method(lower, upper)     a Classic method overridden in two layers as one: the upper body with its
                                  `this.callParent(arguments)` statement replaced by the lower body

The fold is what the Shell (Freedom `viewConfigDiff`) and the SchemaBuilder (Classic `diff`) do with the layers of a page:
the operations of every layer, base first, applied one after another. A `merge` deep-merges its values; a `remove` with
`properties` drops those values, without them the element and every element under it; a `move` changes the parent.
"""

from __future__ import annotations

import copy
import json
import re
from pathlib import Path

from ..text import mask

CLIENT = "ClientUnitSchemaManager"
LAYER_LINES = ("layers:", "siblings", "copy ", "layer ")  # what a merge changes by design; compare --ignore-layers drops them


def layers_on_site(env, schema: str) -> list[dict]:
    """Read every client layer from the site in fold order."""
    from ..describe.body import read
    from ..records import quote

    rows = env.sql(f'''select s."Id"::text "id", p."Name"::text "package",
  p."HierarchyLevel" "level", s."ModifiedOn"::text "modifiedOn"
from "SysSchema" s join "SysPackage" p on p."Id" = s."SysPackageId"
where s."Name" = {quote(schema)} and s."ManagerName" = '{CLIENT}'
order by s."ExtendParent", p."HierarchyLevel", p."Name" collate "C", s."Id"''')
    return [dict(row, body=read(env, row["id"])) for row in rows]


def _deep(into: dict, values: dict) -> None:
    for k, v in values.items():
        if isinstance(v, dict) and isinstance(into.get(k), dict):
            _deep(into[k], v)
        else:
            into[k] = json.loads(json.dumps(v))


def fold(ops: list[dict]) -> dict[str, dict]:
    """name -> {"parent", "property", "index", "values", "base"} (`base`: first met in a merge, so it lives below the layers),
    or {"removed": True} for an element a layer removed."""
    out: dict[str, dict] = {}
    for op in ops:
        name, kind = op.get("name"), op.get("operation")
        if not name:
            continue
        values = op.get("values") if isinstance(op.get("values"), dict) else {}
        if kind == "insert":
            out[name] = {"parent": op.get("parentName"), "property": op.get("propertyName"), "index": op.get("index"),
                         "values": json.loads(json.dumps(values)), "base": False}
            continue
        el = out.get(name)
        if el is None or el.get("removed"):
            el = out[name] = {"parent": None, "property": None, "index": None, "values": {}, "base": True}
        if kind == "merge":
            _deep(el["values"], values)
        elif kind == "move":
            el["parent"] = op.get("parentName", el["parent"])
            el["property"] = op.get("propertyName", el["property"])
            el["index"] = op.get("index", el["index"])
        elif kind == "remove":
            props = op.get("properties")
            if props:
                for p in props:
                    el["values"].pop(p, None)
                continue
            gone = {name}
            while True:  # the children follow their parent
                more = {n for n, e in out.items() if not e.get("removed") and e.get("parent") in gone} - gone
                if not more:
                    break
                gone |= more
            for n in gone:
                out[n] = {"removed": True}
    return out


def _text(value) -> str:
    if value is None:
        return ""
    return value if isinstance(value, str) else json.dumps(value, ensure_ascii=False, sort_keys=True)


def element_lines(folded: dict[str, dict], type_key: str, keys_only: bool = False) -> list[str]:
    """`element <name> <type> [parent <p>] [caption <c>]` (Freedom: the caption or the label), or with `keys_only` (Classic,
    whose values are JavaScript) `element <name> [parent <p>] values <key>, <key>`; `removed <name>`."""
    out = []
    for name, el in folded.items():
        if el.get("removed"):
            out.append(f"removed {name}")
            continue
        v = el["values"]
        if keys_only:
            line = f"element {name}" + (f" parent {el['parent']}" if el["parent"] else "") + (f" values {', '.join(sorted(v))}" if v else "")
            out.append(line)
            continue
        line = f"element {name} {_text(v.get(type_key)) or '?'}"
        if el["parent"]:
            line += f" parent {el['parent']}"
        caption = v.get("caption", v.get("label"))
        if caption is not None:
            line += f" caption {_text(caption)}"
        out.append(line)
    return out


_KEY_RE = re.compile(r'"([^"]*)"|\'([^\']*)\'|([\w$.]+)')


def top_members(text: str) -> list[tuple[str, str]]:
    """(key, `key: value` source) of each member of a JavaScript object literal's first level."""
    masked = mask(text)
    start = masked.find("{")
    out, depth, i, cur = [], 0, start + 1, None
    while 0 <= start < i < len(masked):
        ch = masked[i]
        if depth == 0 and cur is None and not ch.isspace() and ch not in ",}":
            m = _KEY_RE.match(text, i)
            if m:
                cur = (next(g for g in m.groups() if g is not None), i)
                i = m.end()
                continue
        if ch in "{[(":
            depth += 1
        elif ch in "}])":
            if depth == 0:
                break
            depth -= 1
        elif ch == "," and depth == 0 and cur:
            out.append((cur[0], text[cur[1]:i].rstrip()))
            cur = None
        i += 1
    if cur:
        out.append((cur[0], text[cur[1]:i].rstrip()))
    return out


def top_keys(text: str) -> list[str]:
    """The keys of a JavaScript object literal's first level (`{ "a": function() {...}, b: {...} }` -> a, b)."""
    return [k for k, _ in top_members(text)]


def _freedom_lines(pages) -> list[str]:
    ops = [op for page, _ in pages for op in page.view_config_diff]
    lines = element_lines(fold(ops), "type")
    i = 0
    for page, package in pages:
        for request, _ in page.handlers():
            i += 1
            lines.append(f"handler {request} #{i}")
            lines.append(f"layer handler {request} {package}")
    raw = [(page.raw_sections(), package) for page, package in pages]
    for sec, word in (("SCHEMA_CONVERTERS", "converter"), ("SCHEMA_VALIDATORS", "validator")):
        keys = {}
        for r, package in raw:
            for k in top_keys(r.get(sec, "{}")):
                keys.setdefault(k, []).append(package)
        lines += [f"{word} {k}" for k in keys]
    return lines


def _classic_lines(pages) -> list[str]:
    ops = [{"operation": op["operation"], "name": op["name"], "parentName": op["parentName"], "propertyName": op["propertyName"],
            "index": op["index"], "values": {k: True for k in op["values"]}} for page, _ in pages for op in page.diff_operations()]
    lines = element_lines(fold(ops), "itemType", keys_only=True)
    methods: dict[str, list[str]] = {}
    for page, package in pages:
        for m in page.methods():
            methods.setdefault(m["name"], []).append(package)
    lines += [f"method {name}" for name in methods] + [f"layer method {name} {' > '.join(ps)}" for name, ps in methods.items()]
    for sec, word in (("attributes", "attribute"), ("messages", "message"), ("details", "detail"), ("mixins", "mixin"), ("modules", "module")):
        keys = []
        for page, _ in pages:
            keys += [k for k in page.entries(sec) if k not in keys]
        lines += [f"{word} {k}" for k in keys]
    return lines


def is_freedom(folder: Path, page: str) -> bool:
    """A Freedom UI body has the view config marker; a Classic one is an AMD module without it (`ClassicSchema.is_classic`
    alone says yes to both)."""
    body = Path(folder) / f"{page}.js"
    return body.is_file() and "/**SCHEMA_VIEW_CONFIG_DIFF*/" in body.read_text(encoding="utf-8-sig", errors="replace")


def _is_classic_text(body: str) -> bool:
    """A site body is Classic UI when it is an AMD module without the Freedom view config."""
    return "define(" in body and "/**SCHEMA_VIEW_CONFIG_DIFF*/" not in body and "viewConfigDiff" not in body


def disk_lines(workspace, page: str, env=None) -> list[str]:
    """`layers: a > b`, then the folded elements and the handler / converter / validator lines (Freedom) or the method /
    attribute / message / detail / mixin / module lines (Classic) of the page over its copies in the workspace."""
    from ..classicui.schema import ClassicSchema
    from ..describe.merge import layers_in_order
    from .schema import PageSchema

    layers = [x for x in layers_in_order(workspace, page, env, CLIENT) if x.folder is not None]
    if not layers:
        raise KeyError(f"no page {page} in the workspace {workspace}")
    classic = not is_freedom(layers[0].folder, page)
    cls = ClassicSchema if classic else PageSchema
    pages = [(cls(x.folder.parent.parent, page), x.package) for x in layers]
    lines = ["layers: " + " > ".join(x.package for x in layers)]
    if any(x.siblings for x in layers):
        lines.append("siblings ordered by name: " + ", ".join(x.package for x in layers if x.siblings))
    return lines + (_classic_lines(pages) if classic else _freedom_lines(pages))


def page_file_lines(path: Path | str) -> list[str]:
    """`page <code> <type> <label> [columns a, b] [tabs x, y]` per element of a page file (`analyse` writes them)."""
    data = json.loads(Path(path).read_text(encoding="utf-8-sig"))
    out = []
    for e in data.get("elements", []):
        line = f"page {e.get('code')} {e.get('type')} {e.get('label', '')}".rstrip()
        for key in ("columns", "tabs"):
            if e.get(key):
                line += f" {key} " + ", ".join(c if isinstance(c, str) else _text(c) for c in e[key])
        out.append(line)
    return out


# --------------------------------------------------------------------------- #
# The UI test utility's page file from the fold of every layer (S59-T01)
# --------------------------------------------------------------------------- #

_PARENT_SQL = """select ps."Name"::text "parent" from "SysSchema" s join "SysSchema" ps on ps."Id" = s."ParentId"
where s."Name" = {name} and not s."ExtendParent" and s."ManagerName" = 'ClientUnitSchemaManager' limit 1"""
_SITE_STRINGS_SQL = """select l."SysSchemaId"::text "id", l."Key"::text "key", coalesce(l."Value", '')::text "value"
from "SysLocalizableValue" l join "SysCulture" c on c."Id" = l."SysCultureId"
where l."SysSchemaId" in ({ids}) and c."Name" = {culture} and l."Key" like 'LocalizableStrings.%.Value' and l."Value" is not null"""
_ENTITY_CAPTIONS_SQL = """select s."Name"::text "entity", l."Key"::text "key", coalesce(l."Value", '')::text "value"
from "SysLocalizableValue" l join "SysSchema" s on s."Id" = l."SysSchemaId"
join "SysCulture" c on c."Id" = l."SysCultureId" join "SysPackage" p on p."Id" = s."SysPackageId"
where s."ManagerName" = 'EntitySchemaManager' and s."Name" in ({entities})
  and c."Name" = {culture} and l."Key" like 'Columns.%.Caption' and l."Value" is not null
order by s."ExtendParent", p."HierarchyLevel", p."Name\""""
_STRING_REF_RE = re.compile(r"#ResourceString\(([\w.]+)\)#|\$Resources\.Strings\.([\w.]+)")
_RULE_PATH_RE = re.compile(
    r'^MetaData\.Schema\.AD4\.BRS1\.\["([^"]+)"\]'
    r'(?:\.(BR4)'
    r'|\.(BR1)(?:\.\["([^"]+)"\](?:\.(BRC2)(?:\.\["([^"]+)"\](?:\.(\w+))?)?)?)?)?$'
)


def _parse_freedom_body(body: str) -> tuple[list[dict], dict, dict]:
    """(viewConfigDiff ops, attributes, dataSources) of a Freedom UI `.js` body string (disk or site)."""
    from .schema import JSON_SECTIONS, MOBILE_KEYS, PageSchema, strip_comments

    body = body.lstrip("\ufeff")
    sections: dict[str, object] = {}
    for sec in JSON_SECTIONS:
        m = re.search(rf"/\*\*{sec}\*/(.*?)/\*\*{sec}\*/", body, re.S)
        if m:
            sections[sec] = json.loads(re.sub(r",(\s*[\]}])", r"\1", strip_comments(m.group(1))))
    if not sections and body.lstrip().startswith("{"):
        data = json.loads(body)
        for key, sec in MOBILE_KEYS.items():
            if key in data:
                sections[sec] = data[key]
    ops = sections.get("SCHEMA_VIEW_CONFIG_DIFF") if isinstance(sections.get("SCHEMA_VIEW_CONFIG_DIFF"), list) else []
    if isinstance(sections.get("SCHEMA_VIEW_MODEL_CONFIG"), dict):
        attrs = sections["SCHEMA_VIEW_MODEL_CONFIG"].get("attributes") or {}
    elif isinstance(sections.get("SCHEMA_VIEW_MODEL_CONFIG_DIFF"), list):
        attrs = PageSchema._merged_tree(sections["SCHEMA_VIEW_MODEL_CONFIG_DIFF"], "attributes")
    else:
        attrs = {}
    if isinstance(sections.get("SCHEMA_MODEL_CONFIG"), dict):
        sources = sections["SCHEMA_MODEL_CONFIG"].get("dataSources") or {}
    elif isinstance(sections.get("SCHEMA_MODEL_CONFIG_DIFF"), list):
        sources = PageSchema._merged_tree(sections["SCHEMA_MODEL_CONFIG_DIFF"], "dataSources")
    else:
        sources = {}
    return ops, attrs if isinstance(attrs, dict) else {}, sources if isinstance(sources, dict) else {}


def _apply_rule_edit(rules: dict[str, dict], op: str, path: str, value: str) -> None:
    """Apply one `DiffStorage` base-rule line to the folded `rules` map (`rule uid lower -> rule dict`)."""
    m = _RULE_PATH_RE.match(path)
    if not m:
        return
    ruid, br4, br1, cuid, brc2, auid, field = m.groups()
    ruid = ruid.lower()
    if not br4 and not br1:
        if op == "-":
            rules.pop(ruid, None)
        return
    if br4:
        if ruid in rules:
            if op == "-":
                rules[ruid].pop("BR4", None)
            elif op in ("+", "="):
                rules[ruid]["BR4"] = json.loads(value)
        return
    if not cuid:
        if op == "+":
            rules.setdefault(ruid, {"UId": ruid, "BR1": []}).setdefault("BR1", []).append(json.loads(value))
        return
    cuid = cuid.lower()
    if not brc2:
        if op == "-" and ruid in rules:
            rules[ruid]["BR1"] = [c for c in rules[ruid].get("BR1", []) if str(c.get("UId", "")).lower() != cuid]
        return
    cases = rules.setdefault(ruid, {"UId": ruid, "BR1": []}).setdefault("BR1", [])
    case = next((c for c in cases if str(c.get("UId", "")).lower() == cuid), None)
    if case is None:
        if op == "-":
            return
        case = {"UId": cuid, "BRC2": []}
        cases.append(case)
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


def _rule_toggled_over(workspace, page: str, env=None) -> set[str]:
    """Element names shown or hidden by `<Page>BusinessRule` over every layer (own rules and base edits)."""
    from ..describe.body import copies, read
    from ..describe.merge import layers_in_order
    from ..rules import RuleSchema
    from ..rules.actions import ACTION_BY_CLASS
    from ..rules.model import RULES_PATH
    from ..rules.storage import load_storage

    addon = f"{page}BusinessRule"
    layers = layers_in_order(workspace, addon, env, "AddonSchemaManager")
    if not layers:
        return set()
    ids = {r["package"]: r["id"] for r in copies(env, addon)} if env is not None and any(x.folder is None for x in layers) else {}
    rules: dict[str, dict] = {}
    for x in layers:
        if x.folder is not None and (x.folder / "properties.json").is_file():
            storage = RuleSchema(x.folder.parent.parent, addon).storage
        elif x.package in ids:
            text = read(env, ids[x.package]).lstrip("\ufeff")
            if not text.strip():
                continue
            storage = load_storage(text, "\r\n")
        else:
            continue
        for rule in storage.rules:
            uid = str(rule.get("UId", "")).lower()
            if uid:
                rules[uid] = copy.deepcopy(rule)
        if storage.replacing:
            for op, path, value, rule, _ in storage.ops:
                if rule is None and path.startswith(RULES_PATH):
                    _apply_rule_edit(rules, op, path, value)
    names: set[str] = set()
    for rule in rules.values():
        if rule.get("BR4", True) is False:
            continue
        for case in rule.get("BR1") or []:
            for action in case.get("BRC2") or []:
                if action.get("BRA5", True) is False:
                    continue
                if getattr(ACTION_BY_CLASS.get(action.get("JI0")), "name", None) in ("show", "hide"):
                    names.update(n for n in str(action.get("BRA4", "")).split(",") if n)
    return names


def _disk_strings(page_schema, culture: str) -> dict[str, str]:
    out = {}
    for key in page_schema.resources.ordered_keys(culture):
        if key.startswith("LocalizableStrings.") and key.endswith(".Value"):
            val = page_schema.resources.get(key, culture)
            if val is not None:
                out[key[len("LocalizableStrings."):-len(".Value")]] = val
    return out


def folded_page_file(workspace, page: str, name: str | None = None, culture: str | None = None, env=None) -> tuple[dict, list[str]]:
    """The UI test utility's page file built from the fold of every layer of `page` over `layers_in_order` (site copies too with `env`).
    Returns `(page_dict, notes)`; `page_dict["layers"]` and `notes[0]` name the folded layers in order."""
    from ..describe.body import copies, read
    from ..describe.index import packages_of
    from ..describe.merge import layers_in_order
    from ..records import quote
    from ..resources import Resources
    from ..workspace import Workspace
    from .catalog import FRAMEWORK_TYPE, PICKER_TYPE, TEMPLATE_ELEMENTS
    from .schema import PageSchema

    culture = culture or "en-US"
    layers = layers_in_order(workspace, page, env, CLIENT)
    if not layers:
        raise KeyError(f"no copy of {page} in {workspace}" + ("" if env is not None else " - pass --env to read the site's copies"))
    site_ids = {r["package"]: r["id"] for r in copies(env, page)} if env is not None and any(x.folder is None for x in layers) else {}
    on_disk = [x for x in layers if x.folder is not None and (x.folder / f"{page}.js").is_file()]
    if on_disk and not is_freedom(on_disk[0].folder, page) or not on_disk and env is not None and next(
            (_is_classic_text(read(env, site_ids[x.package])) for x in layers if x.package in site_ids), False):
        return classic_page_file(workspace, page, name, culture, env)
    layer_data = []
    base_parent = None
    need_site_ids: list[str] = []
    for x in layers:
        if x.folder is not None and (x.folder / f"{page}.js").is_file():
            pg = PageSchema(x.folder.parent.parent, page)
            if not x.replacing and base_parent is None:
                base_parent = (pg.descriptor.data.get("Parent") or {}).get("Name")
            layer_data.append((x, pg.view_config_diff, pg.attributes, pg.data_sources, _disk_strings(pg, culture), None))
        elif x.package in site_ids:
            sid = site_ids[x.package]
            body = read(env, sid)
            ops, attrs, sources = _parse_freedom_body(body) if body.strip() else ([], {}, {})
            if _STRING_REF_RE.search(body):
                need_site_ids.append(sid)
            layer_data.append((x, ops, attrs, sources, None, sid))
    if not layer_data:
        raise KeyError(f"no body of {page} could be read over {', '.join(x.package for x in layers)}")
    if base_parent is None and env is not None and any(not x.replacing and x.folder is None for x in layers):
        rows = env.sql(_PARENT_SQL.format(name=quote(page)))
        base_parent = rows[0]["parent"] if rows else None
    site_strings: dict[str, dict[str, str]] = {}
    if need_site_ids and env is not None:
        id_list = ", ".join(quote(sid) for sid in dict.fromkeys(need_site_ids))
        for r in env.sql(_SITE_STRINGS_SQL.format(ids=id_list, culture=quote(culture))):
            key = r.get("key", "")
            if key.startswith("LocalizableStrings.") and key.endswith(".Value"):
                site_strings.setdefault(r["id"], {})[key[len("LocalizableStrings."):-len(".Value")]] = r.get("value", "")

    all_ops: list[dict] = []
    attrs: dict = {}
    sources: dict = {}
    strings: dict[str, str] = {}
    for x, ops, layer_attrs, layer_sources, disk_str, sid in layer_data:
        all_ops.extend(ops)
        _deep(attrs, layer_attrs)
        _deep(sources, layer_sources)
        strings.update(disk_str if disk_str is not None else site_strings.get(sid or "", {}))

    pkgs = packages_of(workspace)
    ws = Workspace(pkgs[0])
    entity_captions: dict[str, dict[str, str]] = {}
    site_entity_captions_loaded = False

    def captions_of(entity: str) -> dict[str, str]:
        nonlocal site_entity_captions_loaded
        if entity in entity_captions:
            return entity_captions[entity]
        out: dict[str, str] = {}
        for hit in ws.find(entity, "EntitySchemaManager"):
            res = Resources(hit["dir"].parent.parent / "Resources" / f"{entity}.Entity")
            for key in res.ordered_keys(culture):
                if key.startswith("Columns.") and key.endswith(".Caption"):
                    out.setdefault(key[len("Columns."):-len(".Caption")], res.get(key, culture) or "")
        entity_captions[entity] = out
        if not out and env is not None and not site_entity_captions_loaded:
            site_entity_captions_loaded = True
            missing = sorted({e for v in sources.values() if isinstance(v, dict)
                              for e in [((v.get("config") or {}).get("entitySchemaName") or "")] if e and not ws.find(e, "EntitySchemaManager")})
            if missing:
                names_sql = ", ".join(quote(e) for e in missing + ["BaseEntity"])
                for r in env.sql(_ENTITY_CAPTIONS_SQL.format(entities=names_sql, culture=quote(culture))):
                    key = r.get("key", "")
                    if key.startswith("Columns.") and key.endswith(".Caption"):
                        entity_captions.setdefault(r["entity"], {})[key[len("Columns."):-len(".Caption")]] = r.get("value", "")
        return entity_captions.get(entity) or entity_captions.get("BaseEntity") or {}

    def attr_path(key) -> str:
        attr = attrs.get(key) if isinstance(key, str) else None
        return ((attr.get("modelConfig") or {}).get("path") or "") if isinstance(attr, dict) else ""

    def resolve_text(value) -> str | None:
        if not isinstance(value, str):
            return None
        m = re.fullmatch(r"#ResourceString\(([\w.]+)\)#", value) or re.fullmatch(r"\$Resources\.Strings\.([\w.]+)", value)
        if not m:
            return None if value.startswith("$") else value
        key = m.group(1)
        if key in strings:
            return strings[key]
        path = attr_path(key) or next(
            (f"{d}.{key[len(d) + 1:]}" for d in sorted(sources, key=len, reverse=True) if key.startswith(d + "_")),
            key.replace("_", ".", 1),
        )
        ds, _, column = path.partition(".")
        entity = ((sources.get(ds) or {}).get("config") or {}).get("entitySchemaName")
        if not (entity and column):
            return None
        caps = captions_of(entity)
        return caps[column] if column in caps else entity_captions.get("BaseEntity", {}).get(column)

    def bound_type(values: dict) -> str | None:
        control = values.get("control")
        path = attr_path(control[1:]) if isinstance(control, str) and control.startswith("$") else ""
        ds, _, column = path.partition(".")
        entity = ((sources.get(ds) or {}).get("config") or {}).get("entitySchemaName")
        return ws.columns(entity).get(column, (None,))[0] if entity and column else None

    folded = fold(all_ops)
    toggled = _rule_toggled_over(workspace, page, env)
    entries = {e["code"]: copy.deepcopy(e) for e in TEMPLATE_ELEMENTS.get(base_parent, [])}
    toggle_targets: dict[str, str] = {"CardToggleTabPanel": "CardButtonToggleGroup"} if "CardButtonToggleGroup" in entries else {}
    for code, el in folded.items():
        if not el.get("removed") and (el.get("values") or {}).get("type") == "crt.ButtonToggleGroup" and el["values"].get("for"):
            toggle_targets[el["values"]["for"]] = code
    toggle_tabs: dict[str, list[tuple[int | None, str, str]]] = {}
    unknown: dict[str, list[str]] = {}
    hidden: list[str] = []
    unlabelled: list[str] = []

    for code, el in folded.items():
        if el.get("removed"):
            entries.pop(code, None)
            continue
        values = el["values"]
        if values.get("visible") is False and code not in toggled:
            entries.pop(code, None)
            hidden.append(code)
            continue
        if el.get("base") and code in entries:
            text = resolve_text(values.get("caption", values.get("label")))
            if text is not None:
                entries[code]["label"] = text
            if el.get("parent"):
                entries[code]["parent"] = el["parent"]
            continue
        kind = values.get("type")
        if kind == "crt.TabContainer" and el.get("parent") in toggle_targets:
            cap = resolve_text(values.get("caption", values.get("label")))
            if cap:
                toggle_tabs.setdefault(toggle_targets[el["parent"]], []).append((el.get("index"), cap, code))
            continue
        if kind not in FRAMEWORK_TYPE:
            if kind:
                unknown.setdefault(kind, []).append(code)
            continue
        ftype = FRAMEWORK_TYPE[kind]
        if kind == "crt.NumberInput":
            ftype = "Integer" if bound_type(values) == "Integer" else "Decimal"
        elif kind == "crt.DateTimePicker":
            col_type = bound_type(values)
            ftype = PICKER_TYPE.get(values.get("pickerType")) or (col_type if col_type in ("Date", "Time", "DateTime") else "DateTime")
        raw = values.get("caption", values.get("label"))
        label = "" if raw is None and kind == "crt.DataGrid" else resolve_text(raw)
        if label is None:
            unlabelled.append(code)
            label = ""
        entry: dict = {"code": code, "label": label, "type": ftype}
        if el.get("parent"):
            entry["parent"] = el["parent"]
        if kind == "crt.DataGrid":
            entry["columns"] = [resolve_text(c.get("caption")) or "" for c in values.get("columns", [])]
        elif kind == "crt.ButtonToggleGroup":
            tabs = [resolve_text(t) or t for t in values["tabs"]] if isinstance(values.get("tabs"), list) else []
            panels = dict(values["panels"]) if isinstance(values.get("panels"), dict) else {}
            if not tabs:
                kids = [(n, e) for n, e in folded.items() if not e.get("removed") and e.get("parent") == code]
                kids.sort(key=lambda item: (item[1].get("index") is None, item[1].get("index") or 0))
                for kname, kel in kids:
                    kcap = resolve_text((kel.get("values") or {}).get("caption", (kel.get("values") or {}).get("label")))
                    if kcap:
                        tabs.append(kcap)
                        if (kel.get("values") or {}).get("type") == "crt.TabContainer":
                            panels[kcap] = kname
            if not tabs and code in entries and entries[code].get("tabs"):
                tabs = list(entries[code]["tabs"])
            if not panels and code in entries and entries[code].get("panels"):
                panels = dict(entries[code]["panels"])
            if tabs:
                entry["tabs"] = tabs
            if panels:
                entry["panels"] = panels
        entries[code] = entry

    for group, items in toggle_tabs.items():
        if group not in entries:
            continue
        tabs = list(entries[group].get("tabs") or [])
        for idx, cap, _ in sorted(items, key=lambda item: (item[0] is None, item[0] or 0)):
            if cap not in tabs:
                if isinstance(idx, int) and 0 <= idx <= len(tabs):
                    tabs.insert(idx, cap)
                else:
                    tabs.append(cap)
        if tabs:
            entries[group]["tabs"] = tabs

    for code in toggled & entries.keys():
        entries[code]["conditional"] = True

    layer_names = [x.package for x in layers]
    result = {
        "name": name or (page[:-len("_FormPage")] + "Form" if page.endswith("_FormPage") else page),
        "layers": layer_names,
        "url": f"/0/Shell/#Card/{page}",
        "type": "FreedomUI",
        "elements": sorted(entries.values(), key=lambda e: (e["type"], e["code"])),
    }
    notes = ["layers: " + " > ".join(x.package + (" (site)" if x.folder is None else "") for x in layers)]
    if any(x.siblings for x in layers):
        notes.append("siblings ordered by name: " + ", ".join(x.package for x in layers if x.siblings))
    notes += [f"not written ({kind}): {', '.join(codes)}" for kind, codes in sorted(unknown.items())]
    if hidden:
        notes.append(f"hidden by the page (visible: false): {', '.join(hidden)}")
    if unlabelled:
        notes.append(f"label unknown, written empty (a page string or a column outside the workspace): {', '.join(unlabelled)}")
    if base_parent and base_parent not in TEMPLATE_ELEMENTS:
        notes.append(f"the elements of the parent {base_parent} are not known here: describe the page with analyse for its buttons and tabs")
    return result, notes


# --------------------------------------------------------------------------- #
# The Classic page file from the fold of every layer and its parent chain (S59-T02)
# --------------------------------------------------------------------------- #

_CLASSIC_STRINGS_SQL = """select s."Name"::text "schema", p."Name"::text "package", l."Key"::text "key", coalesce(l."Value", '')::text "value"
from "SysLocalizableValue" l join "SysSchema" s on s."Id" = l."SysSchemaId" join "SysPackage" p on p."Id" = s."SysPackageId"
join "SysCulture" c on c."Id" = l."SysCultureId"
where s."ManagerName" = 'ClientUnitSchemaManager' and s."Name" in ({names}) and c."Name" = {culture}
  and l."Key" like 'LocalizableStrings.%.Value' and l."Value" is not null
order by s."ExtendParent", p."HierarchyLevel", p."Name\""""
# column data value type -> the framework's Classic element type (docs/dsl.md "Classic UI"); a type not here renders no edit control
_CLASSIC_COLUMN_TYPE = {**dict.fromkeys(("Text", "ShortText", "MediumText", "LongText", "MaxSizeText", "EmailText", "WebText",
                                         "SecureText", "HashText", "LocalizableString"), "Text"),
                        **dict.fromkeys(("Float", "Float0", "Float1", "Float2", "Float3", "Float4", "Float8", "Money", "Money0", "Money1",
                                         "Money3"), "Decimal"),
                        "PhoneText": "Phone", "RichText": "RichText", "Integer": "Integer", "Boolean": "Boolean", "Date": "Date", "Time": "Time",
                        "DateTime": "DateTime", "Lookup": "Lookup"}
_CLASSIC_ATTRIBUTE_TYPE = {"TEXT": "Text", "INTEGER": "Integer", "FLOAT": "Decimal", "MONEY": "Decimal", "BOOLEAN": "Boolean", "DATE": "Date",
                           "TIME": "Time", "DATE_TIME": "DateTime", "LOOKUP": "Lookup", "ENUM": "Lookup"}
# a field's `className` -> the element type (the control table of docs/dsl.md "Classic UI")
_CLASSIC_CONTROL_TYPE = {"TextEdit": "Text", "MemoEdit": "RichText", "HtmlEdit": "RichText", "PhoneEdit": "Phone", "IntegerEdit": "Integer",
                         "FloatEdit": "Decimal", "MoneyEdit": "Decimal", "CheckBoxEdit": "Boolean", "DateEdit": "Date", "TimeEdit": "Time",
                         "LookupEdit": "Lookup", "ComboBoxEdit": "Lookup"}
_LITERAL_RE = re.compile(r"""\s*(?:"(?:[^"\\]|\\.)*"|'(?:[^'\\]|\\.)*')\s*""")


def _classic_ops(c) -> list[dict]:
    """The diff operations of one Classic layer with `values` read as data (layout._tree) and a remove's `properties`."""
    from ..classicui.layout import _tree
    from ..classicui.schema import _STRING_RE

    out = []
    for op in c.diff_operations():
        members = c._object(op["at"])
        values = _tree(c, *members["values"]) if "values" in members else {}
        caption = c._object(members["values"][0]).get("caption") if "values" in members else None
        if caption and isinstance(values.get("caption"), str) and not _LITERAL_RE.fullmatch(c.body[caption[0]:caption[1]]):
            values["caption"] = None  # an expression, not a text the page shows as written
        index = op["index"]
        item = {"operation": op["operation"], "name": op["name"], "parentName": op["parentName"], "propertyName": op["propertyName"],
                "index": int(index) if isinstance(index, str) and index.isdigit() else None, "values": values if isinstance(values, dict) else {}}
        if "properties" in members:
            item["properties"] = [a or b for a, b in _STRING_RE.findall(c.body[slice(*members["properties"])])]
        out.append(item)
    return out


def _site_entity_columns(env, entity: str) -> dict[str, str]:
    """column -> data value type name over every site copy of an object (its `SysSchema.MetaData`, the diff form)."""
    from ..describe.body import copies, read
    from ..files import ALL_DATA_VALUE_TYPES
    from ..workspace import parse_diff

    out: dict[str, str] = {}
    for r in copies(env, entity):
        if r.get("manager") != "EntitySchemaManager":
            continue
        for op, path, value in parse_diff(read(env, r["id"])):
            if op in "+=" and path == "MetaData.Schema.D2" and value.startswith("{"):
                col = json.loads(value)
                out[col["A2"]] = ALL_DATA_VALUE_TYPES.get(col.get("S2", ""), col.get("S2"))
    return out


def classic_page_file(workspace, page: str, name: str | None = None, culture: str | None = None, env=None) -> tuple[dict, list[str]]:
    """The UI test utility's Classic page file (`"type": "ClassicUI"`) from the fold of the `diff` of every layer of `page`, its parent
    pages' layers first (`classicui/layout.chain_bodies`); site copies with `env`. Returns `(page_dict, notes)` like `folded_page_file`."""
    from ..classicui.layout import PARENT_SQL, PROPERTIES, RULE_TYPES, _name, _state, _tree, chain_bodies
    from ..classicui.methods import view
    from ..classicui.view import ITEM_TYPES
    from ..describe.index import packages_of
    from ..records import quote
    from ..resources import Resources
    from ..workspace import Workspace

    culture = culture or "en-US"
    bodies = chain_bodies(Path(workspace) / page, page, env)  # chain_bodies reads the workspace as the folder above its package argument
    dirs = {p.name: p for p in packages_of(workspace)}
    layers = []
    for label, where, text, _ in bodies:
        schema, _, package = label.rpartition(":")
        layers.append((schema or page, package, where, view(text, schema or page)))
    site_strings: dict[tuple[str, str], dict[str, str]] = {}
    if env is not None and any(w == "site" for _, _, w, _ in layers):
        names = ", ".join(quote(n) for n in dict.fromkeys(s for s, _, _, _ in layers))
        for r in env.sql(_CLASSIC_STRINGS_SQL.format(names=names, culture=quote(culture))):
            site_strings.setdefault((r["schema"], r["package"]), {})[r["key"][len("LocalizableStrings."):-len(".Value")]] = r["value"]

    ops, strings, attributes, details, rules = [], {}, {}, {}, {}
    entity = None
    tabs: list[str] = []
    for schema, package, where, c in layers:
        if where == "workspace" and package in dirs:
            res = Resources(dirs[package] / "Resources" / f"{schema}.ClientUnit")
            strings.update({k[len("LocalizableStrings."):-len(".Value")]: res.get(k, culture) or "" for k in res.ordered_keys(culture)
                            if k.startswith("LocalizableStrings.") and k.endswith(".Value")})
        else:
            strings.update(site_strings.get((schema, package), {}))
        entity = c.entity or entity
        for key, props in c.attributes().items():
            attributes.setdefault(key, {}).update(props if isinstance(props, dict) else {})
        for key, props in c.details().items():
            details.setdefault(key, {}).update(props if isinstance(props, dict) else {})
        span = c.sections.get("businessRules")
        tree = _tree(c, *span) if span else {}
        for column, by_key in (tree.items() if isinstance(tree, dict) else []):
            for key, props in (by_key.items() if isinstance(by_key, dict) else []):
                if isinstance(props, dict):
                    _deep(rules.setdefault((column, key), {}), props)
        for op in _classic_ops(c):
            ops.append(op)
            n = op["name"]
            if op["operation"] == "remove" and not op.get("properties") or op["operation"] in ("insert", "move") and n in tabs:
                tabs = [t for t in tabs if t != n]
            if op["operation"] in ("insert", "move") and op["parentName"] == "Tabs" and (op["propertyName"] or "tabs") == "tabs":
                at = op["index"] if isinstance(op["index"], int) and op["index"] <= len(tabs) else len(tabs)
                tabs.insert(at, n)
    folded = fold(ops)
    tabs = [t for t in tabs if not (folded.get(t) or {}).get("removed")]
    placed = sorted((int(o), t) for t in tabs for o in [str(folded[t]["values"].get("order", ""))] if o.isdigit())
    tabs = [t for t in tabs if t not in {n for _, n in placed}]
    for order, t in placed:  # a tab with `order` takes that place once every insert is applied (the TabsCollection the page shows)
        tabs.insert(min(order, len(tabs)), t)

    columns: dict[str, str] = {}
    captions: dict[str, str] = {}
    if entity:
        ws = Workspace(next(iter(dirs.values())))
        if env is not None:
            columns.update(_site_entity_columns(env, entity))
            for r in env.sql(_ENTITY_CAPTIONS_SQL.format(entities=", ".join(quote(e) for e in ("BaseEntity", entity)), culture=quote(culture))):
                captions[r["key"][len("Columns."):-len(".Caption")]] = r["value"]
        columns.update({k: v[0] for k, v in ws.columns(entity).items()})
        for hit in ws.find(entity, "EntitySchemaManager"):
            res = Resources(hit["dir"].parent.parent / "Resources" / f"{entity}.Entity")
            captions.update({k[len("Columns."):-len(".Caption")]: res.get(k, culture) or "" for k in res.ordered_keys(culture)
                             if k.startswith("Columns.") and k.endswith(".Caption")})
    detail_captions: dict[str, str] = {}
    schemas = sorted({d["schemaName"] for d in details.values() if d.get("schemaName")})
    asked = {s: s for s in schemas}  # schema whose Caption is read -> the detail it names; a detail without one asks its parent
    for _ in range(4):
        if env is None or not asked:
            break
        found = {}
        for r in env.sql(_CLASSIC_STRINGS_SQL.format(names=", ".join(quote(s) for s in asked), culture=quote(culture))):
            if r["key"] == "LocalizableStrings.Caption.Value":
                found[r["schema"]] = r["value"]  # ordered by level: the upper copy wins
        detail_captions.update({asked[s]: v for s, v in found.items()})
        asked = {parent: d for s, d in asked.items() if s not in found
                 for parent in [(env.sql(PARENT_SQL.format(name=quote(s))) or [{}])[0].get("parent")] if parent}

    def text(value) -> str | None:
        if isinstance(value, dict) and str(value.get("bindTo", "")).startswith("Resources.Strings."):
            return strings.get(value["bindTo"][len("Resources.Strings."):])
        return value if isinstance(value, str) else None

    toggled = {column for (column, _), p in rules.items() if _state(p) == "enabled"
               and _name(p.get("ruleType", ""), RULE_TYPES) == "BINDPARAMETER" and _name(p.get("property", ""), PROPERTIES) == "VISIBLE"}

    def tab_of(n: str) -> str | None:
        seen = set()
        while n and n not in seen:
            seen.add(n)
            if n in tabs:
                return n
            n = (folded.get(n) or {}).get("parent")
        return None

    entries: dict[str, dict] = {}
    fields, hidden, unknown = [], [], []
    for n, el in folded.items():
        if el.get("removed") or el.get("base"):  # base: merged by a layer, inserted by none read - not on the page
            continue
        v = el["values"]
        if v.get("visible") is False:
            hidden.append(n)
            continue
        raw = str(v.get("itemType") or "")
        kind = ITEM_TYPES.get(int(raw)) if raw.isdigit() else raw.rsplit(".", 1)[-1] or None  # `this.Terrasoft.ViewItemType.X` too
        entry = None
        if n in tabs:
            entry = {"code": n, "label": text(v.get("caption")) or "", "type": "Tab"}
        elif kind == "BUTTON":
            # Save and Cancel render only on a dirty page: the framework records them without a caption (ClassicPageAnalyzer)
            entry = {"code": n, "label": "" if n in ("SaveButton", "DiscardChangesButton") else text(v.get("caption")) or "", "type": "Button"}
            if n == "SaveButton":
                entry["isSave"] = True
        elif kind == "DETAIL":
            schema = (details.get(n) or {}).get("schemaName") or n
            entry = {"code": schema, "label": detail_captions.get(schema, ""), "type": "Detail"}
            if schema != n:
                entry["name"] = n
        elif kind in (None, "MODEL_ITEM") and "generator" not in v and "items" not in v:
            column = v["bindTo"] if isinstance(v.get("bindTo"), str) else n
            attr = attributes.get(column) or {}
            ftype = _CLASSIC_COLUMN_TYPE.get(columns.get(column, "")) or _CLASSIC_ATTRIBUTE_TYPE.get(str(attr.get("dataValueType", "")).rsplit(".", 1)[-1])
            if ftype == "Text" and str(v.get("contentType", "")).rsplit(".", 1)[-1] in ("LONG_TEXT", "RICH_TEXT", "0", "4"):  # MemoEdit, HtmlEdit
                ftype = "RichText"
            ftype = _CLASSIC_CONTROL_TYPE.get(str(v.get("className", "")).rsplit(".", 1)[-1], ftype)
            if ftype is None:
                unknown.append(n)
                continue
            fields.append((n != column, n, column, ftype, text(v.get("caption")) or text(attr.get("caption")) or captions.get(column, ""), el))
            continue
        if entry is None:
            continue
        entries[entry["code"]] = _classic_place(entry, el, tab_of(n), n in toggled or isinstance(v.get("visible"), dict))
    for _, n, column, ftype, label, el in sorted(fields, key=lambda f: f[0]):  # the column's own control takes the column as its code
        code = n if column in entries else column
        entry = {"code": code, "label": label, "type": ftype}
        if code != n:
            entry["name"] = n
        entries[code] = _classic_place(entry, el, tab_of(n), n in toggled or column in toggled or isinstance(el["values"].get("visible"), dict))
    shown = [t for t in tabs if t in entries]
    if shown:
        entries["Tabs"] = {"code": "Tabs", "label": "", "type": "TabPanel", "tabs": [entries[t]["label"] for t in shown]}

    own = [(p, w) for s, p, w, _ in layers if s == page]
    result = {"name": name or page, "layers": [p for p, _ in own], "url": f"/0/Shell/#CardModuleV2/{page}", "type": "ClassicUI",
              "schema": page, "elements": sorted(entries.values(), key=lambda e: (e["type"], e["code"]))}
    notes = ["layers: " + " > ".join(p + (" (site)" if w == "site" else "") for p, w in own)]
    parents = list(dict.fromkeys(s for s, _, _, _ in layers if s != page))
    if parents:
        notes.append("parent pages folded first: " + " > ".join(parents))
    if hidden:
        notes.append(f"hidden by the page (visible: false): {', '.join(hidden)}")
    if unknown:
        notes.append(f"not written (a column or attribute whose type is not known here{'' if env is not None else ' - pass --env'}): {', '.join(unknown)}")
    return result, notes


def _classic_place(entry: dict, el: dict, tab: str | None, conditional: bool) -> dict:
    if el.get("parent"):
        entry["parent"] = el["parent"]
    if tab and tab != entry["code"]:
        entry["tab"] = tab
    if conditional:
        entry["conditional"] = True
    return entry


# --------------------------------------------------------------------------- #
# A Classic method in two layers
# --------------------------------------------------------------------------- #

_HEAD_RE = re.compile(r"\s*([\w$]+|\"[^\"]*\"|'[^']*')\s*:\s*function\s*\(([^)]*)\)\s*\{")
_CALL_RE = re.compile(r"(return\s+)?[\w$]+\s*\.\s*callParent\s*\(\s*arguments\s*\)\s*;?")
_DECL_RE = re.compile(r"\b(?:let|const)\s+([\w$]+)")


def _fn_depth(masked: str, start: int) -> list[int]:
    """For each offset from `start`, how many nested function bodies enclose it (0 = the method's own body)."""
    depth, stack, pending, out = 0, [], False, []
    for i in range(start, len(masked)):
        if masked.startswith("function", i) and not (masked[i - 1].isalnum() or masked[i - 1] in "_$") or masked.startswith("=>", i):
            pending = True
        ch = masked[i]
        if ch == "{":
            stack.append(pending)
            depth += pending
            pending = False
        elif ch == "}" and stack:
            depth -= stack.pop()
        elif ch == ";":
            pending = False
        out.append(depth)
    return out


def _parts(src: str):
    """(params, body inner text, masked inner, offset of the inner in src) of `name: function(params) { inner }`."""
    m = _HEAD_RE.match(mask(src)) and _HEAD_RE.match(src)
    if not m:
        return None
    end = src.rstrip().rfind("}")
    return [p.strip() for p in m.group(2).split(",") if p.strip()], src[m.end():end], mask(src)[m.end():end], m.end()


def fold_method(lower: str, upper: str) -> tuple[str | None, str]:
    """(the upper method with the lower body in place of its `this.callParent(arguments)`, "") or (None, why it cannot fold).
    Folds only what keeps the behaviour: the same parameters, one callParent in the upper method, not in a callback and its
    value not assigned, and an early `return` of the lower body only when the upper calls the parent last."""
    lo, up = _parts(lower), _parts(upper)
    if not lo or not up:
        return None, "not a `name: function(...) {...}` member"
    if lo[0] != up[0]:
        return None, f"parameters differ ({', '.join(lo[0])} / {', '.join(up[0])})"
    calls = [m for m in re.finditer(r"callParent\s*\(", up[2])]
    if len(calls) != 1:
        return None, f"{'no' if not calls else 'two or more'} callParent calls in the upper method"
    depth = _fn_depth(up[2], 0)
    if depth[calls[0].start()]:
        return None, "callParent inside a callback"
    stmt = next((m for m in _CALL_RE.finditer(up[1]) if m.start() <= calls[0].start() < m.end()), None)
    if not stmt or re.search(r"[=(,]\s*$", up[2][:stmt.start()]):
        return None, "callParent's value is used, or it is called with other arguments than `arguments`"
    after = up[2][stmt.end():].strip()
    lo_depth = _fn_depth(lo[2], 0)
    early = [m for m in re.finditer(r"\breturn\b", lo[2]) if not lo_depth[m.start()]]
    if early and after:
        return None, "the lower body may return early, and the upper one has code after callParent"
    clash = set(_DECL_RE.findall(lo[2])) & set(_DECL_RE.findall(up[2]))
    if clash:
        return None, f"both bodies declare {', '.join(sorted(clash))} with let / const"
    body = lo[1].strip("\r\n").rstrip()
    lines = body.replace("\r\n", "\n").split("\n")
    lo_indent = min((len(ln) - len(ln.lstrip()) for ln in lines if ln.strip()), default=0)
    line_start = up[1].rfind("\n", 0, stmt.start()) + 1
    indent = re.match(r"[ \t]*", up[1][line_start:]).group(0)
    nl = "\r\n" if "\r\n" in upper else "\n"
    inlined = nl.join((indent + ln[lo_indent:]) if ln.strip() else "" for ln in lines).lstrip()
    if stmt.group(1) and not early:  # `return this.callParent(arguments)` above a body that returns nothing of its own
        inlined = re.sub(r"(?<!return )(?<!return\t)([\w$]+\s*\.\s*callParent\s*\(\s*arguments\s*\))", r"return \1", inlined, count=1)
    new_inner = up[1][:stmt.start()] + inlined + up[1][stmt.end():]
    return upper[:up[3]] + new_inner + upper[up[3] + len(up[1]):], ""
