#!/usr/bin/env python3
"""Synchronize the test framework's environment configuration from project.json; bootstrap the unit-test project."""

import argparse
import csv
import json
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path


def read_json(path: Path) -> dict:
    text = path.read_text(encoding="utf-8-sig")
    # Framework configuration accepts comments; preserve strings while removing comments.
    result = []
    i = 0
    in_string = False
    escaped = False
    while i < len(text):
        ch = text[i]
        if in_string:
            result.append(ch)
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == '"':
                in_string = False
            i += 1
        elif ch == '"':
            in_string = True
            result.append(ch)
            i += 1
        elif text[i:i + 2] == "//":
            end = text.find("\n", i + 2)
            i = len(text) if end < 0 else end
        elif text[i:i + 2] == "/*":
            end = text.find("*/", i + 2)
            if end < 0:
                raise ValueError(f"{path}: unterminated comment")
            result.append(" ")
            i = end + 2
        else:
            result.append(ch)
            i += 1
    text = "".join(result)
    result = []
    in_string = False
    escaped = False
    for i, ch in enumerate(text):
        if in_string:
            result.append(ch)
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == '"':
                in_string = False
        elif ch == '"':
            in_string = True
            result.append(ch)
        elif ch == "," and text[i + 1:].lstrip().startswith(("}", "]")):
            continue
        else:
            result.append(ch)
    value = json.loads("".join(result))
    if not isinstance(value, dict):
        raise ValueError(f"{path}: expected a JSON object")
    return value


TIERS = {"CasesFolders": "e2e", "ProcessCasesFolders": "integration", "PagesFolders": "pages"}


def package_folders(project: dict, base: Path, package: str | None = None) -> dict[str, list[str]] | None:
    """The env config's folder keys for the project's layout <workspace>/tests/<Pkg>/{e2e,integration,pages} (S51-T01):
    every package's, or `package`'s only; a missing tier folder is created with a line. None: no package.workspace or no tests/."""
    ws = (project.get("package") or {}).get("workspace")
    if not isinstance(ws, str) or not ws.strip():
        if package:
            raise ValueError("--package needs package.workspace in project.json")
        return None
    tests = (Path(ws) if Path(ws).is_absolute() else base / ws) / "tests"
    if package and not (tests / package).is_dir():
        raise ValueError(f"no tests folder {tests / package}")
    if not tests.is_dir():
        return None
    packages = [tests / package] if package else sorted((p for p in tests.iterdir() if p.is_dir()), key=lambda p: p.name.lower())
    folders: dict[str, list[str]] = {key: [] for key in TIERS}
    for folder in packages:
        for tier in ("unit", "integration", "e2e", "pages"):
            if not (folder / tier).is_dir():
                (folder / tier).mkdir()
                print(f"created {folder.name}/{tier}")
        for key, tier in TIERS.items():
            folders[key].append(str(folder / tier))
    return folders


def site_version(project: dict) -> str | None:
    """`platformVersion` of the site's fingerprint (`<workspace>/.creatio-env/<clioName>.json`, env/fingerprint.py) when the file exists."""
    ws, name = (project.get("package") or {}).get("workspace"), (project.get("environment") or {}).get("clioName")
    try:
        return json.loads((Path(ws) / ".creatio-env" / f"{name}.json").read_text(encoding="utf-8-sig")).get("platformVersion") if ws and name else None
    except (OSError, ValueError):
        return None


def sync(project_file: Path, framework: Path | None = None, package: str | None = None) -> list[str]:
    project = read_json(project_file)
    env = project.get("environment")
    if not isinstance(env, dict) or any(not isinstance(env.get(k), str) or not env[k].strip()
                                        for k in ("url", "login", "password")):
        raise ValueError("project.json must contain environment.url, login and password")
    seen, typed = site_version(project), env.get("platformVersion")
    if seen is None:
        print("no site fingerprint: run env/fingerprint.py --project <project.json>", file=sys.stderr)
    if seen and typed and not (seen.startswith(typed) or typed.startswith(seen)):
        print(f"warning: project.json says platformVersion {typed}, the site's fingerprint says {seen}", file=sys.stderr)
    paths = project.get("paths")
    configured = paths.get("testFramework") if isinstance(paths, dict) else None
    if framework is None:
        if not isinstance(configured, str) or not configured.strip():
            raise ValueError("supply --framework or paths.testFramework in project.json")
        framework = Path(configured)
        if not framework.is_absolute():
            framework = project_file.resolve().parent / framework
    if not framework.is_dir() or not (framework / "Configuration").is_dir():
        raise ValueError(f"framework Configuration directory not found: {framework}")
    target = framework / "Configuration" / "creatio.env.config.json"
    config = read_json(target) if target.exists() else {}
    login = {"Username": env["login"], "Password": env["password"]}
    # the project's login first (the framework's default user), the other users kept: a task's test users stay
    others = [u for u in config.get("Users") or [] if not (isinstance(u, dict) and str(u.get("Username", "")).lower() == env["login"].lower())]
    updates = {
        "BaseUrl": env["url"],
        "Users": [login, *others],
        "CasesFolders": config.get("CasesFolders", ["./Cases"]),
        "AllowDevOnly": env.get("kind") == "dev",
    }
    if not isinstance(updates["CasesFolders"], list) or not all(isinstance(p, str) for p in updates["CasesFolders"]):
        raise ValueError(f"{target}: CasesFolders must be a list of strings")
    folders = package_folders(project, project_file.resolve().parent, package)
    if folders is not None:  # the shared config serves the project: its tests folders replace the three lists
        updates.update(folders)
    changed = [key for key, value in updates.items() if config.get(key) != value]
    clio_name = env.get("clioName")
    if isinstance(clio_name, str) and clio_name.strip():
        updates["ClioEnvironment"] = clio_name
        changed += ["ClioEnvironment"] if config.get("ClioEnvironment") != clio_name else []
    elif "ClioEnvironment" in config:
        del config["ClioEnvironment"]
        changed.append("ClioEnvironment")
    if not target.exists() or changed:
        config.update(updates)
        target.write_text(json.dumps(config, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return changed


def tasks_from_csv(csv_file: Path, tasks: Path, key: str, title: str, text: str, status: str,
                   done: set[str], dry_run: bool = False) -> list[str]:
    """One <tasks>/<key>/task.md per CSV row; done rows and existing task.md are left alone."""
    with csv_file.open(encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle)
        missing = [c for c in (key, title, text, status) if c not in (reader.fieldnames or [])]
        if missing:
            raise KeyError(f"missing column {', '.join(missing)}; the file has: {', '.join(reader.fieldnames or [])}")
        rows = list(reader)
    lines, counts = [], {"wrote": 0, "kept": 0, "skipped (done)": 0}
    for row in rows:
        folder = re.sub(r"[^A-Za-z0-9_-]", "_", row[key].strip())
        if row[status].strip() in done:
            verdict = "skipped (done)"
        elif (tasks / folder / "task.md").is_file() and (tasks / folder / "task.md").stat().st_size:
            verdict = "kept"
        else:
            verdict = "wrote"
            if not dry_run:
                (tasks / folder).mkdir(parents=True, exist_ok=True)
                (tasks / folder / "task.md").write_text(
                    f"# {row[key].strip()} {row[title].strip()}\n\n{row[text].strip()}\n", encoding="utf-8")
        counts[verdict] += 1
        lines.append(f"{'would write' if dry_run and verdict == 'wrote' else verdict} {folder}")
    return lines + [", ".join(f"{k} {v}" for k, v in counts.items())]


REDIRECTS_PS = ("Get-ChildItem -LiteralPath '{bin}' -Filter *.dll | Where-Object {{ $_.Name -like 'Terrasoft.*' -or $_.Name -like "
                "'Creatio.*' }} | ForEach-Object {{ try {{ $n = [Reflection.AssemblyName]::GetAssemblyName($_.FullName); "
                "$t = ($n.GetPublicKeyToken() | ForEach-Object {{ $_.ToString('x2') }}) -join ''; "
                "if ($t) {{ \"$($n.Name) $($n.Version) $t\" }} }} catch {{ }} }}")


def _app_config(identities: str) -> str:
    """app.config redirecting every listed assembly (`name version token` lines) to that version: the clio test kit is
    built on other platform builds than the local binaries the tests run against (gap 13: FileLoadException in SetUp)."""
    entries = "".join(
        f'\t\t\t<dependentAssembly>\n\t\t\t\t<assemblyIdentity name="{n}" publicKeyToken="{t}" culture="neutral" />\n'
        f'\t\t\t\t<bindingRedirect oldVersion="0.0.0.0-99.0.0.0" newVersion="{v}" />\n\t\t\t</dependentAssembly>\n'
        for n, v, t in sorted(tuple(line.split()) for line in identities.splitlines() if len(line.split()) == 3))
    return ('<?xml version="1.0" encoding="utf-8"?>\n<configuration>\n\t<runtime>\n'
            '\t\t<assemblyBinding xmlns="urn:schemas-microsoft-com:asm.v1">\n' + entries +
            '\t\t</assemblyBinding>\n\t</runtime>\n</configuration>\n')


def _move_to_unit(ws: Path, pkg: str) -> None:
    """Moves what clio new-test-project wrote in tests/<Pkg>/ into tests/<Pkg>/unit/ (the other tier folders stay): the
    project's relative `../../` paths get one level more, the solution's entry points into unit/."""
    folder, unit = ws / "tests" / pkg, ws / "tests" / pkg / "unit"
    unit.mkdir(exist_ok=True)
    for entry in list(folder.iterdir()):
        if entry.name not in ("unit", "integration", "e2e", "pages"):
            shutil.move(str(entry), str(unit / entry.name))
    project = unit / f"{pkg}.Tests.csproj"
    text = project.read_bytes().decode("utf-8")
    project.write_bytes(re.sub(r"(?<![\w.])\.\.([\\/])\.\.\1", lambda m: f"..{m[1]}..{m[1]}..{m[1]}", text).encode("utf-8"))
    for solution in (ws / "tests").glob("*.sln*"):
        text = solution.read_bytes().decode("utf-8")
        for sep in ("\\", "/"):
            text = text.replace(f"{pkg}{sep}{pkg}.Tests.csproj", f"{pkg}{sep}unit{sep}{pkg}.Tests.csproj")
        solution.write_bytes(text.encode("utf-8"))


def clio_call(run, args: list[str], cwd) -> None:
    """One clio command through `run` (subprocess.run); a non-zero exit is a RuntimeError with the output's tail."""
    done = run(["clio", *args], cwd=str(cwd), capture_output=True, text=True, encoding="utf-8", errors="replace")
    if done.returncode:
        raise RuntimeError(f"clio {args[0]} exit {done.returncode}: {((done.stdout or '') + (done.stderr or '')).strip()[-300:]}")


def write_package_project(files: Path, pkg: str, run=None) -> list[str]:
    """Files/<pkg>.csproj and Directory.Build.targets from clio's own template (add-package in a scratch workspace) when
    they are missing; the names written. Not Libs/*.dll: binaries do not belong in the package (two MSB3245 warnings at build)."""
    run = run or subprocess.run
    missing = [n for n in (f"{pkg}.csproj", "Directory.Build.targets") if not (files / n).is_file()]
    if missing:
        with tempfile.TemporaryDirectory() as tmp:
            clio_call(run, ["create-workspace", "tmpws", "--empty", "--directory", tmp], tmp)
            clio_call(run, ["add-package", pkg], Path(tmp) / "tmpws")
            files.mkdir(parents=True, exist_ok=True)
            for n in missing:
                shutil.copyfile(Path(tmp) / "tmpws" / "packages" / pkg / "Files" / n, files / n)
    return missing


def tests_init(project_file: Path, run=None) -> tuple[list[str], bool]:
    """Make the package's workspace run `dotnet test` (S46-T09, gaps 12/13): a clio workspace, the package project
    Files/<Pkg>.csproj, `clio new-test-project`, the binaries under .application/net-framework, an app.config of binding
    redirects; then paths.unitTests, paths.solution and commands.unitTests into project.json. Each step that finds its
    result says `exists`. (lines, ok): not ok when the test binaries are missing."""
    run = run or subprocess.run
    project = read_json(project_file)
    base = project_file.resolve().parent
    pkg = (project.get("package") or {}).get("name")
    ws = (project.get("package") or {}).get("workspace")
    if not pkg or not ws:
        raise ValueError("project.json must contain package.name and package.workspace")
    ws = Path(ws) if Path(ws).is_absolute() else base / ws
    if not (ws / "packages" / pkg).is_dir():
        raise ValueError(f"no package folder {ws / 'packages' / pkg}")
    paths = project.get("paths") or {}
    lines = []

    def clio(args, cwd):
        clio_call(run, args, cwd)

    settings = ws / ".clio" / "workspaceSettings.json"
    if settings.is_file():
        lines.append("workspace: exists")
    else:
        clio(["create-workspace", ws.name, "--empty", "--directory", str(ws.parent), "--force"], ws.parent)
        lines.append("workspace: created (clio create-workspace --empty)")
    data = read_json(settings)
    wanted = {"Packages": list(dict.fromkeys([*(data.get("Packages") or []), pkg])),
              "ApplicationVersion": site_version(project) or (project.get("environment") or {}).get("platformVersion") or data.get("ApplicationVersion")}
    changed = [k for k, v in wanted.items() if data.get(k) != v]
    if changed:
        data.update(wanted)
        settings.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    lines.append("workspace settings: " + (f"set {', '.join(changed)}" if changed else "exist"))

    missing = write_package_project(ws / "packages" / pkg / "Files", pkg, run)
    lines.append("package project: " + (f"wrote {', '.join('Files/' + n for n in missing)}" if missing else "exists"))

    legacy = ws / "tests" / pkg  # where clio new-test-project writes; the S51 layout keeps it in tests/<Pkg>/unit
    tests = legacy / "unit"
    if (tests / f"{pkg}.Tests.csproj").is_file():
        lines.append("test project: exists")
    elif (legacy / f"{pkg}.Tests.csproj").is_file():
        tests = legacy
        lines.append(f"test project: exists at the legacy location tests/{pkg}/ - move it to unit/")
    else:
        clio(["new-test-project", "--package", pkg], ws)
        if not (legacy / f"{pkg}.Tests.csproj").is_file():
            raise RuntimeError(f"clio new-test-project wrote no {legacy / (pkg + '.Tests.csproj')}")
        _move_to_unit(ws, pkg)
        lines.append(f"test project: created tests/{pkg}/unit")
    solution = next(iter(sorted((ws / "tests").glob("*.sln*"))), tests / f"{pkg}.Tests.csproj")
    tiers = [t for t in ("integration", "e2e", "pages") if not (legacy / t).is_dir()]  # what `sync` writes lists for (S52-T05)
    for t in tiers:
        (legacy / t).mkdir()
    if tiers:
        lines.append(f"created tests/{pkg}/{{{','.join(tiers)}}}")

    # the test csproj and .build-props/env.dev-nf.props read the binaries from clio's layout; a copy, not a link: a clio
    # command that refreshes .application must never delete inside a platform install
    app = ws / ".application" / "net-framework"
    ok = True
    if (app / "core-bin" / "Terrasoft.Core.dll").is_file():
        lines.append("test binaries: exist")
    elif paths.get("unitTestBin"):
        source = Path(paths["unitTestBin"]) if Path(paths["unitTestBin"]).is_absolute() else base / paths["unitTestBin"]
        confs = sorted(source.parent.glob("conf/bin/*/Terrasoft.Configuration.dll"), key=lambda p: p.stat().st_mtime)
        if not (source / "Terrasoft.Core.dll").is_file() or not confs:
            raise ValueError(f"{source}: no Terrasoft.Core.dll, or no conf/bin/*/Terrasoft.Configuration.dll beside it (paths.unitTestBin)")
        shutil.copytree(source, app / "core-bin", dirs_exist_ok=True)
        (app / "bin").mkdir(parents=True, exist_ok=True)
        shutil.copyfile(confs[-1], app / "bin" / "Terrasoft.Configuration.dll")
        lines.append(f"test binaries: copied from {source}")
    else:
        ok = False
        lines.append("test binaries: missing - set paths.unitTestBin in project.json (a local Terrasoft.WebApp/bin the "
                     "clio test kit accepts: 8.3.2 or newer) and run again")
    config = tests / "app.config"
    if config.is_file():
        lines.append("app.config: exists")
    elif ok:
        done = run(["powershell", "-NoProfile", "-Command", REDIRECTS_PS.format(bin=str(app / "core-bin").replace("'", "''"))],
                   capture_output=True, text=True, encoding="utf-8", errors="replace")
        if done.returncode or not done.stdout.strip():
            raise RuntimeError(f"no assembly identities read from {app / 'core-bin'}: {(done.stderr or '').strip()[-300:]}")
        config.write_text(_app_config(done.stdout), encoding="utf-8")
        lines.append(f"app.config: wrote {config.read_text(encoding='utf-8').count('<bindingRedirect')} binding redirects")

    command = f'dotnet test "{solution}" -c dev-nf'
    raw = json.loads(project_file.read_text(encoding="utf-8-sig"))  # the file as it is, not read_json's comment-free copy
    updates = {("paths", "unitTests"): str(tests), ("paths", "solution"): str(solution), ("commands", "unitTests"): command}
    changed = [f"{a}.{b}" for (a, b), v in updates.items() if (raw.get(a) or {}).get(b) != v]
    if changed:
        for (a, b), v in updates.items():
            raw.setdefault(a, {})[b] = v
        project_file.write_text(json.dumps(raw, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    lines.append("project.json: " + (f"set {', '.join(changed)}" if changed else "up to date"))
    lines.append(f"run the unit tests: {command}  (it rebuilds Files/Bin/{pkg}.dll against these binaries: "
                 "push with `push.py --build`)")
    return lines, ok


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    command = sub.add_parser("sync", help="write the framework environment from project.json")
    command.add_argument("project", type=Path, nargs="?")
    command.add_argument("--project", type=Path, dest="project_option", help="project.json (the positional is the same)")
    command.add_argument("--framework", type=Path)
    command.add_argument("--package", help="only this package's tests/<Pkg>/{e2e,integration,pages} into the env config")
    cmd = sub.add_parser("tasks-from-csv", help="one task folder per row of a tracker's CSV export")
    cmd.add_argument("csv_file", type=Path)
    cmd.add_argument("tasks", type=Path)
    cmd.add_argument("--key", default="Issue key")
    cmd.add_argument("--title", default="Summary")
    cmd.add_argument("--text", default="Description")
    cmd.add_argument("--status", default="Status")
    cmd.add_argument("--done", default="", help="comma-separated statuses to skip")
    cmd.add_argument("--dry-run", action="store_true")
    cmd = sub.add_parser("tests-init", help="make the workspace run the package's unit tests; write the run command into project.json")
    cmd.add_argument("project", type=Path)
    args = parser.parse_args(argv)
    if args.command == "tests-init":
        try:
            lines, ok = tests_init(args.project)
        except (OSError, ValueError, RuntimeError) as exc:
            print(f"tests-init failed: {exc}", file=sys.stderr)
            return 1
        print("\n".join(lines))
        return 0 if ok else 1
    if args.command == "tasks-from-csv":
        try:
            done = {d.strip() for d in args.done.split(",") if d.strip()}
            print("\n".join(tasks_from_csv(args.csv_file, args.tasks, args.key, args.title, args.text,
                                           args.status, done, args.dry_run)))
        except KeyError as exc:
            print(f"tasks-from-csv: {exc.args[0]}", file=sys.stderr)
            return 2
        except OSError as exc:
            print(f"tasks-from-csv failed: {exc}", file=sys.stderr)
            return 1
        return 0
    if (args.project is None) == (args.project_option is None):
        parser.error("sync takes project.json once: positionally or as --project")
    try:
        changed = sync(args.project or args.project_option, args.framework, args.package)
    except (OSError, ValueError) as exc:
        print(f"sync failed: {exc}", file=sys.stderr)
        return 1
    print("Updated: " + ", ".join(changed) if changed else "Already synchronized.")
    return 0


if __name__ == "__main__":
    for _stream in (sys.stdout, sys.stderr):  # S33-T09: a Cyrillic caption must not need PYTHONIOENCODING
        if hasattr(_stream, "reconfigure"):
            _stream.reconfigure(encoding="utf-8")
    sys.exit(main())
