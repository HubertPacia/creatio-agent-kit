"""Freedom UI pages (client unit schemas) as package files.

The page body `Schemas/<Page>/<Page>.js` holds JSON between marker comments
(`/**SCHEMA_VIEW_CONFIG_DIFF*/[...]/**SCHEMA_VIEW_CONFIG_DIFF*/`). Those sections are parsed,
edited as data and rendered back in the file's own indentation; everything else in the body
(handlers with JavaScript in them, the define() wrapper) is kept as text. A section that was not
changed is not re-rendered, so an untouched page saves to the bytes it was read from.

Two body forms exist on 8.2.3 and both are handled: a designer-saved page has `viewModelConfig`
and `modelConfig` objects; a page clio created from a template has `viewModelConfigDiff` and
`modelConfigDiff` arrays of merge operations.
"""

from __future__ import annotations

import copy
import json
import re
from collections.abc import Iterator
from pathlib import Path

from ..files import dump_json, new_uid, newline_of, read_text, write_text
from ..resources import Resources
from ..schema import WARNING, Schema

JSON_SECTIONS = ("SCHEMA_VIEW_CONFIG_DIFF", "SCHEMA_VIEW_MODEL_CONFIG", "SCHEMA_VIEW_MODEL_CONFIG_DIFF",
                 "SCHEMA_MODEL_CONFIG", "SCHEMA_MODEL_CONFIG_DIFF")

# keys of a mobile page body (plain JSON) -> the section they correspond to
MOBILE_KEYS = {"viewConfigDiff": "SCHEMA_VIEW_CONFIG_DIFF", "viewModelConfig": "SCHEMA_VIEW_MODEL_CONFIG",
               "viewModelConfigDiff": "SCHEMA_VIEW_MODEL_CONFIG_DIFF", "modelConfig": "SCHEMA_MODEL_CONFIG",
               "modelConfigDiff": "SCHEMA_MODEL_CONFIG_DIFF"}

# column type -> (component type, extra values), what the 8.2.3 designer emits for a bound field
CONTROL_OF = {
    "ShortText": ("crt.Input", {}), "MediumText": ("crt.Input", {}), "LongText": ("crt.Input", {}),
    "MaxSizeText": ("crt.Input", {}), "Text": ("crt.Input", {}),
    "Integer": ("crt.NumberInput", {}), "Float": ("crt.NumberInput", {}), "Float1": ("crt.NumberInput", {}),
    "Float2": ("crt.NumberInput", {}), "Float3": ("crt.NumberInput", {}), "Float4": ("crt.NumberInput", {}),
    "Float8": ("crt.NumberInput", {}), "Money": ("crt.NumberInput", {}),
    "Boolean": ("crt.Checkbox", {}),
    "Date": ("crt.DateTimePicker", {"pickerType": "date"}),
    "DateTime": ("crt.DateTimePicker", {"pickerType": "datetime"}),
    "Time": ("crt.DateTimePicker", {"pickerType": "time"}),
    "Lookup": ("crt.ComboBox", {}),
    "RichText": ("crt.RichTextEditor", {}),
    "PhoneText": ("crt.PhoneInput", {}), "EmailText": ("crt.EmailInput", {}), "WebText": ("crt.WebInput", {}),
}

# DataValueType codes a grid column carries; the ones not listed render as text (1)
DVT_CODE = {"Guid": 0, "Text": 1, "Integer": 4, "Float": 5, "Money": 6, "DateTime": 7, "Date": 8, "Time": 9,
            "Lookup": 10, "Boolean": 12, "ShortText": 28, "MediumText": 29, "MaxSizeText": 30, "LongText": 31}

# DataValueType codes written by the 8.2.3 Freedom UI designer for detail grid columns (S62-T05)
DESIGNER_DVT_CODE = {"Guid": 0, "Text": 1, "Integer": 4, "Float": 5, "Float1": 5, "Float2": 5, "Float3": 5,
                     "Float4": 5, "Float8": 5, "Money": 6, "DateTime": 7, "Date": 8, "Time": 9,
                     "Lookup": 10, "Boolean": 12, "ShortText": 27, "MediumText": 28, "LongText": 29, "MaxSizeText": 30}

CONTAINER_TYPES = ("crt.TabContainer", "crt.GridContainer", "crt.FlexContainer", "crt.ExpansionPanel", "crt.TabPanel")

# template -> (asset, parent UId, parent name) of the empty pages clio's create-page writes on 8.2.3
PAGE_TEMPLATES = {"form": ("FormPage", "3b2e117f-8c6b-4ca5-80a2-7ebb497cddf9", "PageWithTabsFreedomTemplate"),
                  "list": ("ListPage", "3334b6c0-c8ab-4b59-a367-0c9182102552", "ListPageV2Template"),
                  # a process's pre-configured page (P-8.16): no object, one label; what the S45-T09 bed page carries
                  "mini": ("MiniPage", "ecdcc8ff-272c-4957-9381-7d74ce17e140", "BaseMiniPageTemplate")}

DEFAULT_FIELD_PARENT = "SideAreaProfileContainer"
DEFAULT_GRID_PARENT = "GeneralInfoTabContainer"
MANAGER = "ClientUnitSchemaManager"

# the empty body of a replacing copy: every marker section the parser reads, nothing in them (S48-T07, D64)
REPLACING_BODY = """define("@NAME@", /**SCHEMA_DEPS*/[]/**SCHEMA_DEPS*/, function/**SCHEMA_ARGS*/()/**SCHEMA_ARGS*/ {
\treturn {
\t\tviewConfigDiff: /**SCHEMA_VIEW_CONFIG_DIFF*/[]/**SCHEMA_VIEW_CONFIG_DIFF*/,
\t\tviewModelConfigDiff: /**SCHEMA_VIEW_MODEL_CONFIG_DIFF*/[]/**SCHEMA_VIEW_MODEL_CONFIG_DIFF*/,
\t\tmodelConfigDiff: /**SCHEMA_MODEL_CONFIG_DIFF*/[]/**SCHEMA_MODEL_CONFIG_DIFF*/,
\t\thandlers: /**SCHEMA_HANDLERS*/[]/**SCHEMA_HANDLERS*/,
\t\tconverters: /**SCHEMA_CONVERTERS*/{}/**SCHEMA_CONVERTERS*/,
\t\tvalidators: /**SCHEMA_VALIDATORS*/{}/**SCHEMA_VALIDATORS*/
\t};
});
"""


def strip_comments(text: str) -> str:
    """JavaScript comments removed from a JSON section - a commented-out block of elements is valid JS and the designer
    keeps it, json.loads does not; string contents are kept as they are."""
    out, i, n = [], 0, len(text)
    while i < n:
        if text[i] == '"':
            j = i + 1
            while j < n and text[j] != '"':
                j += 2 if text[j] == "\\" else 1
            out.append(text[i:j + 1])
            i = j + 1
        elif text.startswith("//", i):
            j = text.find("\n", i)
            i = n if j < 0 else j
        elif text.startswith("/*", i):
            j = text.find("*/", i + 2)
            i = n if j < 0 else j + 2
        else:
            out.append(text[i])
            i += 1
    return "".join(out)


def object_spans(text: str) -> list[tuple[int, int]]:
    """(start, end) of each top-level `{...}` item of the JSON array text of a section, comments and strings skipped."""
    spans, depth, start, i, n = [], 0, 0, 0, len(text)
    while i < n:
        ch = text[i]
        if ch == '"':
            i += 1
            while i < n and text[i] != '"':
                i += 2 if text[i] == "\\" else 1
        elif text.startswith("//", i):
            i = text.find("\n", i)
            if i < 0:
                break
            continue
        elif text.startswith("/*", i):
            i = text.find("*/", i + 2)
            if i < 0:
                break
            i += 1
        elif ch in "[{":
            if depth == 1 and ch == "{":
                start = i
            depth += 1
        elif ch in "]}":
            depth -= 1
            if depth == 1 and ch == "}":
                spans.append((start, i + 1))
        i += 1
    return spans


class _Section:
    def __init__(self, name: str, inner: str):
        self.name = name
        self.inner = inner
        # JavaScript tolerates comments and a trailing comma in an array or object; json.loads does not
        self.value = json.loads(re.sub(r",(\s*[\]}])", r"\1", strip_comments(inner)))
        self.original = copy.deepcopy(self.value)

    @property
    def changed(self) -> bool:
        return self.value != self.original

    def style(self) -> tuple[str, str] | None:
        """(base indent of the closing bracket, one indent step) of a multi-line section; None when it is one line."""
        lines = self.inner.split("\n")
        if len(lines) < 3:
            return None
        second, last = lines[1], lines[-1]
        base = last[: len(last) - len(last.lstrip())]
        step = second[: len(second) - len(second.lstrip())]
        return base, step[len(base):] or "\t"


class PageSchema(Schema):
    """One Freedom UI page: Schemas/<Page>/<Page>.js edited through its JSON sections."""

    RESOURCE_SUFFIX = "ClientUnit"

    def __init__(self, package: Path, name: str):
        super().__init__(package, name)
        self.culture = "en-US"  # the culture a caption is read in (the index sets the package's primary one)
        self._entity_captions: dict[str, dict[str, str]] = {}
        self.body_path = self.dir / f"{name}.js"
        if not self.body_path.is_file():
            raise FileNotFoundError(f"{self.body_path} is missing: {name} is not a client unit schema")
        self.body, self.body_bom = read_text(self.body_path)
        self.body_newline = newline_of(self.body)
        self.sections: dict[str, _Section] = {}
        for sec in JSON_SECTIONS:
            m = re.search(rf"/\*\*{sec}\*/(.*?)/\*\*{sec}\*/", self.body, re.S)
            if m:
                self.sections[sec] = _Section(sec, m.group(1))
        # A mobile page body is one JSON object with the same keys and no define() wrapper: readable
        # through the same sections, but not written back (its formatting is not reproduced).
        self.mobile = not self.sections and self.body.lstrip().startswith("{")
        if self.mobile:
            data = json.loads(self.body)
            for key, sec in MOBILE_KEYS.items():
                if key in data:
                    self.sections[sec] = _Section(sec, json.dumps(data[key], indent="\t", ensure_ascii=False))

    # metadata.json is kept as it is: the body is where a page lives
    def load_metadata(self, text: str) -> None:
        self._metadata = text

    def render_metadata(self) -> str:
        return self._metadata

    # -- the two body forms ---------------------------------------------------- #

    def section(self, name: str) -> _Section:
        if name not in self.sections:
            raise KeyError(f"{self.name} has no {name} section")
        return self.sections[name]

    @property
    def view_config_diff(self) -> list:
        return self.section("SCHEMA_VIEW_CONFIG_DIFF").value

    @staticmethod
    def _merged_tree(ops: list, key: str) -> dict:
        """Read view of a *Diff array: every merge op whose path starts at `key`, folded into one dict.

        The designer writes `path: ["dataSources"]`, `["dataSources", "PDS", "config"]` or
        `["attributes", "X"]` as it pleases; a reader wants the resulting tree.
        """
        tree: dict = {}
        for op in ops:
            if op.get("operation") != "merge":
                continue
            path = op.get("path") or []
            values = op.get("values") or {}
            if not path:
                # a root merge may carry the whole subtree: {"dataSources": {...}}
                values = values.get(key) if isinstance(values.get(key), dict) else None
                if values is None:
                    continue
            elif path[0] != key:
                continue
            node = tree
            for seg in path[1:]:
                node = node.setdefault(seg, {})
            for k, v in values.items():
                if isinstance(v, dict) and isinstance(node.get(k), dict):
                    node[k] = {**node[k], **v}
                else:
                    node[k] = v
        return tree

    def _part(self, key: str, obj_section: str, diff_section: str, create: bool) -> dict:
        """attributes / dataSources in whichever form the body has; reading never creates anything."""
        if obj_section in self.sections:
            value = self.sections[obj_section].value
            return value.setdefault(key, {}) if create else value.get(key, {})
        ops = self.section(diff_section).value
        return self._merge_values(ops, [key], True) if create else self._merged_tree(ops, key)

    @staticmethod
    def _merge_values(ops: list, path: list, create: bool) -> dict:
        for op in ops:
            if op.get("operation") == "merge" and op.get("path") == path:
                return op.setdefault("values", {}) if create else op.get("values", {})
        if not create:
            return {}
        op = {"operation": "merge", "path": path, "values": {}}
        ops.append(op)
        return op["values"]

    def _added(self, key: str) -> dict:
        """attributes / dataSources for a writer that adds: the object form's dict, or a merge op this run appends to the diff form."""
        obj, diff = {"attributes": ("SCHEMA_VIEW_MODEL_CONFIG", "SCHEMA_VIEW_MODEL_CONFIG_DIFF"),
                     "dataSources": ("SCHEMA_MODEL_CONFIG", "SCHEMA_MODEL_CONFIG_DIFF")}[key]
        return self._part(key, obj, diff, True) if obj in self.sections else self._new_merge(diff, [key])

    def _new_merge(self, section: str, path: list) -> dict:
        """The values of the merge op at `path` that this run appended to `section` (appended now when there is none): the
        operations the body had stay as they are, so the writer touches only what it adds (E4)."""
        sec = self.section(section)
        for op in sec.value[len(sec.original):]:
            if op.get("operation") == "merge" and op.get("path") == path:
                return op.setdefault("values", {})
        op = {"operation": "merge", "path": path, "values": {}}
        sec.value.append(op)
        return op["values"]

    def _pop(self, key: str, obj_section: str, diff_section: str, name: str):
        """Drop `name` from attributes / dataSources wherever the body holds it (every merge op at [key] of the diff form)."""
        if obj_section in self.sections:
            return self.sections[obj_section].value.get(key, {}).pop(name, None)
        found = None
        for op in self.section(diff_section).value:
            if op.get("operation") == "merge" and op.get("path") == [key] and name in (op.get("values") or {}):
                found = op["values"].pop(name)
        return found

    @property
    def attributes(self) -> dict:
        """The view model attributes (a copy-safe read: write through attributes_w())."""
        return self._part("attributes", "SCHEMA_VIEW_MODEL_CONFIG", "SCHEMA_VIEW_MODEL_CONFIG_DIFF", False)

    def _attr_path(self, key) -> str:
        """The `modelConfig.path` of an attribute, '' when it has none or is not a dict (a designer may store a list)."""
        attr = self.attributes.get(key) if isinstance(key, str) else None
        return ((attr.get("modelConfig") or {}).get("path") or "") if isinstance(attr, dict) else ""

    def attributes_w(self) -> dict:
        return self._part("attributes", "SCHEMA_VIEW_MODEL_CONFIG", "SCHEMA_VIEW_MODEL_CONFIG_DIFF", True)

    @property
    def data_sources(self) -> dict:
        return self._part("dataSources", "SCHEMA_MODEL_CONFIG", "SCHEMA_MODEL_CONFIG_DIFF", False)

    def data_sources_w(self) -> dict:
        return self._part("dataSources", "SCHEMA_MODEL_CONFIG", "SCHEMA_MODEL_CONFIG_DIFF", True)

    @property
    def dependencies(self) -> dict:
        """The detail filters: `{<data source>: [{attributePath, relationPath}]}` of the model config, `{}` when there are none."""
        return self._part("dependencies", "SCHEMA_MODEL_CONFIG", "SCHEMA_MODEL_CONFIG_DIFF", False)

    def dependencies_w(self) -> dict:
        if "SCHEMA_MODEL_CONFIG" in self.sections:
            return self._part("dependencies", "SCHEMA_MODEL_CONFIG", "SCHEMA_MODEL_CONFIG_DIFF", True)
        return self._new_merge("SCHEMA_MODEL_CONFIG_DIFF", []).setdefault("dependencies", {})  # the designer's root merge

    @property
    def primary(self) -> str:
        """Name of the primary data source: `primaryDataSourceName`, `Id` attribute's source, page-scoped source,
        else PDS, walking parent and lower layers."""
        return self.main_data_source()

    def main_data_source(self, env=None) -> str:
        """The data source the primary record binds to, read from this page, its parent chain, or its lower layers."""
        local = self._local_primary()
        if local:
            return local
        for page in self._model_parents():
            if primary := page._local_primary():
                return primary
        _, folded_attrs, folded_sources, _, _, folded_primary = self._folded_layers(env, include_self=False)
        return folded_primary or self._primary_from_parts(None, folded_attrs, folded_sources) or "PDS"

    @staticmethod
    def _named_primary(sections: dict) -> str | None:
        if "SCHEMA_MODEL_CONFIG" in sections:
            val = sections["SCHEMA_MODEL_CONFIG"]
            return val.get("primaryDataSourceName") if isinstance(val, dict) else None
        ops = sections.get("SCHEMA_MODEL_CONFIG_DIFF")
        if not isinstance(ops, list):
            return None
        for op in ops:
            if op.get("operation") != "merge":
                continue
            path = op.get("path") or []
            values = op.get("values")
            if not path and isinstance(values, dict) and "primaryDataSourceName" in values:
                return values["primaryDataSourceName"]
            if path == ["primaryDataSourceName"] and isinstance(values, str):
                return values
        return None

    @staticmethod
    def _primary_from_parts(named: str | None, attrs: dict, sources: dict) -> str | None:
        if named:
            return named
        id_attr = attrs.get("Id") if isinstance(attrs, dict) else None
        id_path = ((id_attr.get("modelConfig") or {}).get("path") or "") if isinstance(id_attr, dict) else ""
        if "." in id_path and id_path.endswith(".Id"):
            return id_path.split(".", 1)[0]
        if isinstance(sources, dict):
            page_scoped = [k for k, v in sources.items() if isinstance(v, dict) and v.get("scope") == "page"]
            if page_scoped:
                return "PDS" if "PDS" in page_scoped else page_scoped[0]
            if "PDS" in sources:
                return "PDS"
            non_view = [k for k, v in sources.items()
                        if isinstance(v, dict) and v.get("type") == "crt.EntityDataSource" and v.get("scope") != "viewElement"]
            if non_view:
                return non_view[0]
        return None

    def _local_primary(self) -> str | None:
        raw_secs = {k: s.value for k, s in self.sections.items()}
        return self._primary_from_parts(self._named_primary(raw_secs), self.attributes, self.data_sources)

    def _id_attribute_for(self, main_ds: str, folded_attrs: dict | None = None) -> str:
        """Attribute name bound to `<main_ds>.Id` (default `Id`)."""
        target = f"{main_ds}.Id"
        for attrs in (self.attributes, folded_attrs or {}):
            if isinstance(attrs, dict):
                if ((attrs.get("Id") or {}).get("modelConfig") or {}).get("path") == target if isinstance(attrs.get("Id"), dict) else False:
                    return "Id"
                for k, v in attrs.items():
                    if isinstance(v, dict) and ((v.get("modelConfig") or {}).get("path") == target):
                        return k
        return "Id"

    def _folded_layers(self, env=None, up_to: str | None = None, include_self: bool = True) -> tuple[dict, dict, dict, str | None, list[dict], str | None]:
        """Fold viewConfigDiff, attributes and dataSources across the page's layers (workspace + optional site `env`).
        Returns `(folded_view, folded_attrs, folded_sources, base_parent, all_ops, primary_ds)`."""
        from ..describe.body import copies, read
        from ..describe.merge import layers_in_order
        from ..records import quote
        from .fold import _PARENT_SQL, _deep, _parse_freedom_body, fold

        layers = layers_in_order(self.package.parent, self.name, env, MANAGER)
        site_ids = {r["package"]: r["id"] for r in copies(env, self.name)} if env is not None else {}
        if up_to is not None:
            names = [x.package for x in layers]
            if up_to in names:
                layers = layers[:names.index(up_to) + 1]
            else:
                direct = self.package.parent / up_to / "Schemas" / self.name
                if (direct / f"{self.name}.js").is_file():
                    from ..describe.merge import Layer
                    layers = [Layer(up_to, direct, False)]
                elif up_to in site_ids:
                    from ..describe.merge import Layer
                    layers = [Layer(up_to, None, False)]
                else:
                    avail = ", ".join(names) or "none"
                    raise KeyError(f"layer {up_to} of {self.name} not found (layers: {avail})"
                                   + ("" if env is not None else " - pass -e/--env to read from the site"))
        all_ops: list[dict] = []
        attrs: dict = {}
        sources: dict = {}
        base_parent: str | None = None
        named_primary: str | None = None
        seen_self = False
        for x in layers:
            if x.package == self.package.name:
                seen_self = True
                if not include_self:
                    continue
                if not x.replacing and base_parent is None:
                    base_parent = (self.descriptor.data.get("Parent") or {}).get("Name")
                all_ops.extend(self.view_config_diff)
                _deep(attrs, self.attributes)
                _deep(sources, self.data_sources)
                named_primary = self._named_primary({k: s.value for k, s in self.sections.items()}) or named_primary
            elif x.folder is not None and (x.folder / f"{self.name}.js").is_file():
                pg = PageSchema(x.folder.parent.parent, self.name)
                if not x.replacing and base_parent is None:
                    base_parent = (pg.descriptor.data.get("Parent") or {}).get("Name")
                all_ops.extend(pg.view_config_diff)
                _deep(attrs, pg.attributes)
                _deep(sources, pg.data_sources)
                named_primary = self._named_primary({k: s.value for k, s in pg.sections.items()}) or named_primary
            elif x.package in site_ids:
                body = read(env, site_ids[x.package])
                if body.strip():
                    ops, la, ls = _parse_freedom_body(body)
                    all_ops.extend(ops)
                    _deep(attrs, la)
                    _deep(sources, ls)
                    m_mc = re.search(r"/\*\*SCHEMA_MODEL_CONFIG(_DIFF)?\*/(.*?)/\*\*SCHEMA_MODEL_CONFIG\1\*/", body, re.S)
                    if m_mc:
                        sec_name = "SCHEMA_MODEL_CONFIG" + (m_mc.group(1) or "")
                        sec_val = json.loads(re.sub(r",(\s*[\]}])", r"\1", strip_comments(m_mc.group(2))))
                        named_primary = self._named_primary({sec_name: sec_val}) or named_primary
        if include_self and not seen_self and up_to is None:
            if not self.replacing and base_parent is None:
                base_parent = (self.descriptor.data.get("Parent") or {}).get("Name")
            all_ops.extend(self.view_config_diff)
            _deep(attrs, self.attributes)
            _deep(sources, self.data_sources)
            named_primary = self._named_primary({k: s.value for k, s in self.sections.items()}) or named_primary
        if base_parent is None and not self.replacing:
            base_parent = (self.descriptor.data.get("Parent") or {}).get("Name")
        if base_parent is None and env is not None:
            rows = env.sql(_PARENT_SQL.format(name=quote(self.name)))
            base_parent = rows[0].get("parent") if rows else None
        primary_ds = self._primary_from_parts(named_primary, attrs, sources)
        return fold(all_ops), attrs, sources, base_parent, all_ops, primary_ds

    def default_tab(self, env=None) -> str:
        """First tab container found in the folded page (template tabs + folded `crt.TabContainer`), else a stop naming the containers."""
        from .catalog import TEMPLATE_ELEMENTS

        folded, _, _, base_parent, all_ops, _ = self._folded_layers(env)
        toggle_panels = {"CardToggleTabPanel"} if base_parent == "PageWithTabsFreedomTemplate" else set()
        for code, el in folded.items():
            if el.get("removed"):
                continue
            vals = el.get("values") or {}
            if vals.get("type") == "crt.TabPanel" and vals.get("mode") == "toggle":
                toggle_panels.add(code)
            if vals.get("type") == "crt.ButtonToggleGroup" and vals.get("for"):
                toggle_panels.add(vals["for"])
        tabs: list[str] = []
        for entry in TEMPLATE_ELEMENTS.get(base_parent or "", []):
            if entry.get("type") == "Tab" and not (folded.get(entry["code"]) or {}).get("removed"):
                tabs.append(entry["code"])
        for code, el in folded.items():
            if el.get("removed") or code in tabs:
                continue
            if (el.get("values") or {}).get("type") == "crt.TabContainer" and el.get("parent") not in toggle_panels:
                tabs.append(code)
        if tabs:
            return tabs[0]
        containers: list[str] = []
        for code, el in folded.items():
            if not el.get("removed") and (el.get("values") or {}).get("type") in CONTAINER_TYPES and code not in containers:
                containers.append(code)
        for op in all_ops:
            par = op.get("parentName")
            if par and not (folded.get(par) or {}).get("removed") and par not in containers:
                containers.append(par)
        raise KeyError(f"{self.name} has no tab container; pass --tab <Container> (containers: {', '.join(containers) or 'none'})")

    def _model_parents(self) -> Iterator[PageSchema]:
        """Yield local client schemas along the descriptor's parent UID chain."""
        page = self
        seen = {self.descriptor.data["UId"].lower()}
        while uid := ((page.descriptor.data.get("Parent") or {}).get("UId") or "").lower():
            if uid in seen:
                break
            seen.add(uid)
            hit = next((s for s in self.workspace.find(uid, MANAGER) if s["uid"] == uid), None)
            if hit is None or not (hit["dir"] / f"{hit['name']}.js").is_file():
                break
            page = PageSchema(hit["dir"].parent.parent, hit["name"])
            yield page

    @property
    def replacing(self) -> str | None:
        """The replaced page's name when this is a replacing copy (descriptor ExtendParent), else None."""
        d = self.descriptor.data
        return (d.get("Parent") or {}).get("Name") if d.get("ExtendParent") else None

    @property
    def entity(self) -> str | None:
        """The object of the page's primary data source."""
        primary = self.primary
        entity = ((self.data_sources.get(primary) or {}).get("config") or {}).get("entitySchemaName")
        if entity:
            return entity
        return next((entity for page in self._model_parents()
                     if (entity := ((page.data_sources.get(primary) or {}).get("config") or {}).get("entitySchemaName"))), None)

    # -- reading ---------------------------------------------------------------- #

    RAW_SECTIONS = ("SCHEMA_DEPS", "SCHEMA_ARGS", "SCHEMA_VIEW_CONFIG_DIFF", "SCHEMA_VIEW_MODEL_CONFIG",
                    "SCHEMA_VIEW_MODEL_CONFIG_DIFF", "SCHEMA_MODEL_CONFIG", "SCHEMA_MODEL_CONFIG_DIFF",
                    "SCHEMA_HANDLERS", "SCHEMA_CONVERTERS", "SCHEMA_VALIDATORS")

    def raw_sections(self) -> dict[str, str]:
        """Every marker section's text, JSON or JavaScript alike, in the order the body has them."""
        out = {}
        for sec in self.RAW_SECTIONS:
            m = re.search(rf"/\*\*{sec}\*/(.*?)/\*\*{sec}\*/", self.body, re.S)
            if m:
                out[sec] = m.group(1)
        return out

    def handlers(self) -> list[tuple[str, str]]:
        """(request name, source) of each handler: the top-level objects of the handlers array, split by brace matching."""
        text = self.raw_sections().get("SCHEMA_HANDLERS", "")
        items, depth, start, in_str, quote, i = [], 0, None, False, "", 0
        while i < len(text):
            ch = text[i]
            if in_str:
                if ch == "\\":
                    i += 1
                elif ch == quote:
                    in_str = False
            elif text.startswith("//", i):  # a comment may hold an apostrophe or a brace; skip it whole
                i = text.find("\n", i)
                if i < 0:
                    break
            elif text.startswith("/*", i):
                i = text.find("*/", i + 2)
                if i < 0:
                    break
                i += 1
            elif ch in "\"'`":
                in_str, quote = True, ch
            elif ch == "{":
                if depth == 0:
                    start = i
                depth += 1
            elif ch == "}":
                depth -= 1
                if depth == 0 and start is not None:
                    items.append(text[start:i + 1])
                    start = None
            i += 1
        out = []
        for src in items:
            m = re.search(r"request\s*:\s*[\"']([^\"']+)[\"']", src)
            out.append((m.group(1) if m else f"handler#{len(out) + 1}", src.strip()))
        return out

    def elements(self) -> list[dict]:
        return [op for op in self.view_config_diff if op.get("name")]

    def element(self, name: str) -> dict:
        for op in self.elements():
            if op["name"] == name:
                return op
        raise KeyError(f"{self.name} has no element {name}")

    def has(self, name: str) -> bool:
        return any(op["name"] == name for op in self.elements())

    def _siblings(self, parent: str) -> list[dict]:
        return [op for op in self.elements() if op.get("parentName") == parent]

    def _next_row(self, parent: str) -> int:
        rows = [op["values"]["layoutConfig"].get("row", 0) for op in self._siblings(parent)
                if isinstance(op.get("values", {}).get("layoutConfig"), dict)]
        return max(rows, default=0) + 1

    def column_type(self, column: str) -> tuple[str, str | None]:
        if not self.entity:
            raise KeyError(f"{self.name} has no PDS data source, so its columns are unknown")
        columns = self.workspace.columns(self.entity)
        if column not in columns:
            raise KeyError(f"{self.entity} has no column {column}; it has: {', '.join(sorted(columns))}")
        return columns[column]

    # -- writing ---------------------------------------------------------------- #

    def add_field(self, column: str, parent: str = DEFAULT_FIELD_PARENT, row: int | None = None,
                  col: int = 1, span: int = 1) -> dict:
        """A bound field of the primary object: the viewConfigDiff insert and the PDS attribute."""
        if self.has(column):
            raise KeyError(f"{self.name} already has an element {column}")
        kind, _ = self.column_type(column)
        if kind not in CONTROL_OF:
            raise ValueError(f"no Freedom UI control for a {kind} column ({column})")
        control, extra = CONTROL_OF[kind]
        op = {
            "operation": "insert",
            "name": column,
            "values": {
                "layoutConfig": {"column": col, "row": row or self._next_row(parent), "colSpan": span, "rowSpan": 1},
                "type": control,
                "label": f"$Resources.Strings.{column}",
                "control": f"${column}",
                "labelPosition": "auto",
                **extra,
            },
            "parentName": parent,
            "propertyName": "items",
            "index": len(self._siblings(parent)),
        }
        self.view_config_diff.append(op)
        self._added("attributes")[column] = {"modelConfig": {"path": f"{self.primary}.{column}"}}
        return op

    def add_grid(self, name: str, entity: str, columns: list[str], parent: str = DEFAULT_GRID_PARENT,
                 rows: int = 6, editable: bool = False, master: str | None = None, add_button: bool = False,
                 entity_page: str | None = None, literal_captions: bool = False, panel: str | None = None,
                 before: str | None = None, env=None) -> dict:
        """A list of another object's records: the grid, its collection attribute and its data source.
        `master` (a lookup column of `entity` to this page's record) writes the designer's detail filter; `add_button` a New button
        above the grid; captions are resource strings (`#ResourceString(<Grid>DS_<Col>)#`) unless `literal_captions`.
        `panel` (its title) puts the grid in the designer's detail: an expansion panel with a tools row (`add_button`, refresh)
        and a list container (see _panel). `before` places the grid (or its panel) at that element's index in its parent - an
        element of this body, else of the replaced page (the workspace's copies, else the site's through `env`)."""
        if self.has(name):
            raise KeyError(f"{self.name} already has an element {name}")
        known = self.workspace.columns(entity)
        missing = [c for c in columns + ([master] if master else []) if c not in known]
        if missing:
            raise KeyError(f"{entity} has no column {', '.join(missing)}")
        ds = f"{name}DS"
        captions = self._captions_of(entity)
        index = None
        if before:
            parent, index = self._place_of(before, env)
        row = self._next_row(parent)
        if add_button and not panel:
            self.view_config_diff.append(self._add_button(f"{name}AddButton", entity, entity_page, master, parent, row))
            row += 1
        if not literal_captions:
            for c in columns:
                self.ensure_resource_string(f"{ds}_{c}", captions.get(c, c))
        op = {
            "operation": "insert",
            "name": name,
            "values": {
                "type": "crt.DataGrid",
                "columns": [{"id": new_uid(), "code": f"{ds}_{c}", "caption": captions.get(c, c) if literal_captions else f"#ResourceString({ds}_{c})#",
                             "dataValueType": DVT_CODE.get(known[c][0], 1), "width": 200} for c in columns],
                "items": f"${name}",
                "primaryColumnName": f"{ds}_Id",
                "layoutConfig": {"column": 1, "row": row, "colSpan": 2, "rowSpan": rows},
                "features": {"editable": {"enable": editable}, "rows": {"selection": {"enable": True, "multiple": True}}},
                "visible": True,
            },
            "parentName": parent,
            "propertyName": "items",
            "index": len(self._siblings(parent)) if index is None else index,
        }
        if panel:
            self._panel(op, panel, entity, entity_page, master, add_button, editable, known, parent, row, index)
        self.view_config_diff.append(op)
        self._added("attributes")[name] = {
            "isCollection": True,
            "modelConfig": {"path": ds, "sortingConfig": {"default": [{"columnName": columns[0], "direction": "asc"}]}},
            "viewModelConfig": {"attributes": {**{f"{ds}_{c}": {"modelConfig": {"path": f"{ds}.{c}"}} for c in columns},
                                               f"{ds}_Id": {"modelConfig": {"path": f"{ds}.Id"}}}},
        }
        self._added("dataSources")[ds] = {
            "type": "crt.EntityDataSource",
            "scope": "viewElement",
            "config": {"entitySchemaName": entity, "attributes": {c: {"path": c} for c in columns}},
        }
        if master:
            self.dependencies_w().setdefault(ds, []).append({"attributePath": master, "relationPath": f"{self.main_data_source(env)}.Id"})
        return op

    def add_detail(self, name: str, entity: str, columns: list[str], master: str, tab: str | None = None,
                   before: str | None = None, editable: bool = False, add_button: bool = False,
                   captions: dict[str, str] | str | None = None, rows: int = 6, entity_page: str | None = None,
                   env=None) -> dict:
        """The Freedom designer's detail (S62-T05, matching the 8.2.3 export): an `ExpansionPanel` with its title resource,
        a toolbar (refresh; add button optional), a `crt.DataGrid` with `editable.itemsCreation`, a `viewElement` data source
        with its dependency on the page's main data source (`<MainDS>.Id`), and collection attribute paths."""
        if self.has(name):
            raise KeyError(f"{self.name} already has an element {name}")
        known = self.workspace.columns(entity)
        missing = [c for c in columns + ([master] if master else []) if c not in known]
        if missing:
            raise KeyError(f"{entity} has no column {', '.join(missing)}")
        folded_view, folded_attrs, _, _, _, _ = self._folded_layers(env)
        index = None
        if before:
            parent, index = self._place_of(before, env)
            if tab and tab != parent:
                raise ValueError(f"--before {before} is in {parent}, not {tab}")
        elif tab:
            parent = tab
        else:
            parent = self.default_tab(env)
        main_ds = self.main_data_source(env)
        id_attr = self._id_attribute_for(main_ds, folded_attrs)
        p = name[:-4] if name.endswith("List") and len(name) > 4 else name
        ds = f"{name}DS"

        def put(el_name: str, values: dict, parent_: str, prop: str, at: int) -> dict:
            if self.has(el_name):
                raise KeyError(f"{self.name} already has an element {el_name}")
            op = {"operation": "insert", "name": el_name, "values": values, "parentName": parent_, "propertyName": prop, "index": at}
            self.view_config_diff.append(op)
            return op

        # Title resource string in every requested culture (default: entity caption, else detail name)
        title_key = f"{p}ExpansionPanel_title"
        if isinstance(captions, dict) and captions:
            first_c, first_t = next(iter(captions.items()))
            self.ensure_resource_string(title_key, first_t, first_c)
            for c, t in captions.items():
                self.resources.set(f"LocalizableStrings.{title_key}.Value", t, [c])
        else:
            title_text = captions if isinstance(captions, str) and captions else self._entity_caption(entity) or name
            self.ensure_resource_string(title_key, title_text)

        parent_type = ((folded_view.get(parent) or {}).get("values") or {}).get("type")
        is_grid_parent = parent_type == "crt.GridContainer" or parent == "GeneralInfoTabContainer"
        panel_layout = {"column": 1, "row": self._next_row(parent), "colSpan": 1, "rowSpan": 1} if is_grid_parent else {}
        panel_op = put(
            f"{p}ExpansionPanel",
            {
                "layoutConfig": panel_layout,
                "type": "crt.ExpansionPanel",
                "tools": [],
                "items": [],
                "title": f"#ResourceString({title_key})#",
                "toggleType": "default",
                "togglePosition": "before",
                "expanded": True,
                "labelColor": "auto",
                "fullWidthHeader": False,
                "titleWidth": 20,
                "padding": {"top": "small", "bottom": "small", "left": "none", "right": "none"},
                "fitContent": True,
                "visible": True,
                "alignItems": "stretch",
            },
            parent, "items", len(self._siblings(parent)) if index is None else index,
        )
        put(
            f"{p}ToolsContainer",
            {
                "type": "crt.GridContainer",
                "rows": "minmax(max-content, 24px)",
                "columns": ["minmax(32px, 1fr)"],
                "gap": {"columnGap": "large", "rowGap": 0},
                "styles": {"overflow-x": "hidden"},
                "items": [],
            },
            f"{p}ExpansionPanel", "tools", 0,
        )
        put(
            f"{p}ToolsFlexContainer",
            {
                "type": "crt.FlexContainer",
                "direction": "row",
                "gap": "none",
                "alignItems": "center",
                "items": [],
                "layoutConfig": {"colSpan": 1, "column": 1, "row": 1, "rowSpan": 1},
            },
            f"{p}ToolsContainer", "items", 0,
        )
        tool_idx = 0
        if add_button:
            add_key = f"{p}AddButton_caption"
            self.ensure_resource_string(add_key, "New")
            params: dict = {"entityName": entity}
            if entity_page:
                params["entityPageName"] = entity_page
            if master:
                params["defaultValues"] = [{"attributeName": master, "value": f"${id_attr}"}]
            put(
                f"{p}AddButton",
                {
                    "type": "crt.Button",
                    "caption": f"#ResourceString({add_key})#",
                    "icon": "add-button-icon",
                    "iconPosition": "only-icon",
                    "color": "default",
                    "size": "medium",
                    "clicked": {"request": "crt.CreateRecordRequest", "params": params},
                },
                f"{p}ToolsFlexContainer", "items", tool_idx,
            )
            tool_idx += 1
        refresh_key = f"{p}RefreshButton_caption"
        self.ensure_resource_string(refresh_key, "Refresh")
        put(
            f"{p}RefreshButton",
            {
                "type": "crt.Button",
                "caption": f"#ResourceString({refresh_key})#",
                "icon": "reload-icon",
                "iconPosition": "only-icon",
                "color": "default",
                "size": "medium",
                "clicked": {"request": "crt.LoadDataRequest", "params": {"config": {"loadType": "reload"}, "dataSourceName": ds}},
            },
            f"{p}ToolsFlexContainer", "items", tool_idx,
        )
        put(
            f"{p}ListContainer",
            {
                "type": "crt.GridContainer",
                "rows": "minmax(max-content, 32px)",
                "columns": ["minmax(32px, 1fr)", "minmax(32px, 1fr)"],
                "gap": {"columnGap": "large", "rowGap": 0},
                "styles": {"overflow-x": "hidden"},
                "items": [],
            },
            f"{p}ExpansionPanel", "items", 0,
        )
        editable_cfg = {"enable": True, "itemsCreation": True, "floatingEditPanel": True} if editable else {"enable": False, "itemsCreation": False}
        grid_cols = [
            {
                "id": new_uid(),
                "code": f"{ds}_{c}",
                "caption": f"#ResourceString({ds}_{c})#",
                "dataValueType": DESIGNER_DVT_CODE.get(known[c][0], 1),
                **({"referenceSchemaName": known[c][1]} if known[c][1] else {}),
            }
            for c in columns
        ]
        put(
            name,
            {
                "type": "crt.DataGrid",
                "layoutConfig": {"colSpan": 2, "column": 1, "row": 1, "rowSpan": rows},
                "features": {
                    "rows": {"selection": {"enable": True, "multiple": True}},
                    "editable": editable_cfg,
                },
                "items": f"${name}",
                "primaryColumnName": f"{ds}_Id",
                "columns": grid_cols,
                "placeholder": False,
                "visible": True,
                "fitContent": True,
            },
            f"{p}ListContainer", "items", 0,
        )
        self._added("attributes")[name] = {
            "isCollection": True,
            "modelConfig": {"path": ds},
            "viewModelConfig": {
                "attributes": {
                    **{f"{ds}_{c}": {"modelConfig": {"path": f"{ds}.{c}"}} for c in columns},
                    f"{ds}_Id": {"modelConfig": {"path": f"{ds}.Id"}},
                }
            },
        }
        self._added("dataSources")[ds] = {
            "type": "crt.EntityDataSource",
            "scope": "viewElement",
            "config": {"entitySchemaName": entity, "attributes": {c: {"path": c} for c in columns}},
        }
        if master:
            self.dependencies_w().setdefault(ds, []).append({"attributePath": master, "relationPath": f"{main_ds}.Id"})
        return panel_op

    def extend_grid(self, grid: str, columns: list[str], from_layer: str | None = None, env=None) -> dict:
        """Add column(s) to a grid defined by a lower layer (S62-T05): writes the `merge` of the re-declared `columns` array,
        the `viewModelConfig.attributes` paths, and the `dataSources.<DS>.config.attributes` paths."""
        folded_view, folded_attrs, folded_sources, _, _, _ = self._folded_layers(env, up_to=from_layer, include_self=from_layer is None)
        el = folded_view.get(grid)
        if not el or el.get("removed"):
            raise KeyError(f"grid {grid} not found in lower layers of {self.name}"
                           + ("" if env is not None else " - pass -e/--env or --from-layer"))
        values = el.get("values") or {}
        base_cols = copy.deepcopy(values.get("columns") or [])
        items_ref = values.get("items", "")
        attr_name = items_ref[1:] if isinstance(items_ref, str) and items_ref.startswith("$") else grid
        ds = ((folded_attrs.get(attr_name) or {}).get("modelConfig") or {}).get("path") or f"{grid}DS"
        entity = ((folded_sources.get(ds) or {}).get("config") or {}).get("entitySchemaName")
        known = self.workspace.columns(entity) if entity and self.workspace.find(entity, "EntitySchemaManager") else {}
        if known:
            missing = [c for c in columns if c not in known]
            if missing:
                raise KeyError(f"{entity} has no column {', '.join(missing)}")
        existing_codes = {c.get("code") for c in base_cols if isinstance(c, dict)}
        existing_paths = {c.get("path") for c in base_cols if isinstance(c, dict) and c.get("path")}
        for c in columns:
            if f"{ds}_{c}" in existing_codes or c in existing_paths:
                raise ValueError(f"{grid} already has column {c}")
        new_cols = [
            {
                "id": new_uid(),
                "code": f"{ds}_{c}",
                "caption": f"#ResourceString({ds}_{c})#",
                "dataValueType": DESIGNER_DVT_CODE.get(known[c][0], 1) if c in known else 1,
                **({"referenceSchemaName": known[c][1]} if c in known and known[c][1] else {}),
            }
            for c in columns
        ]
        merged_cols = base_cols + new_cols
        existing_merge = next((op for op in self.view_config_diff if op.get("operation") == "merge" and op.get("name") == grid), None)
        if existing_merge is not None:
            existing_merge.setdefault("values", {})["columns"] = merged_cols
            view_op = existing_merge
        else:
            view_op = {"operation": "merge", "name": grid, "values": {"columns": merged_cols}}
            self.view_config_diff.append(view_op)
        if "SCHEMA_VIEW_MODEL_CONFIG" in self.sections:
            vm_attrs = self.attributes_w().setdefault(attr_name, {}).setdefault("viewModelConfig", {}).setdefault("attributes", {})
        else:
            vm_attrs = self._new_merge("SCHEMA_VIEW_MODEL_CONFIG_DIFF", ["attributes", attr_name, "viewModelConfig", "attributes"])
        for c in columns:
            vm_attrs[f"{ds}_{c}"] = {"modelConfig": {"path": f"{ds}.{c}"}}
        if "SCHEMA_MODEL_CONFIG" in self.sections:
            ds_attrs = self.data_sources_w().setdefault(ds, {}).setdefault("config", {}).setdefault("attributes", {})
        else:
            ds_attrs = self._new_merge("SCHEMA_MODEL_CONFIG_DIFF", ["dataSources", ds, "config", "attributes"])
        for c in columns:
            ds_attrs[c] = {"path": c}
        return view_op

    def _entity_caption(self, entity: str) -> str | None:
        for hit in self.workspace.find(entity, "EntitySchemaManager"):
            try:
                cap = Resources(hit["dir"].parent.parent / "Resources" / f"{entity}.Entity").get("Caption", self.culture)
                if cap:
                    return cap
            except OSError:
                continue
        return None

    def _panel(self, grid: dict, title: str, entity: str, entity_page: str | None, master: str | None, add_button: bool,
               editable: bool, known: dict, parent: str, row: int, index: int | None) -> None:
        """The designer's detail around `grid` (the shape of a designer-made detail of a base page on 8.3.2): `<P>ExpansionPanel`
        (title a resource string) whose tools hold `<P>ToolsContainer` > `<P>ToolsFlexContainer` > `<P>AddButton` (unless not
        `add_button`) and `<P>RefreshButton`, whose items hold `<P>ListContainer` > the grid; <P> is the grid name less a `List`
        suffix. The panel ops go into the diff here; the grid op (appended by the caller) is moved into the list container."""
        p = grid["name"][:-4] if grid["name"].endswith("List") and len(grid["name"]) > 4 else grid["name"]
        ds = grid["name"] + "DS"
        no_pad = {"top": "none", "right": "none", "bottom": "none", "left": "none"}

        def put(name: str, values: dict, parent_: str, prop: str, at: int) -> None:
            if self.has(name):
                raise KeyError(f"{self.name} already has an element {name}")
            self.view_config_diff.append({"operation": "insert", "name": name, "values": values, "parentName": parent_, "propertyName": prop, "index": at})

        def button(key: str, text: str, icon: str, clicked: dict) -> dict:
            self.ensure_resource_string(key, text)
            return {"type": "crt.Button", "caption": f"#ResourceString({key})#", "icon": icon, "iconPosition": "only-icon", "color": "default",
                    "size": "medium", "clicked": clicked, "visible": True, "clickMode": "default"}
        self.ensure_resource_string(f"{p}ExpansionPanel_title", title)
        put(f"{p}ExpansionPanel", {"layoutConfig": {"column": 1, "row": row, "colSpan": 2, "rowSpan": 1}, "type": "crt.ExpansionPanel", "tools": [],
                                    "items": [], "title": f"#ResourceString({p}ExpansionPanel_title)#", "toggleType": "default",
                                    "togglePosition": "before", "expanded": True, "labelColor": "#0D2E4E", "fullWidthHeader": False,
                                    "titleWidth": 20, "visible": True, "padding": {"top": "small", "bottom": "small", "left": "none", "right": "none"}},
            parent, "items", len(self._siblings(parent)) if index is None else index)
        put(f"{p}ToolsContainer", {"type": "crt.GridContainer", "rows": "minmax(max-content, 24px)", "columns": ["minmax(32px, 1fr)"],
                                    "gap": {"columnGap": "large", "rowGap": 0}, "styles": {"overflow-x": "hidden"}, "items": []},
            f"{p}ExpansionPanel", "tools", 0)
        put(f"{p}ToolsFlexContainer", {"type": "crt.FlexContainer", "direction": "row", "gap": "none", "items": [],
                                        "layoutConfig": {"colSpan": 1, "column": 1, "row": 1, "rowSpan": 1}, "visible": True, "color": "transparent",
                                        "borderRadius": "none", "padding": no_pad, "justifyContent": "start", "alignItems": "center", "wrap": "wrap"},
            f"{p}ToolsContainer", "items", 0)
        tools = 0
        if add_button:
            params = {"entityName": entity, **({"entityPageName": entity_page} if entity_page else {}),
                      **({"defaultValues": [{"attributeName": master, "value": "$Id"}]} if master else {})}
            put(f"{p}AddButton", button(f"{p}AddButton_caption", "Add", "add-button-icon", {"request": "crt.CreateRecordRequest", "params": params}),
                f"{p}ToolsFlexContainer", "items", tools)
            tools += 1
        put(f"{p}RefreshButton", button(f"{p}RefreshButton_caption", "Refresh", "reload-button-icon",
                                        {"request": "crt.LoadDataRequest", "params": {"config": {"loadType": "reload"}, "dataSourceName": ds}}),
            f"{p}ToolsFlexContainer", "items", tools)
        put(f"{p}ListContainer", {"type": "crt.GridContainer", "rows": "minmax( 32px, 32px)", "columns": ["minmax(32px, 1fr)", "minmax(32px, 1fr)"],
                                   "gap": {"columnGap": "large", "rowGap": 0}, "styles": {"overflow-x": "hidden"}, "items": []},
            f"{p}ExpansionPanel", "items", 0)
        v = grid["values"]
        for c in v["columns"]:  # the designer's column: its path, a lookup's reference object
            col = c["code"][len(ds) + 1:]
            c["path"] = col
            if known[col][1]:
                c["referenceSchemaName"] = known[col][1]
        v["layoutConfig"] = {"colSpan": 2, "column": 1, "row": 1, "rowSpan": v["layoutConfig"]["rowSpan"]}
        v["features"] = {"editable": {"enable": editable, "itemsCreation": False}}
        v["fitContent"] = True
        grid.update(parentName=f"{p}ListContainer", index=0)

    def _place_of(self, element: str, env=None) -> tuple[str, int]:
        """(parentName, index) of `element`: its insert in this body, else in the replaced page's copies - the workspace's,
        else the site's (`env`); one place or a refusal that lists them."""
        own = next((op for op in self.view_config_diff if op.get("name") == element and op.get("operation") in ("insert", "move")), None)
        if own:
            return own["parentName"], own.get("index", 0)
        base = self.replacing or (self.descriptor.data.get("Parent") or {}).get("Name") or ""
        bodies = {s["dir"].parent.parent.name: read_text(s["dir"] / f"{base}.js")[0] for s in self.workspace.find(base, MANAGER)
                  if s["dir"].parent.parent != self.package and (s["dir"] / f"{base}.js").is_file()}
        if not bodies and env is not None:
            from ..describe.body import copies, read
            bodies = {r["package"]: read(env, r["id"]) for r in copies(env, base) if r["package"] != self.package.name}
        # shortcut: a move in an upper layer is not ordered against the insert - two places are refused, not resolved
        places = {(op["parentName"], op.get("index", 0), pkg) for pkg, text in bodies.items() for op in self._ops_of(text)
                  if op.get("name") == element and op.get("operation") in ("insert", "move")}
        if len({p[:2] for p in places}) != 1:
            where = "; ".join(f"{pkg}: {par}[{i}]" for par, i, pkg in sorted(places)) or \
                ("no copy read" if not bodies else f"{len(bodies)} copies read")
            raise KeyError(f"cannot place before {element}: {'no insert of it' if not places else 'several places'} in {base or 'this page'} "
                           f"({where})" + ("" if bodies else " - pass --env to read the replaced page from the site"))
        par, i, _ = next(iter(places))
        return par, i

    @staticmethod
    def _ops_of(body: str) -> list:
        m = re.search(r"/\*\*SCHEMA_VIEW_CONFIG_DIFF\*/(.*?)/\*\*SCHEMA_VIEW_CONFIG_DIFF\*/", body, re.S)
        return _Section("SCHEMA_VIEW_CONFIG_DIFF", m.group(1)).value if m else []

    def grid_caption(self, grid: str, column: str, values: dict[str, str]) -> str:
        """A grid column's caption as a page string: `#ResourceString(<code>)#` in the column, its B2 entry and the text in each
        culture of `values` ({culture: text}); `column` is the column's code, path or the part after `<DS>_`. Returns the key."""
        cols = (self.element(grid).get("values") or {}).get("columns") or []
        col = next((c for c in cols if column in (c.get("code"), c.get("path")) or str(c.get("code", "")).endswith("_" + column)), None)
        if col is None:
            raise KeyError(f"{grid} has no column {column}; it has: {', '.join(str(c.get('code')) for c in cols)}")
        if not values:
            raise ValueError("give culture=text, e.g. en-US=\"Amount\"")
        key = col["code"]
        culture, text = next(iter(values.items()))
        self.ensure_resource_string(key, text, culture)
        for culture, text in values.items():
            self.resources.set(f"LocalizableStrings.{key}.Value", text, [culture])
        col["caption"] = f"#ResourceString({key})#"
        return key

    def _add_button(self, name: str, entity: str, entity_page: str | None, master: str | None, parent: str, row: int) -> dict:
        """The designer's New button of a detail: creates a record of `entity`, the master column set to this record's Id."""
        key = f"{name}_Caption"
        self.ensure_resource_string(key, "New")
        params = {"entityName": entity, "entityPageName": entity_page or f"{entity}_FormPage"}
        if master:
            params["defaultValues"] = [{"attributeName": master, "value": "$Id"}]
        return {
            "operation": "insert",
            "name": name,
            "values": {
                "type": "crt.Button",
                "caption": f"#ResourceString({key})#",
                "icon": "add-button-icon",
                "color": "default",
                "clickMode": "default",
                "layoutConfig": {"column": 1, "row": row, "colSpan": 1, "rowSpan": 1},
                "clicked": {"request": "crt.CreateRecordRequest", "params": params},
            },
            "parentName": parent,
            "propertyName": "items",
            "index": len(self._siblings(parent)),
        }

    # -- resource strings as element values (#ResourceString(Key)#) ---------------- #

    RESOURCE_REF = re.compile(r"#ResourceString\(([A-Za-z_][\w.]*)\)#")

    def own_string_keys(self) -> set[str]:
        """The `A2` names of the `+ MetaData.Schema.B2 {...}` entries this page adds (strings it owns; inherited ones are `=` lines)."""
        return set(re.findall(r'(?m)^\+ MetaData\.Schema\.B2 \{.*?"A2":\s*"([^"]+)"', self._metadata, re.S))

    def resource_refs(self) -> set[str]:
        """Every Key named by a `#ResourceString(Key)#` in the page body."""
        return set(self.RESOURCE_REF.findall(self.body))

    def ensure_resource_string(self, key: str, text: str | None = None, culture: str | None = None) -> bool:
        """Both halves of a page string: the `B2` entry (with its UId in the `~ B2` order line) and
        `LocalizableStrings.<Key>.Value` in one culture - `culture`, else en-US, else the first the page has. The page's other cultures
        get no key, so `resources missing` lists them. Returns False when the string was there already."""
        nl = "\r\n" if "\r\n" in self._metadata else "\n"
        resource_key = f"LocalizableStrings.{key}.Value"
        culture = culture or ("en-US" if "en-US" in self.resources.cultures or not self.resources.cultures else sorted(self.resources.cultures)[0])
        changed = False
        if key not in self.own_string_keys():
            uid_m = re.search(r'(?m)^= MetaData\.Schema\.UId "([^"]+)"', self._metadata)
            a5_m = re.search(r'(?m)^= MetaData\.Schema\.A5 "([^"]+)"', self._metadata)
            order_m = re.search(r"(?m)^~ MetaData\.Schema\.B2 (\[[^\]\r\n]*\])", self._metadata)
            if not (uid_m and a5_m):
                raise KeyError(f"{self.name} metadata has no UId or A5 line to extend")
            uid = new_uid()
            entry = json.dumps({"UId": uid, "A2": key, "A3": uid_m.group(1), "A4": uid_m.group(1), "A5": a5_m.group(1)}, indent=2)
            block = "+ MetaData.Schema.B2 " + entry.replace("\n", nl) + nl
            text_ = self._metadata
            if order_m:  # a replacing copy has no order line: its entries go in after A5, as the designer writes them
                order = json.loads(order_m.group(1))
                text_ = text_[:order_m.start(1)] + json.dumps([uid] + order, separators=(",", ":")) + text_[order_m.end(1):]
            anchor = re.search(r"(?m)^[=-] MetaData\.Schema\.B2\.\[", text_) or re.search(r"(?m)^~ MetaData\.Schema\.B2 \[", text_) or \
                re.search(r"(?m)^[=+] MetaData\.Schema\.B6 ", text_)
            if not anchor:
                raise KeyError(f"{self.name} metadata has no B2 line, order line or B6 line to put a string before")
            self._metadata = text_[:anchor.start()] + block + text_[anchor.start():]
            changed = True
        if self.resources.get(resource_key, culture) is None:
            if text is None:
                raise ValueError(f"{key} has no text in {culture}: give one (--text)")
            self.resources.set(resource_key, text, [culture])
            changed = True
        return changed

    def set_value(self, element: str, prop: str, value, text: str | None = None, culture: str | None = None) -> None:
        """Set one property of an element's `values`; a `#ResourceString(Key)#` value gets its string written with it."""
        if isinstance(value, str):  # the command line gives strings: true / false / digits are JSON values
            value = {"true": True, "false": False}.get(value, int(value) if value.isdigit() else value)
        if self.replacing and not self.has(element):  # an element of the replaced page: this layer merges the value into it
            self.view_config_diff.append({"operation": "merge", "name": element, "values": {}})
        values = self.element(element).setdefault("values", {})
        *path, last = prop.split(".")  # K56: a.b.c is a nested property, not a literal key
        for seg in path:
            values = values.setdefault(seg, {})
            if not isinstance(values, dict):
                raise ValueError(f"{element}: {seg} of {prop} is not an object")
        values[last] = value
        if isinstance(value, str):
            for key in self.RESOURCE_REF.findall(value):
                self.ensure_resource_string(key, text, culture)

    def remove(self, name: str) -> None:
        """Drop an element and what add_field / add_grid created for it."""
        op = self.element(name)
        self.view_config_diff.remove(op)
        attr = self._pop("attributes", "SCHEMA_VIEW_MODEL_CONFIG", "SCHEMA_VIEW_MODEL_CONFIG_DIFF", name)
        if isinstance(attr, dict) and attr.get("isCollection"):
            self._pop("dataSources", "SCHEMA_MODEL_CONFIG", "SCHEMA_MODEL_CONFIG_DIFF", attr["modelConfig"]["path"])

    def _captions_of(self, entity: str) -> dict[str, str]:
        if entity in self._entity_captions:
            return self._entity_captions[entity]
        out = {}
        for hit in self.workspace.find(entity, "EntitySchemaManager"):
            res = Resources(hit["dir"].parent.parent / "Resources" / f"{entity}.Entity")
            for key in res.ordered_keys(self.culture):
                if key.startswith("Columns.") and key.endswith(".Caption"):
                    out.setdefault(key[len("Columns."):-len(".Caption")], res.get(key, self.culture) or "")
        self._entity_captions[entity] = out
        return out

    # -- checks, text ----------------------------------------------------------- #

    def validate(self) -> list[str]:
        problems = []
        seen = set()
        columns = self.workspace.columns(self.entity) if self.entity else {}
        for op in self.elements():
            if op["name"] in seen:
                problems.append(f"element {op['name']} is defined twice")
            seen.add(op["name"])
            control = (op.get("values") or {}).get("control", "")
            if control.startswith("$") and control[1:] not in self.attributes:
                problems.append(f"{op['name']} is bound to {control} but the page has no such attribute")
        own = self.own_string_keys()  # a ref with neither half is the platform's or the parent's string (a grid column caption): not judged
        defined = {k for c in self.resources.cultures.values() for k in c}
        for key in sorted(self.resource_refs()):
            has_string = f"LocalizableStrings.{key}.Value" in defined
            if has_string and key not in own:
                problems.append(f"#ResourceString({key})# has a string but no B2 entry in the page metadata: the page shows the key (`pages.py set-value` writes both)")
            elif key in own and not has_string:
                problems.append(f"#ResourceString({key})# has a B2 entry but no LocalizableStrings.{key}.Value in any culture")
        prefix = self.primary + "."
        for name in self.attributes:
            path = self._attr_path(name)
            if path.startswith(prefix) and columns and path[len(prefix):] not in columns:
                problems.append(f"{WARNING}attribute {name} reads {path}, which {self.entity} does not have")
        return problems

    GROUPS = 8  # containers named in the summary; the rest is a count

    def _by_container(self) -> list[tuple[str, int, str]]:
        """[(container, elements in it, "46 ComboBox, 31 Input, ...")] biggest first: the elements counted per parent and per type."""
        groups: dict[str, dict[str, int]] = {}
        for op in self.elements():
            kinds = groups.setdefault(op.get("parentName") or "(no parent)", {})
            kind = str((op.get("values") or {}).get("type") or "?").removeprefix("crt.")
            kinds[kind] = kinds.get(kind, 0) + 1
        out = []
        for name, kinds in groups.items():
            top = sorted(kinds.items(), key=lambda kv: (-kv[1], kv[0]))
            more = ", ..." if len(top) > 4 else ""
            out.append((name, sum(kinds.values()), ", ".join(f"{n} {k}" for k, n in top[:4]) + more))
        return sorted(out, key=lambda g: (-g[1], g[0]))

    def _rule_summary(self) -> str | None:
        """`10 in UsrPage_FormPageBusinessRule (2 disabled)` for the page's rule schema, None without one."""
        from ..rules import RuleSchema
        name = RuleSchema.name_for(self.package, self.name)
        if not (self.package / "Schemas" / name / "properties.json").is_file():
            return None
        rules = RuleSchema(self.package, name).rules
        off = sum(1 for r in rules if not r.get("BR4", True))
        return f"{len(rules)} in {name}" + (f" ({off} disabled)" if off else "")

    def _count_raw(self, section: str) -> int:
        return len(re.findall(r"(?m)^\s{0,6}[\"']?[\w.]+[\"']?\s*:\s*(?:function|\{|\()", self.raw_sections().get(section, "")))

    def describe(self) -> str:
        """The summary of a page: counts, never the element list (`elements` is the topic for that)."""
        form = "designer form (viewModelConfig)" if "SCHEMA_VIEW_MODEL_CONFIG" in self.sections else "template form (viewModelConfigDiff)"
        groups = self._by_container()
        tabs = sum(1 for g in groups if g[0].endswith("TabContainer"))
        lines = [f"{self.name}: page of {self.entity or '?'}, {form}, {len(self.elements())} elements" + (f", {tabs} tab{'' if tabs == 1 else 's'}" if tabs else "")
                 + (f"; a replacing copy of {self.replacing}: this layer only" if self.replacing else "")]
        for name, count, kinds in groups[:self.GROUPS]:
            label = f"tab {name[:-len('TabContainer')]}" if name.endswith("TabContainer") and name != "TabContainer" else name
            lines.append(f"  {label}: {count} element{'' if count == 1 else 's'} ({kinds})")
        if len(groups) > self.GROUPS:
            lines.append(f"  ... {len(groups) - self.GROUPS} more containers ({sum(g[1] for g in groups[self.GROUPS:])} elements)")
        attrs = self.attributes
        sources = []
        for k, v in self.data_sources.items():
            entity = (v.get("config") or {}).get("entitySchemaName")
            n = sum(1 for a in attrs if self._attr_path(a).split(".")[0] == k)
            sources.append(f"{k} ({entity}" + (f", {n} attribute{'' if n == 1 else 's'}" if n else "") + ")")
        lines.append(f"  attributes: {len(attrs)}; data sources: " + (", ".join(sources) or "-"))
        handlers = self.handlers()
        lines.append("  handlers: " + (", ".join(f"{name} ({len(src)} chars)" for name, src in handlers[:8]) + (f", ... {len(handlers) - 8} more" if len(handlers) > 8 else "") if handlers else "none"))
        rules = self._rule_summary()
        lines.append(f"  rules: {rules or 'none'}; validators: {self._count_raw('SCHEMA_VALIDATORS')}, converters: {self._count_raw('SCHEMA_CONVERTERS')}")
        lines.append("  ask describe_item: elements [type= parent=], element <name>, attributes, attribute <name>, data-sources, handlers, handler <name>, validators, converters")
        for p in self.validate():
            lines.append(f"  ! {p}")
        return "\n".join(lines)

    # -- the UI test utility's page file ----------------------------------------- #

    def _text(self, value) -> str | None:
        """A caption or label as the page shows it: a literal, a page string, or the caption of the bound column; None when unknown."""
        if not isinstance(value, str):
            return None
        m = re.fullmatch(r"#ResourceString\((\w+)\)#", value) or re.fullmatch(r"\$Resources\.Strings\.(\w+)", value)
        if not m:
            return None if value.startswith("$") else value
        key = m.group(1)
        text = self.resources.get(f"LocalizableStrings.{key}.Value", self.culture)
        if text is not None:
            return text
        # not a page string: an attribute (PDS_Name -> PDS.Name) or <DataSource>_<Column>, shown with the column's caption
        path = self._attr_path(key) or key.replace("_", ".", 1)
        ds, _, column = path.partition(".")
        entity = ((self.data_sources.get(ds) or {}).get("config") or {}).get("entitySchemaName")
        return self._captions_of(entity).get(column) if entity and column else None

    def _bound_type(self, values: dict) -> str | None:
        """The type name of the column a control is bound to (`control: "$Attr"` -> PDS.Column), when the workspace knows it."""
        control = values.get("control")
        path = self._attr_path(control[1:]) if isinstance(control, str) and control.startswith("$") else ""
        ds, _, column = path.partition(".")
        entity = ((self.data_sources.get(ds) or {}).get("config") or {}).get("entitySchemaName")
        return self.workspace.columns(entity).get(column, (None,))[0] if entity and column else None

    def rule_toggled(self) -> set[str]:
        """Element names a business rule of this page shows or hides (the `show` / `hide` actions of `<Page>BusinessRule`)."""
        from ..rules import RuleSchema  # local: the rules kit reads page models, this module is read by it
        name = RuleSchema.name_for(self.package, self.name)
        if not (self.package / "Schemas" / name / "properties.json").is_file():
            return set()
        from ..rules.actions import ACTION_BY_CLASS
        names: set[str] = set()
        for rule in RuleSchema(self.package, name).rules:
            for case in rule["BR1"]:
                for action in case["BRC2"]:
                    if getattr(ACTION_BY_CLASS.get(action["JI0"]), "name", None) in ("show", "hide"):
                        names.update(n for n in action.get("BRA4", "").split(",") if n)
        return names

    def page_file(self, name: str | None = None, culture: str | None = None) -> tuple[dict, list[str]]:
        """The UI test utility's page file for this page (Configuration/pages/<name>.json) and notes on what was left out.
        An element a business rule shows or hides carries `"conditional": true` (it may be absent from the DOM). Labels are read in
        `culture` (default: the one set on the page, en-US)."""
        if culture:
            self.culture = culture
            self._entity_captions = {}
        from .catalog import FRAMEWORK_TYPE, PICKER_TYPE, TEMPLATE_ELEMENTS
        toggled = self.rule_toggled()
        parent = (self.descriptor.data.get("Parent") or {}).get("Name")
        entries = {e["code"]: copy.deepcopy(e) for e in TEMPLATE_ELEMENTS.get(parent, [])}
        unknown: dict[str, list[str]] = {}
        hidden, unlabelled = [], []
        for op in self.view_config_diff:
            code, values, operation = op.get("name"), op.get("values") or {}, op.get("operation")
            if not code or operation == "move":
                continue
            if operation == "remove":
                entries.pop(code, None)
                continue
            if values.get("visible") is False and code not in toggled:  # a rule may show it: the catalog lists what the page can show
                entries.pop(code, None)
                hidden.append(code)
                continue
            if operation == "merge" and code in entries:
                text = self._text(values.get("caption", values.get("label")))
                if text is not None:
                    entries[code]["label"] = text
                continue
            kind = values.get("type")
            if kind not in FRAMEWORK_TYPE:
                if kind:
                    unknown.setdefault(kind, []).append(code)
                continue
            ftype = FRAMEWORK_TYPE[kind]
            if kind == "crt.NumberInput":
                ftype = "Integer" if self._bound_type(values) == "Integer" else "Decimal"
            elif kind == "crt.DateTimePicker":
                column = self._bound_type(values)
                ftype = PICKER_TYPE.get(values.get("pickerType")) or (column if column in ("Date", "Time", "DateTime") else "DateTime")
            raw = values.get("caption", values.get("label"))
            label = "" if raw is None and kind == "crt.DataGrid" else self._text(raw)
            if label is None:
                unlabelled.append(code)
                label = ""
            entry = {"code": code, "label": label, "type": ftype}
            if kind == "crt.DataGrid":
                entry["columns"] = [self._text(c.get("caption")) or "" for c in values.get("columns", [])]
            entries[code] = entry
        for code in toggled & entries.keys():
            entries[code]["conditional"] = True
        page = {"name": name or (self.name[:-len("_FormPage")] + "Form" if self.name.endswith("_FormPage") else self.name),
                "url": f"/0/Shell/#Card/{self.name}", "type": "FreedomUI",
                "elements": sorted(entries.values(), key=lambda e: (e["type"], e["code"]))}
        notes = [f"not written ({kind}): {', '.join(codes)}" for kind, codes in sorted(unknown.items())]
        if hidden:
            notes.append(f"hidden by the page (visible: false): {', '.join(hidden)}")
        if unlabelled:
            notes.append(f"label unknown, written empty (a page string or a column outside the workspace): {', '.join(unlabelled)}")
        if parent not in TEMPLATE_ELEMENTS:
            notes.append(f"the elements of the parent {parent} are not known here: describe the page with analyse for its buttons and tabs")
        return page, notes

    # -- a new page -------------------------------------------------------------------- #

    @classmethod
    def create(cls, package: Path, name: str, entity: str, template: str = "form", caption: str = "",
               cultures: list[str] | None = None, version: str = "8.2.3.1351") -> "PageSchema":
        """An empty form page (PageWithTabsFreedomTemplate) or list page (ListPageV2Template) of `entity`, byte for byte what
        clio's create-page writes (assets/new_FormPage.*, new_ListPage.*); fields go on with add_field. A mini page
        (BaseMiniPageTemplate, assets/new_MiniPage.*) has no object and one label showing `caption`."""
        from ..schema import Descriptor
        from ..workspace import Package
        if template not in PAGE_TEMPLATES:
            raise ValueError(f"template must be one of {sorted(PAGE_TEMPLATES)}")
        if not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]*", name):
            raise ValueError(f"{name!r} is not a valid schema name")
        package = Path(package)
        sdir = package / "Schemas" / name
        if sdir.exists():
            raise FileExistsError(sdir)
        asset, parent_uid, parent = PAGE_TEMPLATES[template]
        pkg, uid = Package(package), new_uid()
        values = {"@NAME@": name, "@ENTITY@": entity, "@UID@": uid, "@CREATED_IN@": pkg.created_in_uid(), "@PACKAGE@": pkg.uid,
                  "@CAPTION@": json.dumps(caption or name)[1:-1]}

        def fill(text: str) -> str:
            for k, v in values.items():
                text = text.replace(k, v)
            return text
        assets = Path(__file__).resolve().parent / "assets"
        write_text(sdir / f"{name}.js", fill(read_text(assets / f"new_{asset}.js")[0]), False)
        write_text(sdir / "metadata.json", fill(read_text(assets / f"new_{asset}.metadata.json")[0]), False)
        desc = Descriptor.new(sdir / "descriptor.json", {"UId": uid, "Name": name, "ModifiedOnUtc": "", "Parent": {"UId": parent_uid, "Name": parent},
                                                          "ManagerName": "ClientUnitSchemaManager", "Caption": caption or name, "DependsOn": []})
        write_text(desc.path, desc.text, True)
        write_text(sdir / "properties.json", dump_json({"Properties": {"CreatedInVersion": version, "Group": "MiniPage" if template == "mini" else "Page",
                                                                        "SchemaType": "AngularSchema"}}), True)
        page = cls(package, name)
        known = sorted({p.name[len("resource."):-len(".xml")] for p in package.glob("Resources/*/resource.*.xml")})
        page.resources = Resources.empty(page.resources.folder, cultures or known or ["en-US"])
        page.resources.set("Caption", caption or name)  # clio writes the caption to every culture
        page.save()
        return page

    @classmethod
    def create_replacing(cls, package: Path, name: str, parent_uid: str | None = None, caption: str | None = None,
                         cultures: list[str] | None = None, env=None, version: str = "8.2.3.1351") -> "PageSchema":
        """A replacing copy of the Freedom page `name` (D64): descriptor Parent = the page and ExtendParent, the diff metadata
        (UId, A5, B6, B7, HD1), properties (Page, AngularSchema), resources with the caption, the empty replacing body. The
        page's UId: given, a copy in another package of the workspace, the bundled catalog (catalog.BASE_PAGES), else the site (`env`)."""
        from ..files import CRLF
        from ..schema import Descriptor
        from ..workspace import Package, Workspace
        from .catalog import BASE_PAGES
        if not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]*", name):
            raise ValueError(f"{name!r} is not a valid schema name")
        package = Path(package)
        sdir = package / "Schemas" / name
        if sdir.exists():
            raise FileExistsError(f"{sdir} exists")
        others = [s for s in Workspace(package).find(name, MANAGER) if s["dir"].parent.parent != package]
        parent_uid = parent_uid or (others[0]["base"] if others else BASE_PAGES.get(name)) or cls._site_uid(name, env)
        caption = caption or (others[0].get("caption") if others else None) or name
        pkg, uid = Package(package), new_uid()
        write_text(sdir / "metadata.json", CRLF.join([f'= MetaData.Schema.UId "{uid}"', f'= MetaData.Schema.A5 "{pkg.created_in_uid()}"',
                                                      f'= MetaData.Schema.B6 "{pkg.uid}"', "+ MetaData.Schema.B7 true",
                                                      f'= MetaData.Schema.HD1 "{parent_uid}"']), False)
        write_text(sdir / f"{name}.js", REPLACING_BODY.replace("@NAME@", name), False)
        desc = Descriptor.new(sdir / "descriptor.json", {"UId": uid, "Name": name, "ModifiedOnUtc": "", "Parent": {"UId": parent_uid, "Name": name},
                                                          "ExtendParent": True, "ManagerName": MANAGER, "Caption": caption, "DependsOn": []})
        write_text(desc.path, desc.text, True)
        write_text(sdir / "properties.json", dump_json({"Properties": {"CreatedInVersion": version, "Group": "Page", "SchemaType": "AngularSchema"}}), True)
        page = cls(package, name)
        known = sorted({p.name[len("resource."):-len(".xml")] for p in package.glob("Resources/*/resource.*.xml")})
        page.resources = Resources.empty(page.resources.folder, cultures or known or ["en-US"])
        page.resources.set("Caption", caption)
        page.save()
        return page

    @staticmethod
    def _site_uid(name: str, env) -> str:
        if env is None:
            raise ValueError(f"{name} is not in the workspace nor in catalog.BASE_PAGES: pass --parent-uid or --env")
        from ..records import quote
        rows = env.sql(f'select "UId"::text "uid" from "SysSchema" where "Name" = {quote(name)} and "ExtendParent" = false '
                       f'and "ManagerName" = {quote(MANAGER)}')
        if not rows:
            raise ValueError(f"{name} is not a client schema on the site")
        return rows[0]["uid"]

    def render_body(self) -> str:
        if getattr(self, "mobile", False):
            if any(s.changed for s in self.sections.values()):
                raise NotImplementedError(f"{self.name} is a mobile page: readable here, but its body is not written back")
            return self.body
        text = self.body
        fallback = next((s.style() for s in self.sections.values() if s.style()), ("\t\t", "\t"))
        for sec in self.sections.values():
            if not sec.changed:
                continue
            base, step = sec.style() or fallback
            rendered = self._splice(sec, base, step) or \
                json.dumps(sec.value, indent=step, ensure_ascii=False).replace("\n", self.body_newline + base)
            marker = f"/**{sec.name}*/"
            text = re.sub(re.escape(marker) + r".*?" + re.escape(marker), lambda m: marker + rendered + marker, text, count=1, flags=re.S)
        return text

    def _splice(self, sec: _Section, base: str, step: str) -> str | None:
        """The section's text with only the changed items re-rendered and the new ones appended, every other byte kept;
        None when the section is not an array the writers only appended to or changed in place (then it is rendered whole)."""
        old, new, text = sec.original, sec.value, sec.inner
        spans = object_spans(text)
        if not isinstance(old, list) or not old or len(spans) != len(old) or len(new) < len(old):
            return None
        nl = self.body_newline

        def dump(value, at: int) -> str:
            line = text[text.rfind("\n", 0, at) + 1:at]
            return json.dumps(value, indent=step, ensure_ascii=False).replace("\n", nl + (line if not line.strip() else base + step))
        if len(new) > len(old):
            head = text[:spans[-1][1]]
            rest = text[spans[-1][1]:]
            comma = re.match(r"\s*,", rest)  # a trailing comma the designer left stays where it was
            if comma:
                head, rest = head + comma.group(0), rest[comma.end():]
            ind = text[text.rfind("\n", 0, spans[-1][0]) + 1:spans[-1][0]]
            ind = ind if not ind.strip() else base + step
            added = "".join(("," if k or not comma else "") + nl + ind +
                            json.dumps(v, indent=step, ensure_ascii=False).replace("\n", nl + ind) for k, v in enumerate(new[len(old):]))
            text = head + added + rest
        for k in range(len(old) - 1, -1, -1):
            if new[k] != old[k]:
                s, e = spans[k]
                text = text[:s] + dump(new[k], s) + text[e:]
        return text

    def files(self) -> dict[Path, tuple[str, bool]]:
        out = super().files()
        out[self.body_path] = (self.render_body(), self.body_bom)
        return out


def compare_page_files(expected: dict, actual: dict) -> list[str]:
    """What differs between two page files: elements only in one, and type, label, parent, column, tab or panel differences of the shared ones."""
    a = {e["code"]: e for e in actual.get("elements", [])}
    b = {e["code"]: e for e in expected.get("elements", [])}
    lines = [f"only in the schema: {code} ({a[code]['type']})" for code in sorted(set(a) - set(b))]
    lines += [f"only in the file: {code} ({b[code]['type']})" for code in sorted(set(b) - set(a))]
    both_parents = any("parent" in e for e in a.values()) and any("parent" in e for e in b.values())
    keys = ("type", "label", "parent", "columns", "tabs", "panels") if both_parents else ("type", "label", "columns", "tabs", "panels")
    for code in sorted(set(a) & set(b)):
        for key in keys:
            if a[code].get(key) != b[code].get(key) and (key in a[code] or key in b[code]):
                lines.append(f"{key} of {code}: schema {a[code].get(key)!r}, file {b[code].get(key)!r}")
    return lines
