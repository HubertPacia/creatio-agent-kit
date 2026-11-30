#!/usr/bin/env python3
"""The capability fingerprint of a site: what it is, read once, written to `<workspace>/.creatio-env/<clioName>.json` (S55-T01).

    python fingerprint.py -e <env> [--out <file>]
    python fingerprint.py --project <project.json> [--out <file>]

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
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from creatio_schemas.environment import open_environment  # noqa: E402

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


def main(argv=None, **env_kw) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("-e", "--env", help="clio environment name")
    p.add_argument("--project", help="project.json")
    p.add_argument("--out", help="the file to write (default <workspace>/.creatio-env/<clioName>.json)")
    a = p.parse_args(argv)
    try:
        env = open_environment(a.env, a.project, **env_kw)
        project = json.loads(Path(a.project).read_text(encoding="utf-8-sig")) if a.project else {}
        conf, pkg = project.get("environment") or {}, project.get("package") or {}
        data = collect(env, pkg.get("prefix") or "Usr", conf.get("customLayer"), conf.get("kind"))
        if a.out:
            out = Path(a.out)
        else:
            out = Path(pkg["workspace"] if pkg.get("workspace") else ".") / ".creatio-env" / f"{env.clio_name}.json"
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    except (ValueError, KeyError, FileNotFoundError, RuntimeError) as e:
        print(f"error: {e.args[0] if e.args else e}", file=sys.stderr)
        return 2
    print(f"site {data['fingerprint'][:8]} -> {out}")
    return 0


if __name__ == "__main__":
    for _stream in (sys.stdout, sys.stderr):  # S33-T09: a Cyrillic caption must not need PYTHONIOENCODING
        if hasattr(_stream, "reconfigure"):
            _stream.reconfigure(encoding="utf-8")
    sys.exit(main())
