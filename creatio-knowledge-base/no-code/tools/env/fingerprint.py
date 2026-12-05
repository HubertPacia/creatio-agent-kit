#!/usr/bin/env python3
"""The capability fingerprint of a site: what it is, read once, written to `<workspace>/.creatio-env/<clioName>.json` (S55-T01).

    python fingerprint.py -e <env> [--out <file>]
    python fingerprint.py --project <project.json> [--out <file>]
    python fingerprint.py -e <env> --merge [--bound-table <table>]... [--out <file>]
    python fingerprint.py compare --merge <before> <after> --dependencies <json> [--moved-script <uid>]...

The file holds `platformVersion` (the site's own, from `clio get-info`), `clio` (installed version), `framework` (net framework | net
core), `database` (PostgreSQL | MSSQL and its version), `packages` (name, version, installed - the project's prefix only), `features`
(code -> on/off for All employees), `customLayer`, `kind` (from project.json), `fingerprint` (sha256 of the rest without the dates) and
`takenAt`. No url, login or password. Read only. `--project` writes beside the project's workspace; `-e` writes to ./.creatio-env/
unless `--out` says otherwise. Prints `site <fingerprint[:8]> -> <file>`. Exit 2 on a usage error or an unreachable site.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from creatio_schemas.environment import open_environment  # noqa: E402
from creatio_schemas.records import ident  # noqa: E402

ALL_EMPLOYEES = "a29a3ba5-4b0d-de11-9a51-005056c00008"  # the stock "All employees" group: the state `clio set-feature` writes
SQL_VERSION = {"PostgreSQL": 'select version() as "v"', "MSSQL": "select @@VERSION as [v]"}


def database_of(env) -> str:
    """`PostgreSQL 18.4` / `MSSQL 16.0.1000`: the engine and its number, from the server's own version text."""
    for engine, query in SQL_VERSION.items():
        try:
            text = str(env.sql(query)[0]["v"])
        except (RuntimeError, IndexError, KeyError):
            continue
        number = re.search(r"\d+(\.\d+)+", text)
        return f"{engine} {number.group(0) if number else ''}".strip()
    return "unknown"


def collect(env, prefix: str = "Usr", custom_layer: str | None = None, kind: str | None = None, now: datetime | None = None) -> dict:
    """The fingerprint of one site; `env` is an Environment (sql, net_core, clio_name, clio call)."""
    code, out = env._clio_run(["get-info", "-e", env.clio_name])
    start = out.find("{")
    if code or start < 0:
        raise RuntimeError(f"clio get-info -e {env.clio_name}: {out.strip()[-300:]}")
    info = json.loads(out[start:], strict=False)
    found = re.search(r"clio:\s*(\S+)", env._clio_run(["ver"])[1])
    like = re.sub(r"\W", "", prefix)  # a prefix is letters and digits; nothing else reaches the query
    packages = env.sql(f"""select "Name", "Version", "CreatedOn" from "SysPackage" where "Name" like '{like}%' order by "Name" """)
    states = env.sql(f"""select f."Code", s."FeatureState" from "Feature" f join "AdminUnitFeatureState" s on s."FeatureId" = f."Id"
        where s."SysAdminUnitId" = '{ALL_EMPLOYEES}' order by f."Code" """)
    data = {
        "platformVersion": info.get("coreVersion"),
        "clio": found.group(1) if found else "unknown",
        "framework": "net core" if env.net_core else "net framework",
        "database": database_of(env),
        "packages": [{"name": p["Name"], "version": p.get("Version") or "", "installed": str(p.get("CreatedOn") or "")} for p in packages],
        "features": {s["Code"]: bool(int(s["FeatureState"])) for s in states},
        "customLayer": custom_layer,
        "kind": kind,
    }
    data["fingerprint"] = digest(data)
    data["takenAt"] = (now or datetime.now(timezone.utc)).isoformat(timespec="seconds")
    return data


def digest(data: dict) -> str:
    """sha256 of the content without the dates (`installed`, `takenAt`) and without the hash itself."""
    body = {k: v for k, v in data.items() if k not in ("fingerprint", "takenAt")}
    body["packages"] = [{k: v for k, v in p.items() if k != "installed"} for p in body.get("packages", [])]
    return hashlib.sha256(json.dumps(body, sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()


def collect_merge(env, bound_tables=()) -> dict:
    """Read merge evidence, using digests for setting values and SQL script errors."""
    schemas = defaultdict(list)
    for row in env.sql('select s."Name", s."UId", p."Name" as "Package" from "SysSchema" s '
                       'join "SysPackage" p on p."Id" = s."SysPackageId" order by 1, 2, 3'):
        schemas[row["Name"]].append({"uid": str(row["UId"]).lower(), "package": row["Package"]})
    scripts = defaultdict(list)
    for row in env.sql('select s."UId", p."Name" as "Package", s."Id", s."CreatedOn", s."ModifiedOn", '
                       's."NeedInstall", md5(s."LastError"::text) as "Error" from "SysPackageSqlScript" s '
                       'join "SysPackage" p on p."Id" = s."SysPackageId" order by 1, 2, 3'):
        scripts[str(row["UId"]).lower()].append({key: value for key, value in row.items() if key != "UId"})
    settings = defaultdict(list)
    for row in env.sql("""select s."Code", md5((to_jsonb(v) - array[
                       'Id', 'SysSettingsId', 'CreatedOn', 'CreatedById', 'ModifiedOn', 'ModifiedById', 'ProcessListeners'
                       ])::text) as "Value" from "SysSettings" s left join "SysSettingsValue" v
                       on v."SysSettingsId" = s."Id" order by 1, 2"""):
        settings[row["Code"]].append(row["Value"])
    dependencies = defaultdict(list)
    for row in env.sql('select p."Name" as "Package", d."Name" as "Dependency" from "SysPackageDependency" x '
                       'join "SysPackage" p on p."Id" = x."SysPackageId" '
                       'join "SysPackage" d on d."Id" = x."DependOnPackageId" order by 1, 2'):
        dependencies[row["Package"]].append(row["Dependency"])
    counts = {table: int(env.sql(f'select count(*) as "Count" from "{ident(table)}"')[0]["Count"])
              for table in sorted(set(bound_tables))}
    return {"schemas": dict(schemas), "scripts": dict(scripts), "settings": dict(settings),
            "boundCounts": counts, "dependencies": dict(dependencies)}


def compare_merge(before: dict, after: dict, expected_dependencies: dict, moved_scripts=(), *, folded: dict[str, dict[str, str]] | None = None) -> tuple[list[str], bool]:
    """Compare merge evidence and return the assertion lines and whether they passed."""
    lines = []
    for name, old in sorted(before["schemas"].items()):
        new = after["schemas"].get(name, [])
        removed = (folded or {}).get(name, {})
        if folded is not None:
            expected_count = len(old) - sum(row["package"] in removed for row in old)
        else:
            involved = old != new or any(row["package"] in expected_dependencies for row in old)
            expected_count = 1 if involved else len(old)
        if not new:
            lines.append(f"stop: schema {name} missing")
        elif len(new) != expected_count:
            lines.append(f"stop: schema {name} has {len(new)} rows after, expected {expected_count}")
        elif old != new:
            surviving = [row for row in old if row["package"] not in removed]
            if {row["uid"] for row in surviving} != {row["uid"] for row in new}:
                lines.append(f"stop: schema {name} UId changed")
            elif removed and Counter((row["package"], row["uid"]) for row in surviving) != Counter(
                (row["package"], row["uid"]) for row in new
            ):
                lines.append(f"stop: schema {name} surviving layers changed")
            else:
                destinations = {row["package"] for row in new}
                sources = sorted({row["package"] for row in old} - destinations)
                for source in sources:
                    target = removed.get(source)
                    if not target and len(destinations) == 1:
                        target = next(iter(destinations))
                    if target:
                        lines.append(f"moved {name}: {source} -> {target}")
    old_custom = Counter((name, row["uid"]) for name, rows in before["schemas"].items()
                         for row in rows if row["package"] == "Custom")
    new_custom = Counter((name, row["uid"]) for name, rows in after["schemas"].items()
                         for row in rows if row["package"] == "Custom")
    lines.extend(f"stop: Custom layer appeared for {name}" for name, _ in sorted(new_custom - old_custom))
    if not any(line.startswith("stop:") for line in lines):
        lines.append("schemas and Custom layers: same or moved")
    for key, label, exempt in (("scripts", "SQL script", {str(uid).lower() for uid in moved_scripts}),
                               ("settings", "system setting", set()), ("boundCounts", "bound table", set())):
        old, new = before[key], after[key]
        changed = [name for name in sorted((old.keys() | new.keys()) - exempt) if old.get(name) != new.get(name)]
        lines.extend(f"stop: {label} {name} changed" for name in changed)
        if not changed:
            lines.append(f"{label} evidence: same")
    old, new = before["dependencies"], after["dependencies"]
    for package in sorted(old.keys() | new.keys() | expected_dependencies.keys()):
        expected = sorted(expected_dependencies.get(package, old.get(package, [])))
        if sorted(new.get(package, [])) != expected:
            lines.append(f"stop: dependencies of {package} differ from expected: {', '.join(expected) or '(none)'}")
    if not any(line.startswith("stop: dependencies") for line in lines):
        lines.append("dependencies: as expected")
    return lines, not any(line.startswith("stop:") for line in lines)


def _compare_main(argv) -> int:
    p = argparse.ArgumentParser(description="Compare before and after merge fingerprints.")
    p.add_argument("--merge", required=True, action="store_true")
    p.add_argument("before", type=Path)
    p.add_argument("after", type=Path)
    p.add_argument("--dependencies", required=True, type=Path, help="JSON map of package to expected descriptor dependencies")
    p.add_argument("--moved-script", action="append", default=[], help="UId of an approved moved script")
    args = p.parse_args(argv)
    try:
        before, after, depends = (json.loads(path.read_text(encoding="utf-8-sig"))
                                  for path in (args.before, args.after, args.dependencies))
        lines, passed = compare_merge(before, after, depends, args.moved_script)
    except (OSError, ValueError, KeyError, TypeError) as e:
        print(f"error: {e}", file=sys.stderr)
        return 2
    print("\n".join(lines))
    return 0 if passed else 1


def main(argv=None, **env_kw) -> int:
    argv = sys.argv[1:] if argv is None else argv
    if argv and argv[0] == "compare":
        return _compare_main(argv[1:])
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("-e", "--env", help="clio environment name")
    p.add_argument("--project", help="project.json")
    p.add_argument("--out", help="the file to write (default <workspace>/.creatio-env/<clioName>.json)")
    p.add_argument("--merge", action="store_true", help="collect merge evidence")
    p.add_argument("--bound-table", action="append", default=[], help="count this table in merge evidence")
    a = p.parse_args(argv)
    try:
        env = open_environment(a.env, a.project, **env_kw)
        project = json.loads(Path(a.project).read_text(encoding="utf-8-sig")) if a.project else {}
        conf, pkg = project.get("environment") or {}, project.get("package") or {}
        data = collect_merge(env, a.bound_table) if a.merge else collect(env, pkg.get("prefix") or "Usr", conf.get("customLayer"), conf.get("kind"))
        if a.out:
            out = Path(a.out)
        else:
            out = Path(pkg["workspace"] if pkg.get("workspace") else ".") / ".creatio-env" / f"{env.clio_name}.json"
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    except (ValueError, KeyError, FileNotFoundError, RuntimeError) as e:
        print(f"error: {e.args[0] if e.args else e}", file=sys.stderr)
        return 2
    print(f"merge fingerprint -> {out}" if a.merge else f"site {data['fingerprint'][:8]} -> {out}")
    return 0


if __name__ == "__main__":
    for _stream in (sys.stdout, sys.stderr):  # S33-T09: a Cyrillic caption must not need PYTHONIOENCODING
        if hasattr(_stream, "reconfigure"):
            _stream.reconfigure(encoding="utf-8")
    sys.exit(main())
