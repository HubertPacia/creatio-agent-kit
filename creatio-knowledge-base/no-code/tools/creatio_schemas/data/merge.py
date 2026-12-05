"""Preflight and combine the bindings installed by a parent and its child."""

import json
import re

from ..files import is_uid
from ..schema import Descriptor
from .binding import DataBinding, JsonFile


def binding_identity(binding: DataBinding) -> tuple[str, frozenset[str]]:
    return (binding.descriptor.data["Schema"]["UId"].lower(),
            frozenset(c["uid"] for c in binding.columns.values() if c["key"]))


def _cells(row: dict) -> dict:
    return {c["SchemaColumnUId"].lower(): c for c in row["Row"]}


def merge_bindings(parent: DataBinding, child: DataBinding) -> tuple[str, str, str]:
    """Prepare the merged parent in memory and return its summary, changes and filter note."""
    pdesc, cdesc = parent.descriptor.data, child.descriptor.data
    pair = f"{child.name} -> {parent.name}"
    if binding_identity(parent) != binding_identity(child):
        raise ValueError(f"{pair}: different schema or key columns")
    if pdesc.get("InstallType") != cdesc.get("InstallType"):
        raise ValueError(f"{pair}: different InstallType")
    filters = [(b.dir / "filter.json").read_bytes() if (b.dir / "filter.json").exists() else b""
               for b in (parent, child)]
    if filters[0] != filters[1]:
        raise ValueError(f"{pair}: different filter.json")

    key_uids = sorted(binding_identity(parent)[1])

    def indexed(file: JsonFile) -> dict:
        rows = {}
        for row in file.obj["PackageData"]:
            cells = _cells(row)
            values = [cells[uid]["Value"] for uid in key_uids]
            key = tuple(json.dumps(v.lower() if is_uid(v) else v) for v in values)
            rows[key] = cells
        return rows

    before, after = indexed(parent.data), indexed(child.data)
    keys = list(dict.fromkeys((*before, *after)))
    shared = before.keys() & after.keys()
    changed_rows, changed_columns = set(), set()
    columns = {c["ColumnUId"].lower(): c for d in (pdesc, cdesc) for c in d["Columns"]}

    def combine(left: dict, right: dict) -> list[dict]:
        rows = []
        for key in keys:
            old, new = left.get(key, {}), right.get(key, {})
            for uid in old.keys() & new.keys():
                if old[uid]["Value"] != new[uid]["Value"]:
                    changed_rows.add(key)
                    changed_columns.add(columns[uid]["ColumnName"])
            rows.append({"Row": list((old | new).values())})
        return rows

    rows = combine(before, after)
    parent.data = JsonFile.new(parent.data.path, {"PackageData": []})
    parent.data.obj["PackageData"] = rows
    for culture in sorted(parent.loc.keys() | child.loc.keys()):
        left = indexed(parent.loc[culture]) if culture in parent.loc else {}
        right = indexed(child.loc[culture]) if culture in child.loc else {}
        localized_rows = combine(left, right)
        path = parent.dir / "Localization" / f"data.{culture}.json"
        parent.loc[culture] = JsonFile.new(path, {"PackageData": []})
        for key, row in zip(keys, localized_rows):
            cells = _cells(row)
            data_cells = before.get(key, {}) | after.get(key, {})
            for uid in key_uids:
                cells[uid] = {"SchemaColumnUId": data_cells[uid]["SchemaColumnUId"],
                              "ColumnName": columns[uid]["ColumnName"], "Value": data_cells[uid]["Value"]}
            row["Row"] = list(cells.values())
        parent.loc[culture].obj["PackageData"] = localized_rows

    parent.descriptor = Descriptor.new(parent.descriptor.path, dict(pdesc, Columns=list(columns.values())))
    stamp = parent.descriptor.data["ModifiedOnUtc"]
    milliseconds = int(stamp.removeprefix("/Date(").removesuffix(")/"))
    previous = re.fullmatch(r"/Date\((\d+)\)/", pdesc.get("ModifiedOnUtc", "") or "")
    if previous and milliseconds <= int(previous[1]):
        # A second merge can run within the same clock tick as the first.
        next_second = (int(previous[1]) // 1000 + 1) * 1000
        parent.descriptor.set("ModifiedOnUtc", f"/Date({next_second})/")
    summary = f"({len(keys)} rows: {len(before) - len(shared)} parent only, {len(after) - len(shared)} child only, {len(shared)} both)"
    changes = f"child wins: {len(changed_rows)} rows, columns {', '.join(sorted(changed_columns)) or 'none'}"
    note = ""
    if filters[0].removeprefix(b"\xef\xbb\xbf").strip():
        note = (f"{child.name}: {len(after)} child rows under a filter the merge did not evaluate"
                ' - check them with records("odata") after the push')
    return summary, changes, note
