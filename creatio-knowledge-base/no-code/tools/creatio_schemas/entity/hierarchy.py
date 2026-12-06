"""The base an object's diff is written against, as the platform builds it, fetched from an environment and cached.

A replacing object (or an object whose parent is not BaseEntity / BaseLookup) is a diff against
the merge of every copy of its parent in the packages the target package depends on. The
platform lists those copies with tsp_GetSysSchemaParentsInPackageHierarchyByPackage, ordered by
(SchemaLevel, PackageLevel); it merges them from the farthest to the nearest, copies on the
same level in the order the function returns them (verified: the designer's EG1.BK8 of a
replacing Account in UsrTest is the events process of the copy merged last).

The cache lives outside the packages (<workspace>/.creatio-bases/<package>/<Object>.json): it
is valid until the platform or the packages below the target package change - fetch again then.
"""

from __future__ import annotations

import json
import time
from pathlib import Path

from ..clio import Clio
from ..diff import SchemaDiff
from ..files import dump_json, read_text, write_text


def cache_path(package: Path, obj: str) -> Path:
    package = Path(package)
    root = package.parent.parent if package.parent.name == "packages" else package.parent
    return root / ".creatio-bases" / package.name / f"{obj}.json"


from ..records import quote as _quote  # noqa: E402


def merge_order(rows: list[dict]) -> list[dict]:
    """Farthest copy first (SchemaLevel, then PackageLevel, descending); equal levels keep the order the function returned."""
    return [r for _, r in sorted(enumerate(rows), key=lambda ir: (-int(ir[1]["sl"]), -int(ir[1]["pl"] or 0), ir[0]))]


def fetch_base(clio: Clio, obj: str, package: str) -> dict:
    """{object, package, env, fetched, uid / caption of the own (not replacing) copy, chain: [package names, merge order], schema}."""
    rows = clio.sql(f"""
select f."Id"::text id, f."UId"::text uid, f."Name"::text name, s."ExtendParent"::text ext, coalesce(s."Caption", '')::text caption,
  p."Name"::text pkg, f."PackageLevel"::text pl, f."SchemaLevel"::text sl, convert_from(f."MetaData", 'UTF8') meta
from "tsp_GetSysSchemaParentsInPackageHierarchyByPackage"(
  (select "UId" from "SysSchema" where "Name" = {_quote(obj)} and "ManagerName" = 'EntitySchemaManager' and not "ExtendParent" limit 1),
  (select "UId" from "SysSchema" where "Name" = {_quote(obj)} and "ManagerName" = 'EntitySchemaManager' and not "ExtendParent" limit 1),
  (select "SysWorkspaceId" from "SysPackage" where "Name" = {_quote(package)}),
  (select "Id" from "SysPackage" where "Name" = {_quote(package)})) f
join "SysSchema" s on s."Id" = f."Id" join "SysPackage" p on p."Id" = s."SysPackageId"
""")
    if not rows:
        raise KeyError(f"no object {obj} in the hierarchy of package {package} on {clio.env}")
    ordered = merge_order([r for r in rows if r["pkg"] != package])  # the target package's own copy is what we edit
    schema: dict | None = None
    for r in ordered:
        text = r["meta"].lstrip("﻿")
        if text.lstrip().startswith("{"):
            schema = json.loads(text)["MetaData"]["Schema"]
        elif schema is None:
            raise ValueError(f"{obj}: the farthest copy ({r['pkg']}) is a diff, not a whole schema")
        else:
            schema = SchemaDiff(text).apply(schema)
    own = next(r for r in ordered if r["name"] == obj and r["ext"] == "false")
    return {"object": obj, "package": package, "env": clio.env, "fetched": time.strftime("%Y-%m-%d %H:%M:%S"),
            "uid": own["uid"], "caption": own["caption"] or obj, "chain": [r["pkg"] for r in ordered], "schema": schema}


def save_base(package: Path, base: dict) -> Path:
    path = cache_path(package, base["object"])
    write_text(path, dump_json(base, "\n"), False)
    return path


def base_from_workspace(
    workspace: Path | str, obj: str, package: str | None = None, *, package_path: Path | None = None
) -> dict:
    """Build the base dict from the object's workspace layers bottom-up (same keys as `fetch_base`, env='workspace')."""
    from ..describe.merge import _workspace, layers_in_order
    from ..workspace import Package
    from .schema import EntitySchema

    layers = layers_in_order(workspace, obj, manager="EntitySchemaManager")
    if package is not None:
        _, reach = _workspace(workspace)
        reachable = reach.get(package, set())
        if package_path is not None:
            reachable = set()
            for dep in Package(package_path).descriptor.get("DependsOn") or []:
                name = dep["Name"]
                reachable.add(name)
                reachable.update(reach.get(name, ()))
        layers = [layer for layer in layers if layer.package in reachable and layer.package != package]
    if not layers:
        raise KeyError(f"no object {obj} in workspace {workspace}")
    first = layers[0]
    first_ent = EntitySchema(first.folder.parent.parent, obj)
    schema = first_ent.effective
    if schema is None:
        raise ValueError(f"{obj}: the bottom layer ({first.package}) has no known base in the workspace")
    for layer in layers[1:]:
        text = read_text(layer.folder / "metadata.json")[0].lstrip("\ufeff")
        if text.lstrip().startswith("{"):
            schema = json.loads(text)["MetaData"]["Schema"]
        else:
            schema = SchemaDiff(text).apply(schema)
    own_layer = next((layer for layer in layers if not layer.replacing), first)
    own_ent = first_ent if own_layer is first else EntitySchema(own_layer.folder.parent.parent, obj)
    uid = own_ent.uid if not own_layer.replacing else (own_ent.parent_uid or own_ent.uid)
    caption = own_ent.resources.get("Caption") or own_ent.descriptor.data.get("Caption") or obj
    return {
        "object": obj,
        "package": package or "",
        "env": "workspace",
        "fetched": time.strftime("%Y-%m-%d %H:%M:%S"),
        "uid": uid,
        "caption": caption,
        "chain": [layer.package for layer in layers],
        "schema": schema,
    }


def load_base(package: Path, obj: str) -> dict | None:
    path = cache_path(package, obj)
    return json.loads(read_text(path)[0]) if path.is_file() else None
