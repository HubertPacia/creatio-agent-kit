"""The boundary between the domain tools and a site (S57-T01): the `Transport` protocol, the clio and the direct adapters, and
the `Mutation` a write answers with.

    succeeded     the site said it was done
    failed        the site (or clio) said it was not done
    not_started   nothing reached the site: clio did not run, or an explicit refusal before any write (`safe_to_retry`)
    unknown       the answer did not arrive (a timeout, a dropped connection): the write may have happened - reconcile, never retry

A POST to a service (`call`) and a process start (`run_process`) are writes too (S64-T02): an `unknown` one is decided by its
postcondition - the run's `SysProcessLog` row, or the caller's `check` - never by a second request; the journal gets one
`mutation` line: the adapter, the state, the postcondition (`effect unknown` for a failure after the request left).

The adapter comes from `--transport`, else project.json `environment.transport`, else `clio`. The direct adapter does over HTTP
what `Environment` already does (services, processes) and hands the rest to clio until S57-T03 switches an operation.
"""

from __future__ import annotations

import json
import re
import time
import uuid
from datetime import datetime, timedelta, timezone
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol

STATES = ("succeeded", "failed", "not_started", "unknown")
KINDS = ("clio", "direct")
# no answer: the request may have been carried out on the site
LOST = re.compile(r"timed? ?out|timeout|task was cancell?ed|connection (?:was )?(?:reset|closed|aborted)|forcibly closed|did not answer", re.I)
# an explicit refusal before any write: P-9.9's busy compiler, an option this clio does not know
REFUSED = re.compile(r"another compilation is in progress|Option '[^']+' is unknown|actively refused|connection refused|^login to .+ refused", re.I)
RECONCILE_WAIT_S, RECONCILE_POLL_S = 90, 5  # a run's SysProcessLog row shows once the engine commits it (live: at its end, not at its start)
CLOCK_SKEW_S = 60  # how far the site's clock may lag this machine's when a lost process start is looked up by its start time


@dataclass
class Mutation:
    """The outcome of one write on a site; `output` is clio's answer, or the whole failure text."""

    operation: str
    state: str = "succeeded"
    output: str = ""
    safe_to_retry: bool = False
    ms: int = 0
    operation_id: str = field(default_factory=lambda: str(uuid.uuid4()))
    request: str = ""  # the service path or the process name
    via: str = ""  # the adapter that executed it
    postcondition: str = ""
    reconciled: bool = False

    @property
    def ok(self) -> bool:
        return self.state == "succeeded"

    @property
    def line(self) -> str:
        """The journal line: id, operation, state, adapter, request, postcondition."""
        state = self.state + (" (reconciled)" if self.reconciled else "")
        return f"mutation {self.operation_id} {self.operation} {state} via {self.via} {self.request}" + (
            f"; {self.postcondition}" if self.postcondition else "")


class Transport(Protocol):
    """What the kit does on a site; a write answers a `Mutation`, a read its value (and raises on failure)."""

    name: str

    def info(self) -> dict: ...
    def push_package(self, path: Path, name: str | None = None) -> Mutation: ...
    def compile_package(self, name: str, wait: bool = True) -> Mutation: ...
    def compilation_log(self) -> str: ...
    def pull_package(self, name: str, into: Path) -> Mutation: ...
    def sql(self, text: str, write: bool = False) -> list[dict] | Mutation: ...
    def call(self, method: str, path: str, body: Any = None, check=None) -> Any: ...  # a GET's Response, else a Mutation
    def run_process(self, name: str, params: dict | None = None, results: list[str] | None = None) -> dict: ...  # with "mutation"
    def restart(self) -> Mutation: ...
    def manage_user(self, args: list[str]) -> Mutation: ...
    def update_page(self, args: list[str]) -> Mutation: ...


class ClioTransport:
    """Every operation as the clio command the kit always ran; `log` gets one call-log line per call."""

    name = "clio"

    def __init__(self, clio, log=None):
        self.clio, self.env, self.log = clio, getattr(clio, "env", None), log or (lambda line: None)

    def _note(self, operation_id: str, operation: str, state: str, ms: int) -> None:
        self.log(f"  transport {operation_id} {operation} {state} {ms} ms")

    def _read(self, operation: str, call):
        began, operation_id, state = time.monotonic(), str(uuid.uuid4()), "failed"
        try:
            result, state = call(), "succeeded"
            return result
        finally:
            self._note(operation_id, operation, state, int((time.monotonic() - began) * 1000))

    def _mutate(self, operation: str, call) -> Mutation:
        began, m = time.monotonic(), Mutation(operation)
        try:
            m.output = call() or ""
        except (RuntimeError, OSError) as exc:
            m.output = text = str(exc)
            if isinstance(exc, OSError) or text.startswith("could not run clio"):
                m.state = "not_started"
            elif REFUSED.search(text):
                m.state, m.safe_to_retry = "not_started", True
            else:
                m.state = "unknown" if LOST.search(text) else "failed"
        m.ms = int((time.monotonic() - began) * 1000)
        self._note(m.operation_id, operation, m.state, m.ms)
        return m

    def _settle(self, m: Mutation, request: str, check=None, via: str | None = None) -> Mutation:
        """Decide an `unknown` by `check()` (what the write was to produce, or "" when absent), never by a second request; journal it."""
        m.request, m.via = request, via or self.name
        if m.state == "unknown" and check is not None:
            try:
                found = check()
            except (RuntimeError, OSError, ValueError) as exc:
                m.postcondition = f"not reconciled: {exc}"
            else:
                if found:
                    m.state, m.reconciled, m.postcondition = "succeeded", True, str(found)
                else:
                    m.postcondition = "postcondition not found"
        if m.state == "unknown":
            m.postcondition = f"{m.postcondition or 'no postcondition to check'}; check the site before running it again"
        elif m.state == "failed":
            m.postcondition = "effect unknown"
        elif m.state == "not_started":
            m.postcondition = "nothing sent"
        self.log("  " + m.line)
        return m

    def info(self) -> dict:
        return {"transport": self.name, "clio": self.clio.version()}

    def push_package(self, path: Path, name: str | None = None) -> Mutation:
        path = Path(path)
        return self._mutate("push-pkg", lambda: self.clio.run(["push-pkg", name or path.name, "-e", self.env], cwd=path.parent))

    def compile_package(self, name: str, wait: bool = True) -> Mutation:
        return self._mutate("compile-package", lambda: self.clio.run(["compile-package", name, "-e", self.env, *(["--wait"] if wait else [])]))

    def compilation_log(self) -> str:
        return self._read("last-compilation-log", lambda: self.clio.run(["last-compilation-log", "-e", self.env]))

    def pull_package(self, name: str, into: Path) -> Mutation:
        return self._mutate("pull-pkg", lambda: self.clio.run(["pull-pkg", name, "-e", self.env, "--unzip", "true"], cwd=Path(into)))

    def sql(self, text: str, write: bool = False) -> list[dict] | Mutation:
        if write:
            return self._mutate("sql", lambda: self.clio.execute_sql(text))
        return self._read("sql", lambda: self.clio.execute_sql_rows(text))

    def call(self, method: str, path: str, body: Any = None, check=None) -> Mutation:
        if method.upper() != "POST":
            raise NotImplementedError("clio call-service posts only: --transport direct for another method")
        m = self._mutate("call", lambda: json.dumps(self.clio.call_service(path, {} if body is None else body)))
        m.postcondition = "answered" if m.ok else ""
        return self._settle(m, f"POST {path}", check)

    def run_process(self, name: str, params: dict | None = None, results: list[str] | None = None) -> dict:
        raise NotImplementedError("processes run over HTTP: --transport direct (or Environment.run_process)")

    def restart(self) -> Mutation:
        return self._mutate("restart-web-app", lambda: self.clio.run(["restart-web-app", "-e", self.env]))

    def manage_user(self, args: list[str]) -> Mutation:
        return self._mutate("manage-user", lambda: self.clio.run(["manage-user", *args, "-e", self.env]))

    def update_page(self, args: list[str]) -> Mutation:
        return self._mutate("update-page", lambda: self.clio.run(["update-page", *args, "-e", self.env]))


class DirectTransport:
    """Platform HTTP operations with clio compatibility for the remaining operations."""

    name = "direct"

    def __init__(self, environment, fallback: ClioTransport):
        self._environment, self.fallback = environment, fallback  # an Environment, or a callable that opens one when first used

    @property
    def environment(self):
        if callable(self._environment):
            self._environment = self._environment()
        return self._environment

    def __getattr__(self, attr: str):
        return getattr(self.fallback, attr)  # shortcut: the operations T03 has not switched go through clio, one switch at a time

    def info(self) -> dict:
        return {**self.fallback.info(), "transport": self.name}

    def _write(self, operation: str, send) -> Mutation:
        """`send()` as a mutation; an OSError after the request left (a read timeout, a reset) is a lost answer, not nothing sent."""
        def guarded():
            try:
                return send()
            except OSError as exc:
                raise RuntimeError(f"{operation}: the site did not answer ({exc})") from exc

        return self.fallback._mutate(operation, guarded)

    def call(self, method: str, path: str, body: Any = None, check=None) -> Any:
        """A GET's Response; any other method a Mutation (`output` the answer text) that `check()` reconciles when the answer is lost."""
        method = method.upper()
        if method == "GET":
            return self.fallback._read("call", lambda: self.environment.request(method, path, body))
        status = []

        def send():
            r = self.environment.request(method, path, body)
            status.append(r.status)
            return self.environment._need(r, f"{method} {path}").text

        m = self._write("call", send)
        m.postcondition = f"HTTP {status[0]}" if m.ok else ""
        return self.fallback._settle(m, f"{method} {path}", check, self.name)

    def run_process(self, name: str, params: dict | None = None, results: list[str] | None = None) -> dict:
        """The engine's answer (`Environment.run_process`) and its `mutation`; a lost answer is decided by the run's `SysProcessLog` row."""
        since = (datetime.now(timezone.utc) - timedelta(seconds=CLOCK_SKEW_S)).strftime("%Y-%m-%dT%H:%M:%SZ")
        run = {"process": name, "processId": "", "success": False, "error": None, "results": {}}

        def send():
            run.update(self.environment.run_process(name, params, results))
            return f"processId {run['processId'] or '-'}"

        def started() -> str:
            deadline = time.monotonic() + RECONCILE_WAIT_S
            while True:
                rows = self.fallback._read("SysProcessLog", lambda: self.environment.odata(
                    "SysProcessLog", ("Id", "StartDate"), filter=f"SysSchema/Name eq '{name.replace(chr(39), chr(39) * 2)}' and StartDate ge {since}",
                    expand="Status($select=Name)"))
                if rows or time.monotonic() >= deadline:
                    break
                time.sleep(RECONCILE_POLL_S)
            if len(rows) > 1:
                raise RuntimeError(f"{len(rows)} runs of {name} since {since}: which one is this start cannot be told")
            if not rows:
                return ""
            run.update(processId=rows[0]["Id"], success=True, error=None)
            return f"SysProcessLog {rows[0]['Id']} {(rows[0].get('Status') or {}).get('Name') or ''}".rstrip()

        m = self._write("run-process", send)
        if m.ok and not run["success"]:
            m.state, m.output = "failed", run["error"] or "not started"
        m.postcondition = m.output if m.ok else ""
        self.fallback._settle(m, name, started, self.name)
        if not m.ok:
            run.update(success=False, error=run["error"] or m.output)
        return {**run, "mutation": m}

    def packages(self, where: str) -> list[dict]:
        return self.fallback._read("SysPackage", lambda: self.environment.odata(
            "SysPackage", ("Id", "Name", "UId", "Version", "ModifiedOn"), filter=where))

    def schemas(self, package_uid: str, fields=("Name", "UId", "SysPackageId", "ModifiedOn"), where: str = "") -> list[dict]:
        packages = self.packages(f"UId eq {uuid.UUID(str(package_uid))}")
        if not packages:
            return []
        scope = " or ".join(f"SysPackage/Id eq {uuid.UUID(row['Id'])}" for row in packages)
        return self.fallback._read("SysSchema", lambda: self.environment.odata(
            "SysSchema", fields, filter=f"({scope}) and ({where})" if where else scope, orderby="Name,Id"))

    def compilation_history(self, after: str | None = None, top: int | None = None) -> list[dict]:
        rows = self.fallback._read("CompilationHistory", lambda: self.environment.odata(
            "CompilationHistory", ("ProjectName", "CreatedOn", "Result"),
            filter=f"CreatedOn gt {after}" if after else None, top=top,
            orderby="CreatedOn" if after else "CreatedOn desc"))
        return [{"project": row["ProjectName"], "at": row["CreatedOn"], "ok": row["Result"]} for row in rows]

    def process_log(self, process_id: str, zone: str | None = None) -> dict | None:
        from .runs import _run

        rows = self.fallback._read("SysProcessLog", lambda: self.environment.odata(
            "SysProcessLog", ("Id", "Name", "ErrorDescription", "StartDate", "CompleteDate", "OwnerId"),
            filter=f"Id eq {uuid.UUID(process_id)}", top=1,
            expand="Status($select=Name),SysSchema($select=Name)"))
        if not rows:
            return None
        row = rows[0]
        return _run({**row, "Status": (row.get("Status") or {}).get("Name"),
                     "Process": (row.get("SysSchema") or {}).get("Name")}, zone)

    def compilation_log(self) -> str:
        def read():
            env = self.environment
            result = env._need(env.get("api/ConfigurationStatus/GetLastCompilationResult"), "compilation log").json()
            if not isinstance(result, dict) or "buildResult" not in result:
                raise RuntimeError("unexpected compilation result")
            errors = result.get("errors") or []
            succeeded = result["buildResult"] in (0, 2) and not errors
            summary = f"Finished building project: Configuration Errors: {len(errors)} Succeeded: {succeeded}"
            lines = [f"{e.get('fileName', '')}: error {e.get('code', '')}: {e.get('message', '')}"
                     if isinstance(e, dict) else str(e) for e in errors]
            return "\n".join([*lines, summary])

        return self.fallback._read("last-compilation-log", read)

    def restart(self, wait: int = 120, sleep=time.sleep, clock=time.monotonic, log=None) -> Mutation:
        env = self.environment
        original_timeout = env.timeout
        start = clock()
        method = "RestartApp" if env.net_core else "UnloadAppDomain"

        def send():
            env.login()
            try:
                env._need(env.post(f"ServiceModel/AppInstallerService.svc/{method}"), method)
            except OSError as exc:
                raise RuntimeError(f"{method}: connection closed ({exc})") from exc

        mutation = self.fallback._mutate("restart-web-app", send)
        if mutation.state not in ("succeeded", "unknown"):
            return mutation
        try:
            env.timeout = min(original_timeout, 15)
            up, message = env.wait_until_up(start, wait, sleep, clock, log or self.fallback.log, refresh_session=True)
            if mutation.ok:
                mutation.state = "succeeded" if up else "unknown"
                mutation.output = message
            else:
                mutation.output = f"restart outcome unknown: {mutation.output}; {message}"
            mutation.ms = int((clock() - start) * 1000)
            return mutation
        finally:
            env.timeout = original_timeout


def transport_kind(project: Path | str | None = None, given: str | None = None) -> str:
    """`given`, else project.json `environment.transport`, else `clio`."""
    kind = given or ((json.loads(Path(project).read_text(encoding="utf-8-sig")).get("environment") or {}).get("transport") if project else None) or "clio"
    if kind not in KINDS:
        raise ValueError(f"transport {kind!r}: one of {', '.join(KINDS)}")
    return kind


def open_transport(clio, kind: str | None = None, project: Path | str | None = None, log=None, environment=None):
    """The adapter for a clio environment; `environment` (an Environment) is for tests, else it is opened when first needed."""
    side = ClioTransport(clio, log)
    if transport_kind(project, kind) == "clio":
        return side
    if environment is None:
        from .environment import open_environment
        return DirectTransport(lambda: open_environment(clio.env, str(project) if project else None), side)
    return DirectTransport(environment, side)
