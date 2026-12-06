"""Audit the effective Freedom UI page from the package copies on disk."""

from ..page.audit import audit
from ..page.fold import fold
from ..page.schema import JSON_SECTIONS, PageSchema, _Section
from .core import resolve_package
from .merge import CLIENT, _descriptor, _freedom_files, layers_in_order


def audit_page(path, name: str, show_all: bool = False) -> str:
    """Audit the requested package page or the workspace's folded layers."""
    copies, notes = resolve_package(path, name)
    if not copies:
        if notes:
            return "\n".join(notes)
        raise FileNotFoundError(f"no schema {name} in {path}")
    page = PageSchema(copies[0], name)
    if len(copies) > 1:
        try:
            layers = layers_in_order(path, name, manager=CLIENT)
            if len(layers) != len(copies):
                raise ValueError("not every copy is a client unit")
            source = layers[0]
            uid = _descriptor(copies[0] / "descriptor.json")["UId"]
            writes, stops = _freedom_files(layers, source, name, page.dir, uid, {}, [])
            if stops:
                raise ValueError("; ".join(stops))
            page.body = writes[page.body_path][0]
            for key, raw in page.raw_sections().items():
                if key in JSON_SECTIONS:
                    page.sections[key] = _Section(key, raw)
            elements = fold(page.view_config_diff)
            page.view_config_diff[:] = [
                {"name": key, "parentName": item["parent"], "values": item["values"]}
                for key, item in elements.items() if not item.get("removed")
            ]
        except (OSError, KeyError, ValueError):
            notes.append(f"{name}: could not fold all layers; auditing lowest layer in {copies[0].name}")
            page = PageSchema(copies[0], name)
        else:
            notes.append(f"{name}: folded layers in {', '.join(p.name for p in copies)}")
    lines = audit(page, show_all)
    return "\n".join(notes + lines + [f"{name}: {len(lines)} " + ("count(s)" if show_all else "finding(s)")])
