#!/usr/bin/env python3
"""Start a business process on an environment (ProcessEngineService.svc/RunProcess) and print its result parameters.

    python proc-run.py -e <env> UsrOrder_Process OrderId=<guid> Quantity=3 --result Total --result Status

A value is sent as JSON when it parses as JSON (numbers, true/false, null), otherwise as text. After the results the
run's `SysProcessLog` row is printed (status, start, end, error; `--no-log` skips it). The start is a mutation: its `mutation` line
says succeeded, failed (effect unknown), not_started or unknown; a lost answer is decided by the run's `SysProcessLog` row, never by a second start.
Exit 1 when the engine did not run the process or its log is not completed; 2 on a usage error.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from creatio_schemas.environment import open_environment  # noqa: E402
from creatio_schemas.clio import Clio  # noqa: E402
from creatio_schemas.records import zone_of  # noqa: E402
from creatio_schemas.runs import render_log  # noqa: E402
from creatio_schemas.transport import open_transport, transport_kind  # noqa: E402


def value_of(text: str):
    try:
        return json.loads(text)
    except ValueError:
        return text


def main(argv=None, **env_kw) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("process")
    p.add_argument("params", nargs="*", metavar="Param=value")
    p.add_argument("--result", action="append", default=[], metavar="Name", help="a result parameter to read back")
    p.add_argument("-e", "--env", help="clio environment name")
    p.add_argument("--project", help="project.json")
    p.add_argument("--transport", choices=("clio", "direct"), help="process log adapter (default: project's transport, else clio)")
    p.add_argument("--no-log", action="store_true", help="do not read SysProcessLog (an environment without its clio name)")
    a = p.parse_args(argv)
    try:
        bad = [x for x in a.params if "=" not in x]
        if bad:
            raise ValueError(f"expected Param=value, got {bad[0]!r}")
        params = {k: value_of(v) for k, v in (x.split("=", 1) for x in a.params)}
        env = open_environment(a.env, a.project, **env_kw)
        kind = transport_kind(a.project, a.transport)
        run = open_transport(None, "direct", environment=env).run_process(a.process, params, a.result)
    except (ValueError, KeyError, FileNotFoundError, RuntimeError) as e:
        print(f"error: {e.args[0] if e.args else e}", file=sys.stderr)
        return 2
    print(f"{a.process}: ok  processId {run['processId'] or '-'}" if run["success"] else f"{a.process}: FAILED {run['error']}")
    print(run["mutation"].line)
    for name in a.result:
        print(f"  {name} = {json.dumps(run['results'].get(name), ensure_ascii=False)}")
    log = None
    if run["processId"] and not a.no_log:
        try:
            reader = env
            if kind == "direct":
                reader = open_transport(Clio(env.clio_name) if env.clio_name else None, kind, environment=env)
            log = reader.process_log(run["processId"], zone_of(a.project))
        except (ValueError, RuntimeError) as e:
            print(f"log: not read - {e.args[0] if e.args else e}")
        else:
            print(render_log(log, run["processId"]))
    return 0 if run["success"] and (log is None or log["state"] == "completed") else 1


if __name__ == "__main__":
    for _stream in (sys.stdout, sys.stderr):  # S33-T09: a Cyrillic caption must not need PYTHONIOENCODING
        if hasattr(_stream, "reconfigure"):
            _stream.reconfigure(encoding="utf-8")
    sys.exit(main())
