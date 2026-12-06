#!/usr/bin/env python3
"""A site restart and a process switched off or on, the way the Process Library does it.

    python site.py -e <env> restart [--wait 300] [--transport direct|clio]
    python site.py -e <env> process-off <ProcessName>  ProcessEngineService.svc/DisableProcess, read back from SysProcessDisabled
    python site.py -e <env> process-on <ProcessName>   EnableProcess

`restart` prints `... still starting (<n> s)` every 15 s while waiting. It prints `restarted in <n> s` on success.
If the wait expires (exit 1), the message suggests `restart --wait 600` or trying the site in a minute.
A restart is site-wide: tell whoever works on the site first.
`process-off` / `process-on` print `<Process> off|on (SysProcessDisabled rows: n)`, n counted from the table after the call (exit 1 when
the table disagrees with the verb). A name with several schema rows is an error naming the packages. Exit 2 on a usage error.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import time
from graphlib import CycleError, TopologicalSorter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from creatio_schemas.clio import Clio  # noqa: E402
from creatio_schemas.environment import open_environment  # noqa: E402
from creatio_schemas.records import quote  # noqa: E402
from creatio_schemas.transport import open_transport, transport_kind  # noqa: E402

SERVICE = "ServiceModel/ProcessEngineService.svc/"


def restart(env, wait: int = 300, clio_run=None, sleep=time.sleep, clock=time.monotonic, log=None) -> tuple[bool, str]:
    log = log or (lambda text: print(text, flush=True))
    start = clock()
    (clio_run or Clio(env.clio_name or "").run)(["restart-web-app", "-e", env.clio_name])
    original_timeout = env.timeout
    try:
        env.timeout = min(original_timeout, 15)
        return env.wait_until_up(start, wait, sleep, clock, log)
    finally:
        env.timeout = original_timeout


def switch(env, name: str, off: bool) -> tuple[bool, str]:
    if not re.fullmatch(r"\w+", name):
        raise ValueError(f"a process name is letters, digits and _: {name!r}")
    schemas = env.sql(f"""select s."Id", p."Name" as "Package" from "SysSchema" s left join "SysPackage" p on p."Id" = s."SysPackageId"
        where s."Name" = '{name}' and s."ManagerName" = 'ProcessSchemaManager'""")
    if not schemas:
        raise ValueError(f"no process schema named {name}")
    if len(schemas) > 1:
        raise ValueError(f"{name} has {len(schemas)} schema rows, in packages: " + ", ".join(sorted(str(r.get("Package")) for r in schemas)))
    schema_id = schemas[0]["Id"]
    r = env.post(f"{SERVICE}{'DisableProcess' if off else 'EnableProcess'}?sysSchemaId={schema_id}")
    if not r.ok:
        raise RuntimeError(f"{'DisableProcess' if off else 'EnableProcess'}: {r.error}")
    n = int(env.sql(f"""select count(*) as "n" from "SysProcessDisabled" where "SysSchemaId" = '{schema_id}'""")[0]["n"])
    return (n > 0) == off, f"{name} {'off' if off else 'on'} (SysProcessDisabled rows: {n})"


def _dependency_levels(env, package: str, action: str, names: set[str]) -> dict[str, tuple[int, int]]:
    """Calculate changed levels for the proposed dependency graph before writing it."""
    rows = env.sql(
        'select p."Name" as "Package", p."Id" as "Id", p."HierarchyLevel" as "Level", '
        'd."Name" as "Dependency", x."DependOnPackageId" as "DependencyId" '
        'from "SysPackage" p left join "SysPackageDependency" x on p."Id" = x."SysPackageId" '
        'left join "SysPackage" d on d."Id" = x."DependOnPackageId"'
    )
    graph, dependents, levels, ids = {}, {}, {}, {}
    for row in rows:
        name, dependency = row["Package"], row["Dependency"]
        if ids.setdefault(name, row["Id"]) != row["Id"]:
            raise ValueError(f"cannot recalculate HierarchyLevel: ambiguous package {name}")
        graph.setdefault(name, set())
        levels[name] = row["Level"]
        if dependency is not None:
            graph[name].add(dependency)
            dependents.setdefault(dependency, set()).add(name)
        elif row["DependencyId"] is not None:
            raise ValueError(f"cannot recalculate HierarchyLevel: {name} has a missing dependency")

    missing = (names | {package}) - graph.keys()
    if missing:
        raise ValueError(f"cannot recalculate HierarchyLevel: missing packages {', '.join(sorted(missing))}")
    if action == "add":
        graph[package].update(names)
    else:
        graph[package].difference_update(names)

    affected, pending = {package}, [package]
    while pending:
        above = dependents.get(pending.pop(), set()) - affected
        affected.update(above)
        pending.extend(above)

    changes = {}
    try:
        order = TopologicalSorter({name: graph[name] & affected for name in sorted(affected)}).static_order()
        for name in order:
            old = int(levels[name])
            new = 1 + max((int(levels[dependency]) for dependency in graph[name]), default=-1)
            levels[name] = new
            if old != new:
                changes[name] = (old, new)
    except CycleError as exc:
        raise ValueError(f"cannot recalculate HierarchyLevel: dependency cycle involving {', '.join(exc.args[1])}") from exc
    except (TypeError, ValueError) as exc:
        raise ValueError(f"cannot recalculate HierarchyLevel for {name}: invalid existing level") from exc
    return changes


def apply_dependencies(env, package: str, descriptor: Path, clio_run=None) -> tuple[bool, str]:
    """Reconcile the installed dependency names with a package descriptor."""
    data = json.loads(descriptor.read_text(encoding="utf-8-sig"))["Descriptor"]
    if data["Name"] != package:
        raise ValueError(f"descriptor does not belong to {package}")
    wanted = {item["Name"] for item in (data.get("DependsOn") or [])}
    if any(not re.fullmatch(r"[\w .-]+", name) for name in wanted | {package}) or package in wanted:
        raise ValueError("invalid package dependency names")
    sql = (
        'select d."Name" as "Name" from "SysPackage" p '
        'left join "SysPackageDependency" x on p."Id" = x."SysPackageId" '
        'left join "SysPackage" d on d."Id" = x."DependOnPackageId" '
        f"""where p."Name" = '{package}'"""
    )

    def read():
        rows = env.sql(sql)
        if not rows:
            raise ValueError(f"package {package} is absent from the site")
        return {row["Name"] for row in rows if row["Name"] is not None}

    messages = []
    before = read()
    if before == wanted:
        after = before
    else:
        run = clio_run or Clio(env.clio_name).run
        for action, names in (("add", wanted - before), ("remove", before - wanted)):
            if names:
                names_sql = ", ".join(f"'{name}'" for name in sorted(names))
                args = [f"{action}-package-dependency", "--package-name", package,
                        "--dependencies", ",".join(sorted(names)), "-e", env.clio_name]
                try:
                    output = run(args) or ""
                    if "[ERR]" in output or "Unable to change" in output:
                        raise RuntimeError(output)
                except RuntimeError as exc:
                    if not re.search(r"Unable to change.*created by third-party publisher or installed from the file archive",
                                     str(exc), re.I | re.S):
                        raise
                    if action == "add":
                        statement = (
                            'insert into "SysPackageDependency" ("SysPackageId", "DependOnPackageId") '
                            'select p."Id", d."Id" from "SysPackage" p cross join "SysPackage" d '
                            f"""where p."Name" = '{package}' and d."Name" in ({names_sql}) """
                            'and not exists (select 1 from "SysPackageDependency" x '
                            'where x."SysPackageId" = p."Id" and x."DependOnPackageId" = d."Id")'
                        )
                    else:
                        statement = (
                            'delete from "SysPackageDependency" where "SysPackageId" = '
                            f"""(select "Id" from "SysPackage" where "Name" = '{package}') """
                            'and "DependOnPackageId" in '
                            f'(select "Id" from "SysPackage" where "Name" in ({names_sql}))'
                        )
                    changes = _dependency_levels(env, package, action, names)
                    if changes:
                        values = ", ".join(f"({quote(name)}, {new})" for name, (_, new) in sorted(changes.items()))
                        statement = (
                            f'with dependency_change as ({statement}) '
                            'update "SysPackage" p set "HierarchyLevel" = levels.level '
                            f'from (values {values}) levels(name, level) where p."Name" = levels.name'
                        )
                    env.sql_exec(statement)
                    messages.append(f"sql fallback: {action} {package}: {', '.join(sorted(names))}")
                    if changes:
                        messages.append("HierarchyLevel changed: " + ", ".join(
                            f"{name} {old} -> {new}" for name, (old, new) in sorted(changes.items())
                        ))
        after = read()
    summary = json.dumps({"package": package, "before": sorted(before), "after": sorted(after)})
    return after == wanted, "\n".join([*messages, summary])


def main(argv=None, **env_kw) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("-e", "--env", help="clio environment name")
    p.add_argument("--project", help="project.json")
    sub = p.add_subparsers(dest="verb", required=True)
    restart_parser = sub.add_parser("restart")
    restart_parser.add_argument("--wait", type=int, default=300, help="seconds to wait for the site (default 300)")
    restart_parser.add_argument("--transport", choices=("direct", "clio"), help="site adapter (default: project's transport, else clio)")
    for verb in ("process-off", "process-on"):
        sub.add_parser(verb).add_argument("process")
    depends = sub.add_parser("depends").add_subparsers(dest="action", required=True)
    apply = depends.add_parser("apply")
    apply.add_argument("package")
    apply.add_argument("--from", dest="descriptor", required=True, type=Path)
    a = p.parse_args(argv)
    try:
        env = open_environment(a.env, a.project, **{k: v for k, v in env_kw.items() if k in ("opener", "clio_run", "timeout")})
        if a.verb == "restart":
            timing = {k: v for k, v in env_kw.items() if k in ("sleep", "clock")}
            if transport_kind(a.project, a.transport) == "direct":
                via = open_transport(Clio(env.clio_name) if env.clio_name else None, "direct", environment=env)
                result = via.restart(a.wait, **timing, log=lambda line: print(line, flush=True))
                ok, line = result.ok, result.output
            else:
                ok, line = restart(env, a.wait, **timing, clio_run=env_kw.get("restart_run"))
        elif a.verb == "depends":
            ok, line = apply_dependencies(env, a.package, a.descriptor)
        else:
            ok, line = switch(env, a.process, a.verb == "process-off")
    except (ValueError, KeyError, FileNotFoundError, RuntimeError) as e:
        print(f"error: {e.args[0] if e.args else e}", file=sys.stderr)
        return 2
    print(line)
    return 0 if ok else 1


if __name__ == "__main__":
    for _stream in (sys.stdout, sys.stderr):  # S33-T09: a Cyrillic caption must not need PYTHONIOENCODING
        if hasattr(_stream, "reconfigure"):
            _stream.reconfigure(encoding="utf-8")
    sys.exit(main())
