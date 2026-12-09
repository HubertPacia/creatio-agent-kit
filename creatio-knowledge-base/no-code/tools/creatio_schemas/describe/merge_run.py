"""`merge-run` (S27-T04): steps 2-8 of the package-merge procedure as one command with an evidence folder.

    merge_run(workspace, child, parent, evidence, env_name, apply=False, resume=False, engines=None) -> (text, exit code)

plan -> backups -> tests and snapshots before -> merge and push -> application removal -> compare and tests after. The first stop, red case or difference ends the run with exit 1; a rehearsal
(no `apply`) ends after the snapshots, `paused` (exit 3) waits for `resume`. Every step leaves its file in the evidence folder.
`Engines` holds the five things that touch the outside world (the test utility, push, snapshot, merge, cases); the tests replace them.
"""

from __future__ import annotations

import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from urllib.parse import urlsplit
from uuid import uuid4

PAUSED = "paused.txt"
PENDING = "push-pending.txt"
APPLICATION_PENDING = "application-pending.txt"
PROOF_PENDING = "proof-pending.txt"
PENDING_TEXT = "dependency or push step pending; rerun with --continue"
COUNTS = re.compile(r"Cases:\s*(\d+)\s+passed:\s*(\d+)\s+failed:\s*(\d+)")
TOOLS = Path(__file__).resolve().parents[2]
TIERS = {"integration": ("integration", "ProcessCases"), "e2e": ("e2e", "Cases")}


class Stop(Exception):
    """The run ends here; the message is the last line."""


class PackageDeleteRefused(RuntimeError):
    """The child package needs manual removal before the run can continue."""


class Engines:
    """What the run calls. A subclass in a test returns canned answers."""

    def __init__(self, workspace: Path, env_name: str, tests_root: Path | str | None = None):
        self.workspace, self.env_name = Path(workspace), env_name
        self.tests_root = Path(tests_root or os.environ.get("CREATIO_TESTS_ROOT") or TOOLS.parents[2] / "automatic-creatio-tests")
        self._env = None
        self.layer_cache: dict[str, dict[str, list[dict]]] = {}
        self.push_flags: list[str] = []

    @property
    def env(self):
        if self._env is None:
            from ..environment import open_environment
            self._env = open_environment(self.env_name)
        return self._env

    def validate_tests_root(self) -> None:
        path = self.tests_root / "Configuration" / "creatio.env.config.json"
        data = json.loads(path.read_text(encoding="utf-8-sig"))
        url = next((value for key, value in data.items() if key.lower() == "baseurl"), "")
        host = urlsplit(url).hostname
        if not host or host != urlsplit(self.env.url).hostname:
            raise Stop(f"stop: tests root points at {host or '(unknown host)'}, not at the site")

    def merge_package(self, child: str, parent: str, apply: bool, decisions: Path | str | None = None) -> tuple[str, int]:
        from .package_merge import merge_package
        if decisions is not None:
            from .package_merge import _decisions
            if any(key.startswith("proof:") for key in _decisions(decisions)):
                entries = json.loads(Path(decisions).read_text(encoding="utf-8-sig"))
                with tempfile.TemporaryDirectory() as folder:
                    filtered = Path(folder) / "decisions.json"
                    _json(filtered, [entry for entry in entries if not entry["id"].startswith("proof:")])
                    return merge_package(self.workspace, child, parent, self.env, apply, decisions=filtered, proof=True,
                                         layer_cache=self.layer_cache)
        return merge_package(self.workspace, child, parent, self.env, apply, decisions=decisions, proof=True,
                             layer_cache=self.layer_cache)

    def backup(self, packages: list[str], out: Path, *, database: bool) -> tuple[int, str]:
        pipeline = TOOLS.parents[2] / "ci-cd" / "pipeline.py"
        cmd = [sys.executable, str(pipeline), "backup", "-e", self.env_name, "--out", str(out)]
        if database:
            cmd.append("--db")
            project = self.workspace / "project.json"
            if project.is_file():
                cmd.extend(["--project", str(project)])
        else:
            cmd.extend(["--package", ",".join(packages)])
        run = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=3600)
        return run.returncode, (run.stdout or "") + (run.stderr or "")

    def cases(self, child: str, out: Path) -> list[str]:
        from ..cases import cases_from_package
        from .merge import _context
        return cases_from_package(_context(self.workspace).folders[child], out, self.env)

    def prepare_proof(self, child: str, parent: str, plan: str, cases: Path) -> dict:
        from ..cases import smoke_case
        from ..classicui.schema import ClassicSchema
        from ..data.binding import DataBinding
        from ..page.fold import folded_page_file
        from ..page.schema import PageSchema
        from ..process.catalog import short_type
        from ..process.schema import SIGNAL_KEYS, SIGNAL_MODES, ProcessSchema
        from ..sqlscript import SqlScript
        from .merge import CLIENT, _context, layers_in_order

        rows = [line.split() for line in plan.splitlines()]
        items = [(row[1], row[2]) for row in rows if len(row) >= 3 and row[0] in ("layer", "move")]
        folders = _context(self.workspace).folders
        package = folders[child]
        bindings = [b for p in (parent, child) for b in DataBinding.all(folders[p])]
        proof = {"tables": sorted({b.schema_name for b in bindings}),
                 "scripts": [SqlScript(package, name).uid for kind, name in items if kind == "sql"],
                 "packages": sorted({parent, child} | {row[1].rstrip(":") for row in rows if row and row[0] == "depends"}),
                 "signals": {}, "timers": []}
        for kind, name in dict.fromkeys(items):
            if kind in ("page", "classic"):
                page, _ = folded_page_file(self.workspace, name, env=self.env)
                cls = ClassicSchema if kind == "classic" else PageSchema
                entity = next((entity for layer in reversed(layers_in_order(self.workspace, name, self.env, CLIENT))
                               if layer.folder is not None
                               and (entity := cls(layer.folder.parent.parent, name).entity)), None)
                if not entity:
                    raise Stop(f"stop: smoke {name}: record entity unavailable")
                path = cases / child / "pages" / f"{page['name']}.json"
                _json(path, page)
                case = cases / child / "e2e" / f"{name}-smoke.act"
                if not case.exists():
                    _write(case, smoke_case(path, self.env, entity))
            if kind == "process":
                proc = ProcessSchema(package, name)
                for element in proc.elements:
                    event = short_type(element)
                    if event == "ProcessSchemaStartTimerEvent" and name not in proof["timers"]:
                        proof["timers"].append(name)
                    if event == "ProcessSchemaStartSignalEvent":
                        keys = SIGNAL_KEYS[event]
                        if element.get(keys["record"]) and (element.get(keys["mode"]) or 0) & SIGNAL_MODES["added"]:
                            entity = proc.workspace.name_of(element.get(keys["entity"]))
                            if not entity:
                                raise Stop(f"stop: signal {name}: record entity unavailable")
                            proof["signals"][name] = entity
        return proof

    def fingerprint(self, tables: list[str]) -> dict:
        from env.fingerprint import collect_merge
        return collect_merge(self.env, tables)

    def expected_dependencies(self, child: str, proof: dict, plan: str) -> dict:
        removed = not any(line.startswith("skipped ") for line in plan.splitlines())
        return {package: [] if package == child and removed else self.descriptor_depends(package)
                for package in proof["packages"]}

    def process_proof(self, cases: Path, folder: Path, proof: dict) -> tuple[dict, tuple[int, int, str]]:
        from ..cases import signal_case, signal_runs
        from ..runs import process_timers

        fixtures = {name: (entity, str(uuid4())) for name, entity in proof["signals"].items()}
        created = []
        try:
            for name, (entity, uid) in fixtures.items():
                path = folder / "signal-cases" / f"{name}-signal.act"
                _write(path, signal_case(self.env, entity, uid))
                created.append((entity, uid))
            result = self.run_tests(cases, folder / "integration", "integration",
                                    extras=[folder / "signal-cases" / f"{name}-signal.act" for name in fixtures])
            signals = {name: signal_runs(self.env, name, f"{entity}:{uid}")
                       for name, (entity, uid) in fixtures.items()} if not result[1] else {}
        finally:
            for entity, uid in created:
                if self.env.odata(entity, ["Id"], filter=f"Id eq {uid}", top=1):
                    self.env.odata_delete(entity, uid)
        timers = {name: sorted([[t["trigger"], t["cron"], t["cron_zone"]]
                                for t in process_timers(self.env, name) if t["group"]])
                  for name in proof["timers"]}
        return {"signals": signals, "timers": timers}, result

    def run_tests(self, root: Path, dest: Path, tier: str, *, extras=()) -> tuple[int, int, str]:
        """Run one tier in a temporary framework root with only the selected cases."""
        files = [(p, p.relative_to(root)) for p in sorted(root.rglob("*.act"))
                 if set(p.relative_to(root).parts[:-1]) & set(TIERS[tier])]
        files += [(p, Path(p.name)) for p in extras]
        if not files:
            return 0, 0, "(no cases)"
        with tempfile.TemporaryDirectory() as folder:
            staged = Path(folder)
            target = "ProcessCases" if tier == "integration" else "Cases"
            for path, relative in files:
                dest_path = staged / target / relative
                dest_path.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy(path, dest_path)
            for path in sorted(root.rglob("*.json")):
                parts = path.relative_to(root).parts[:-1]
                config = "pages" if "pages" in parts else "processes" if {"integration", "processes"}.intersection(parts) else None
                if config:
                    dest_path = staged / "Configuration" / config / path.name
                    dest_path.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy(path, dest_path)
            return self._run_staged(staged, dest)

    def _run_staged(self, root: Path, dest: Path) -> tuple[int, int, str]:
        """Runs every case under `root`; the report is copied to dest/report.*. -> (passed, failed, output)."""
        config = root / "Configuration"
        for d in ("Configuration/pages", "Configuration/processes", "Analysis"):  # the utility refuses a root without them
            (root / d).mkdir(parents=True, exist_ok=True)
        if not any((root / "Configuration/pages").glob("*.json")):  # the utility needs one page file even for backend cases only
            for f in sorted((self.tests_root / "Configuration/pages").glob("*.json"))[:1]:
                shutil.copy(f, root / "Configuration/pages" / f.name)
        secret = []  # the environment file holds a password: it is copied for the run and removed after it
        for f in (self.tests_root / "Configuration").glob("*.json"):
            if not (config / f.name).exists() and "example" not in f.name:
                config.mkdir(parents=True, exist_ok=True)
                if "env.config" in f.name:
                    secret.append(config / f.name)
                    data = json.loads(f.read_text(encoding="utf-8-sig"))
                    folders = {"casesfolders": ["Cases"], "processcasesfolders": ["ProcessCases"],
                               "pagesfolders": [], "analysisfolders": ["Analysis"]}
                    data = {key: value for key, value in data.items() if key.lower() not in folders}
                    _json(config / f.name, data | folders)
                else:
                    shutil.copy(f, config / f.name)
        before = set((root / "Reports").glob("*")) if (root / "Reports").is_dir() else set()
        exe = next((str(p) for c in ("Debug", "Release") if (p := self.tests_root / "src/CreatioAutoTests.Cli/bin" / c / "net8.0" /
                    ("creatio-tests.exe" if os.name == "nt" else "creatio-tests")).is_file()), None)
        cmd = [exe] if exe else ["dotnet", "run", "--project", str(self.tests_root / "src/CreatioAutoTests.Cli"), "--"]
        try:
            run = subprocess.run(cmd + ["--root", str(root), "--no-color"], cwd=root, capture_output=True, text=True, encoding="utf-8",
                                 errors="replace", timeout=3600)
        finally:
            for f in secret:
                f.unlink(missing_ok=True)
        out = (run.stdout or "") + (run.stderr or "")
        dest.mkdir(parents=True, exist_ok=True)
        for f in sorted((root / "Reports").glob("*")) if (root / "Reports").is_dir() else []:
            if f.is_file() and f not in before:
                shutil.copy(f, dest / ("report" + f.suffix))
        m = COUNTS.search(out) or COUNTS.search("".join(p.read_text(encoding="utf-8", errors="replace") for p in dest.glob("report.txt")))
        if not m:
            return 0, 1, out + "\n(no summary line in the output: the run did not finish)"
        failed = int(m.group(3)) or int(run.returncode != 0)  # a non-zero exit with no failed case is still red
        return int(m.group(2)), failed, out

    def snapshot(self, schema: str) -> list[str]:
        from ..integrity import snapshot
        return snapshot(self.workspace, schema, self.env)

    def push(self, package: str, *, bump_date: tuple[str, ...] = (), allow_removed: tuple[str, ...] = ()) -> tuple[int, str]:
        from .merge import _context
        folder = _context(self.workspace).folders[package]
        cmd = [sys.executable, str(TOOLS / "push" / "push.py"), str(folder), "-e", self.env_name, "--skip-drift", *self.push_flags]
        if allow_removed:
            cmd.extend(["--allow-removed", ",".join(allow_removed)])
        for name in bump_date:
            cmd.extend(["--bump-date", name])
        run = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=3600)
        return run.returncode, (run.stdout or "") + (run.stderr or "")

    def remove_application(self, child: str) -> str:
        from ..clio import Clio

        quoted = "'" + child.replace("'", "''") + "'"
        rows = self.env.sql(
            'select app."Name" as "application", p."Name" as "package" from "SysInstalledApp" app '
            'join "SysPackageInInstalledApp" link on link."SysInstalledAppId" = app."Id" '
            'join "SysPackage" p on p."Id" = link."SysPackageId" '
            'where app."Id" in (select x."SysInstalledAppId" from "SysPackageInInstalledApp" x '
            'join "SysPackage" c on c."Id" = x."SysPackageId" where c."Name" = ' + quoted + ')')
        if not rows:
            clio = Clio(self.env_name)
            unlocked = clio.run(["unlock-package", child, "-e", self.env_name])
            if "[ERR]" in unlocked:
                raise RuntimeError(unlocked)
            unlocked = "\n".join(unlocked.splitlines()[-8:])
            try:
                deleted = clio.run(["delete-pkg-remote", child, "-e", self.env_name])
                if "[ERR]" in deleted:
                    raise RuntimeError(deleted)
            except RuntimeError as exc:
                raise PackageDeleteRefused(f"unlock-package:\n{unlocked}\ndelete-pkg-remote:\n{exc}") from exc
            deleted = "\n".join(deleted.splitlines()[-10:])
            return f"unlock-package:\n{unlocked}\ndelete-pkg-remote:\n{deleted}"
        if len(rows) != 1 or rows[0]["package"] != child or not rows[0]["application"]:
            raise RuntimeError("expected one installed application containing only the child package")
        name = rows[0]["application"]
        matches = self.env.sql('select "Id" from "SysInstalledApp" where "Name" = '
                               + "'" + name.replace("'", "''") + "'")
        if len(matches) != 1:
            raise RuntimeError("the installed application name is ambiguous")
        return Clio(self.env_name).run(["uninstall-app-remote", name, "-e", self.env_name])

    def apply_dependencies(self, package: str, wanted: list[str] | None = None) -> tuple[int, str]:
        from .merge import _context

        def run(descriptor: Path) -> tuple[int, str]:
            cmd = [sys.executable, str(TOOLS / "env" / "site.py"), "-e", self.env_name,
                   "depends", "apply", package, "--from", str(descriptor)]
            result = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=3600)
            return result.returncode, (result.stdout or "") + (result.stderr or "")

        if wanted is None:
            return run(_context(self.workspace).folders[package] / "descriptor.json")
        with tempfile.TemporaryDirectory() as folder:
            descriptor = Path(folder) / "descriptor.json"
            _json(descriptor, {"Descriptor": {"Name": package, "DependsOn": [{"Name": name} for name in wanted]}})
            return run(descriptor)

    def external_redirects(self, child: str, parent: str, dependencies: dict) -> dict:
        from .merge import _context
        folders = _context(self.workspace).folders
        return {package: sorted((set(names) - {child}) | {parent})
                for package, names in dependencies.items()
                if package not in folders and child in names}

    def descriptor_depends(self, package: str) -> list[str]:
        """The names in the package folder's descriptor `DependsOn` (the merged one, after `apply`)."""
        from .merge import _context
        path = _context(self.workspace).folders[package] / "descriptor.json"
        return [x["Name"] for x in json.loads(path.read_text(encoding="utf-8-sig"))["Descriptor"].get("DependsOn") or []]

    def site_depends(self, package: str) -> list[str]:
        """The names the site's SysPackageDependency holds for the package: push-pkg does not update them."""
        quoted = "'" + package.replace("'", "''") + "'"
        rows = self.env.sql('select d."Name" as "Name" from "SysPackageDependency" x join "SysPackage" p on p."Id" = x."SysPackageId" '
                            'join "SysPackage" d on d."Id" = x."DependOnPackageId" where p."Name" = ' + quoted)
        return [r["Name"] for r in rows]

    def audit(self, page: str) -> list[str]:
        """The `pages.py audit --all` lines of a page, wherever the workspace holds it."""
        from ..page import PageSchema
        from ..page.audit import audit
        from .merge import _context
        for folder in _context(self.workspace).folders.values():
            if (folder / "Schemas" / page / f"{page}.js").is_file():
                return audit(PageSchema(folder, page), True)
        return ["(page not found in the workspace)"]

    def order(self, packages: list[str]) -> list[str]:
        """Lower first: the package that reaches fewer others."""
        from .merge import _context
        reach = _context(self.workspace).reach
        return sorted(packages, key=lambda p: (len(reach.get(p, ())), p))


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text if text.endswith("\n") else text + "\n", encoding="utf-8")


def _json(path: Path, data) -> None:
    _write(path, json.dumps(data, indent=2, sort_keys=True))


def _read_json(path: Path):
    return json.loads(path.read_text(encoding="utf-8"))


def _tests(engines: Engines, root: Path, folder: Path, label: str, proof: dict, say) -> dict:
    for path in sorted(root.rglob("rights-*.act")):
        for line in path.read_text(encoding="utf-8-sig").splitlines():
            if line.startswith("# stop: blocked:"):
                raise Stop(f"stop: rights {path.stem}: {line.removeprefix('# stop: ')}")
    say(f"tests {label} unit: skipped")
    counts = {}
    for tier in TIERS:
        dest = folder / tier
        if tier == "integration":
            process, (passed, failed, out) = engines.process_proof(root, folder, proof)
            _json(folder / "process.json", process)
        else:
            passed, failed, out = engines.run_tests(root, dest, tier)
        _write(dest / "run.txt", out)
        say(f"tests {label} {tier}: {passed} passed, {failed} failed")
        if failed:
            raise Stop(f"stop: tests {label} {tier}: {failed} red of {passed + failed} (see {label}/{tier}/report.*)")
        counts[tier] = passed
    if not sum(counts.values()):
        raise Stop(f"stop: tests {label}: no case ran - nothing proves the merge")
    _write(folder / "passed.txt", "\n".join(f"{tier}: {counts[tier]}" for tier in TIERS))
    return counts


def merge_run(workspace: Path | str, child: str, parent: str, evidence: Path | str, env_name: str, apply: bool = False,
              resume: bool = False, engines: Engines | None = None, *,
              decisions: Path | str | None = None, no_db_backup: bool = False, keep_app: bool = False,
              push_flags: str = "") -> tuple[str, int]:
    engines = engines or Engines(Path(workspace), env_name)
    engines.layer_cache = {}
    ev = Path(evidence).resolve()
    cases, before, after = ev / "cases", ev / "before", ev / "after"
    log: list[str] = []
    accepted, proof_failures = [], []

    def say(line: str) -> None:
        log.append(line)

    def assertion(stop_id: str, line: str) -> str:
        if proof_choices.get(stop_id) == "accept":
            accepted.append(stop_id)
            return f"decided {stop_id}: accept ({line})"
        proof_failures.append(stop_id)
        return f"stop: [{stop_id}] {line}"

    def audit_pages(folder: Path) -> None:
        pages = sorted({line.split()[2] for line in (ev / "plan.txt").read_text(encoding="utf-8").splitlines()
                        if len(line.split()) >= 3 and line.split()[0] in ("layer", "move") and line.split()[1] == "page"})
        if pages:
            _write(folder / "audit.txt", "\n".join(f"=== {p}\n" + "\n".join(engines.audit(p)) for p in pages))

    def external_redirects(plan: str, baseline: dict) -> dict:
        dependencies = baseline["dependencies"]
        if any(line.startswith("skipped ") for line in plan.splitlines()) or not any(
            child in names for names in dependencies.values()
        ):
            return {}
        return engines.external_redirects(child, parent, dependencies)

    def push_all(plan: str, done: list[str]) -> None:
        depends = list(dict.fromkeys(re.findall(r"^depends (\S+): DependsOn", plan, re.M)))
        evidence = []

        def mark(step: str) -> None:  # a confirmed step is written to the marker: a resume never repeats it
            done.append(step)
            _write(ev / PENDING, "\n".join([PENDING_TEXT, *done]))

        def reconcile(package: str, phase: str, wanted: list[str] | None = None) -> None:
            step = f"dependencies {phase} {package}"
            if step in done:
                evidence.append(f"=== {phase} {package}: confirmed by an earlier run")
                return
            rc, output = (engines.apply_dependencies(package) if wanted is None
                          else engines.apply_dependencies(package, wanted))
            evidence.append(f"=== {phase} {package}: exit {rc}\n{output}")
            _write(ev / "dependencies.log", "\n".join(evidence))
            if rc:
                raise Stop(f"stop: {phase} dependencies for {package} (dependencies.log)")
            mark(step)

        _write(ev / PENDING, "\n".join([PENDING_TEXT, *done]))
        reconcile(parent, "before")
        pushed, text = [], []
        regenerate = ()
        folded = tuple(dict.fromkeys(re.findall(r"^layer\s+\S+\s+(\S+)\s+->", plan, re.M)))
        retain_child = any(line.startswith("skipped ") for line in plan.splitlines())
        packages = [parent] + engines.order([pkg for pkg in depends if pkg != parent])
        if retain_child:
            packages.append(child)
        for pkg in packages:
            if f"push {pkg}" in done:
                text.append(f"=== {pkg}: confirmed by an earlier run")
                pushed.append(pkg)
                continue
            rc, out = engines.push(pkg, allow_removed=folded) if pkg == child else engines.push(pkg)
            text.append(f"=== {pkg}: exit {rc}\n{out}")
            _write(ev / "push.log", "\n".join(text))
            if rc:
                if pkg == parent and "push FAILED at compilation log" in out:
                    regenerate = folded
                if pkg != parent or not regenerate:
                    raise Stop(f"stop: push {pkg}: exit {rc} (push.log)")
            if not rc:
                mark(f"push {pkg}")
            pushed.append(pkg)
        if regenerate and "push bump-date" in done:
            text.append(f"=== {parent} (bump-date): confirmed by an earlier run")
        elif regenerate:
            rc, out = engines.push(parent, bump_date=regenerate)
            text.append(f"=== {parent} (bump-date): exit {rc}\n{out}")
            _write(ev / "push.log", "\n".join(text))
            if rc:
                raise Stop(f"stop: bump-date push {parent}: exit {rc} (push.log)")
            mark("push bump-date")
            pushed.append(parent)
        for pkg in depends:
            if pkg != parent:
                reconcile(pkg, "after")
        for package, wanted in sorted(external_redirects(plan, _read_json(before / "fingerprint.json")).items()):
            reconcile(package, "redirect", wanted)
        _write(ev / APPLICATION_PENDING, "application step pending")
        (ev / PENDING).unlink()
        say(f"push: {', '.join(pushed)}")

    def application(plan: str) -> bool:
        def pause(message: str, output: str) -> bool:
            _write(ev / "application.log", output)
            _write(ev / PAUSED, message)
            (ev / APPLICATION_PENDING).unlink()
            say(f"paused: {message}")
            return False

        if any(line.startswith("skipped ") for line in plan.splitlines()):
            output = f"application retained: {child} still contains skipped items"
        elif keep_app:
            message = f"remove {child} on the site, then rerun with --continue"
            return pause(message, message)
        else:
            try:
                output = engines.remove_application(child)
            except PackageDeleteRefused as exc:
                return pause(f"remove {child} on the site, then rerun with --continue (application.log)", str(exc))
            except RuntimeError as exc:
                _write(ev / "application.log", "\n".join(str(exc).splitlines()[-20:]))
                raise Stop(f"stop: application removal failed for {child} (application.log)") from exc
            output = f"child removed: {child}\n" + "\n".join(output.splitlines()[-20:])
        _write(ev / "application.log", output)
        say(output.splitlines()[0])
        return True

    def merge_package(apply: bool) -> tuple[str, int]:
        if decisions is None:
            return engines.merge_package(child, parent, apply)
        return engines.merge_package(child, parent, apply, decisions=decisions)

    try:
        from env.fingerprint import compare_merge
        from ..cases import compare_signal_runs
        from .package_merge import _decisions
        proof_choices = _decisions(decisions)
        for stop_id, choice in proof_choices.items():
            if stop_id.startswith("proof:") and choice != "accept":
                raise Stop(f"stop: decisions: choice {choice} not offered for {stop_id}")
        if push_flags:
            engines.push_flags = shlex.split(push_flags)
        if resume:
            if not any((ev / marker).is_file() for marker in (PENDING, PAUSED, APPLICATION_PENDING, PROOF_PENDING)):
                raise Stop("stop: nothing to continue: no pending step")
            engines.validate_tests_root()
            plan = (ev / "plan.txt").read_text(encoding="utf-8")
            names = sorted(p.name.removesuffix(".snapshot") for p in before.glob("*.snapshot"))
            proof = _read_json(before / "proof.json")
            counts = {tier: int(count) for tier, count in
                      (line.split(": ") for line in (before / "passed.txt").read_text(encoding="utf-8").splitlines())}
            if (ev / PENDING).is_file():
                say(f"continue: applying dependencies and pushing {parent}")
                push_all(plan, (ev / PENDING).read_text(encoding="utf-8").splitlines()[1:])
            elif (ev / PAUSED).is_file():
                say(f"continue: {child} removed from the site; {len(names)} snapshots to compare")
        else:
            plan, code = merge_package(False)
            _write(ev / "plan.txt", plan)
            if code:
                raise Stop(f"stop: plan: {plan.splitlines()[-1]}")
            say(f"plan: {len(plan.splitlines())} lines (plan.txt)")
            engines.validate_tests_root()
            if apply:
                packages = [parent, child] + re.findall(r"^depends (\S+): DependsOn", plan, re.M)
                for database, label in ((False, "package"), (True, "database")):
                    if database and no_db_backup:
                        _write(ev / "backup-database.log", "database backup skipped (--no-db-backup)")
                        say("database backup skipped (--no-db-backup)")
                        continue
                    rc, out = engines.backup(list(dict.fromkeys(packages)), ev / "backup", database=database)
                    _write(ev / f"backup-{label}.log", out)
                    if rc:
                        raise Stop(f"stop: {label} backup failed (backup-{label}.log)")
                    say(f"{label} backup: saved (backup-{label}.log)")
            report = engines.cases(child, cases)
            _write(ev / "cases.txt", "\n".join(report) or "(no schema to write cases for)")
            say(f"cases: generated {sum(1 for r in report if r.startswith('wrote') and r.endswith('.act'))}, "
                f"{sum(1 for r in report if r.startswith(('stop', 'not generated')))} not generated (cases.txt)")
            blocked = next((line for line in report if line.startswith("stop rights-") and ": blocked:" in line), None)
            if blocked:
                raise Stop(blocked)
            proof = engines.prepare_proof(child, parent, plan, cases)
            _json(before / "proof.json", proof)
            counts = _tests(engines, cases, before, "before", proof, say)
            _json(before / "fingerprint.json", engines.fingerprint(proof["tables"]))
            say("fingerprint before: captured (before/fingerprint.json)")
            names = []
            for line in plan.splitlines():
                w = line.split()
                if len(w) >= 3 and w[0] in ("layer", "move") and w[1] in ("object", "page", "classic") and w[2] not in names:
                    names.append(w[2])
            for name in names:
                _write(before / f"{name}.snapshot", "\n".join(engines.snapshot(name)))
            say(f"snapshots before: {len(names)}")
            audit_pages(before)
            if not apply:
                say("rehearsal: nothing written")
                return "\n".join(log), 0
            merged, code = merge_package(True)
            _write(ev / "merge.txt", merged)
            if code:
                raise Stop(f"stop: merge: {merged.splitlines()[-1]}")
            say("merge: written (merge.txt)")
            push_all(plan, [])

        if (ev / APPLICATION_PENDING).is_file() and not application(plan):
            return "\n".join(log), 3
        _write(ev / PROOF_PENDING, "closing proof pending")
        (ev / PAUSED).unlink(missing_ok=True)
        (ev / APPLICATION_PENDING).unlink(missing_ok=True)
        current = engines.fingerprint(proof["tables"])
        _json(after / "fingerprint.json", current)
        baseline = _read_json(before / "fingerprint.json")
        folded = {name: {child: parent} for name in re.findall(r"^layer\s+\S+\s+(\S+)\s+->", plan, re.M)}
        expected = engines.expected_dependencies(child, proof, plan) | external_redirects(plan, baseline)
        checks, _ = compare_merge(baseline, current, expected, proof["scripts"], folded=folded)
        for i, line in enumerate(checks):
            if line.startswith("stop: "):
                detail = line.removeprefix("stop: ").partition(" differ from expected:")[0]
                stop_id = "proof:fingerprint:" + detail.replace(" ", "-")
                checks[i] = assertion(stop_id, line.removeprefix("stop: "))
                say(checks[i])
        _write(ev / "fingerprint.txt", "\n".join(checks))
        say("fingerprint after: compared (fingerprint.txt)")
        if proof_failures:
            raise Stop("stop: fingerprint differs (fingerprint.txt)")
        valid_proofs = {f"compare:{name}:differs" for name in names}
        for stop_id, choice in proof_choices.items():
            if stop_id.startswith("compare:"):
                if stop_id not in valid_proofs:
                    raise Stop(f"stop: decisions: unknown id {stop_id}")
                if choice != "accept":
                    raise Stop(f"stop: decisions: choice {choice} not offered for {stop_id}")
        bad, compared, snapshot_accepted = [], [], []
        for name in names:
            _write(after / f"{name}.snapshot", "\n".join(engines.snapshot(name)))
            from ..integrity import compare
            diff = compare((before / f"{name}.snapshot").read_text(encoding="utf-8").splitlines(),
                           (after / f"{name}.snapshot").read_text(encoding="utf-8").splitlines(), True)
            compared.append(f"=== {name}: {'same' if not diff else 'differs'}" + ("\n" + "\n".join(diff) if diff else ""))
            if diff:
                stop_id = f"compare:{name}:differs"
                if proof_choices.get(stop_id) == "accept":
                    snapshot_accepted.append(name)
                    say(f"decided {stop_id}: accept")
                else:
                    bad.append(name)
                    say(f"stop: [{stop_id}]")
        audit_pages(after)
        _write(ev / "compare.txt", "(layer lines are ignored: a merge changes them by design)\n" + "\n".join(compared))
        say(f"compare: {len(names) - len(bad) - len(snapshot_accepted)} same, "
            f"{len(bad) + len(snapshot_accepted)} differ (compare.txt)")
        if bad:
            raise Stop(f"stop: compare differs: {', '.join(bad)}")
        after_counts = _tests(engines, cases, after, "after", proof, say)
        process_before, process_after = (_read_json(folder / "process.json") for folder in (before, after))
        checks = []
        for tier in TIERS:
            line = f"{tier}: {counts[tier]} passed before, {after_counts[tier]} after"
            checks.append(assertion(f"proof:tests:{tier}", line) if counts[tier] != after_counts[tier] else line)
        for name, old in process_before["signals"].items():
            line, same = compare_signal_runs(name, old, process_after["signals"][name])
            checks.append(line if same else assertion(f"proof:signal:{name}", line))
        for name, old in process_before["timers"].items():
            same = old == process_after["timers"][name]
            line = f"timer {name}: start trigger {'same' if same else 'changed'}"
            checks.append(line if same else assertion(f"proof:timer:{name}", line))
        _write(ev / "tests-compare.txt", "\n".join(checks))
        for line in checks:
            say(line)
        if proof_failures:
            raise Stop("stop: tests proof differs (tests-compare.txt)")
        unknown = sorted(key for key in proof_choices if key.startswith("proof:") and key not in accepted)
        if unknown:
            raise Stop(f"stop: decisions: unknown id {unknown[0]}")
        plan = (ev / "plan.txt").read_text(encoding="utf-8").splitlines()
        layers, moves = (sum(1 for line in plan if line.startswith(w)) for w in ("layer", "move"))
        comparison = "compare accepted differences" if accepted or snapshot_accepted else "compare same"
        (ev / PROOF_PENDING).unlink()
        k, k2 = sum(counts.values()), sum(after_counts.values())
        tests = f"tests {k}/{k} before and after" if counts == after_counts else f"tests {k} before, {k2} after"
        say(f"merged {child} into {parent}: {layers} layers, {moves} moves, {tests}, {comparison}")
        return "\n".join(log), 0
    except (Stop, RuntimeError, ValueError, OSError, KeyError) as stop:
        if not isinstance(stop, Stop):
            stop = Stop(f"stop: {stop.args[0] if stop.args else stop}")  # a KeyError would print its message quoted
        say(str(stop))
        return "\n".join(log), 1
    finally:
        if log:
            ev.mkdir(parents=True, exist_ok=True)
            with (ev / "run.log").open("a", encoding="utf-8") as f:  # a --continue adds to the first run's lines
                f.write("\n".join(log) + "\n")
