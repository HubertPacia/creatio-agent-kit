#!/usr/bin/env python3
"""The evidence manifest of a task folder: every criterion of a report with its artifact and the artifact's hash.

    python evidence.py manifest <task folder> --report <success-report.md | report-N.md> [--site <fingerprint id>] [--package <folder>]
    python evidence.py freeze <task folder>          # author: write the AC table's hash into schemas.json
    python evidence.py check-lock <task folder>      # tester: exit 1 when plan.md's AC table differs from the frozen hash
    python evidence.py check-package <task folder> --package <folder>   # author: exit 1 when the files differ from the manifest

Reads the report's `| AC-nn | result | evidence |` rows, takes the first `evidence/<file>` the row cites as the artifact and writes
`evidence/manifest.json`. A `pass` row whose artifact is missing or empty gets `"artifact": null` and the exit code is 1.
The manifest also carries `treeHash` (git tree of HEAD in the package folder, `-` when it is not a git tree) and `packageHash`
(sha256 over the package folder's files, `-` without `--package`). `manifest` runs the lock check first when schemas.json holds
`acceptance`. The last line printed is `manifest: N criteria, N artifacts, site <id>`.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

ROW = re.compile(r"^\|\s*(AC-\d+)\s*\|\s*([^|]+?)\s*\|(.*)\|\s*$")
ARTIFACT = re.compile(r"`?(evidence/[^\s`|]+)")
RUN = re.compile(r"`([^`]+)`")


def proof_type(text: str) -> str:
    """Guess the tier from what the row cites; a probe is the default."""
    low = text.lower()
    for needle, kind in (("e2e/", "ui"), ("process", "process"), ("integration/", "backend"), (".act", "backend"),
                         ("dotnet test", "unit"), ("unit", "unit")):
        if needle in low:
            return kind
    return "probe"


def ac_hash(task: Path) -> str:
    """sha256 of the AC table rows of ACCEPTANCE.md, else plan.md (rows only: prose around the table may change)."""
    plan = task / "ACCEPTANCE.md" if (task / "ACCEPTANCE.md").is_file() else task / "plan.md"
    rows = [ln.strip() for ln in plan.read_text(encoding="utf-8-sig").splitlines() if re.match(r"^\|\s*AC-\d+\s*\|", ln)]
    return hashlib.sha256("\n".join(rows).encode("utf-8")).hexdigest()


def check_lock(task: Path) -> str | None:
    """An error text when the AC table differs from the frozen hash, None when it matches or nothing is frozen."""
    lock = task / "schemas.json"
    frozen = json.loads(lock.read_text(encoding="utf-8-sig")).get("acceptance") if lock.is_file() else None
    if not frozen:
        return None
    if ac_hash(task) != frozen.get("hash"):
        return "acceptance criteria changed since the plan was frozen: the author re-freezes, the dev does not edit plan.md"
    return None


def package_hash(folder: Path) -> str:
    """sha256 over the relative names and bytes of every file under the folder, in name order."""
    h = hashlib.sha256()
    for f in sorted(p for p in folder.rglob("*") if p.is_file()):
        h.update(f.relative_to(folder).as_posix().encode("utf-8") + b"\x00" + f.read_bytes() + b"\x00")
    return h.hexdigest()


def tree_hash(folder: Path) -> str:
    """The git tree hash of HEAD in the folder's repository, `-` when it is not a git tree."""
    try:
        r = subprocess.run(["git", "-C", str(folder), "rev-parse", "HEAD^{tree}"], capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.SubprocessError):
        return "-"
    return r.stdout.strip() if r.returncode == 0 and r.stdout.strip() else "-"


def build(task: Path, report: Path, site: str = "-", package: Path | None = None) -> tuple[dict, list[str]]:
    """The manifest dict and the `pass` criteria that have no artifact."""
    criteria, missing = {}, []
    for line in report.read_text(encoding="utf-8-sig").splitlines():
        m = ROW.match(line.strip())
        if not m:
            continue
        ac, result, cell = m.group(1), m.group(2).strip("` "), m.group(3)
        found = ARTIFACT.search(cell)
        path = task / found.group(1).rstrip(".,;)") if found else None
        artifact = sha = None
        if path is not None and path.is_file() and path.stat().st_size > 0:
            artifact, sha = found.group(1).rstrip(".,;)"), hashlib.sha256(path.read_bytes()).hexdigest()
        if result == "pass" and artifact is None:
            missing.append(ac)
        run = RUN.search(cell)
        criteria[ac] = {"result": result, "proofType": proof_type(cell), "artifact": artifact, "sha256": sha,
                        "run": run.group(1) if run else None}
    manifest = {"task": task.name, "site": site, "written": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
                "treeHash": tree_hash(package) if package else "-", "packageHash": package_hash(package) if package else "-",
                "criteria": criteria}
    return manifest, missing


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="command", required=True)
    m = sub.add_parser("manifest", help="write evidence/manifest.json from a report")
    m.add_argument("task")
    m.add_argument("--report", required=True)
    m.add_argument("--site", default="-", help="site fingerprint id (first 8 characters are kept); - when none")
    m.add_argument("--package", help="the package folder: its tree hash and file hash go into the manifest")
    for name, text in (("freeze", "write the AC table's hash into schemas.json"), ("check-lock", "refuse a changed AC table"),
                       ("check-package", "refuse files that differ from the manifest")):
        c = sub.add_parser(name, help=text)
        c.add_argument("task")
        if name == "check-package":
            c.add_argument("--package", required=True)
    args = p.parse_args(argv)
    if args.command == "freeze":
        lock = Path(args.task) / "schemas.json"
        data = json.loads(lock.read_text(encoding="utf-8-sig"))
        data["acceptance"] = {"hash": ac_hash(Path(args.task)),
                              "frozenAt": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")}
        lock.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
        print(f"frozen: {data['acceptance']['hash']}")
        return 0
    if args.command == "check-lock":
        err = check_lock(Path(args.task))
        print(err or "lock: ok", file=sys.stderr if err else sys.stdout)
        return 1 if err else 0
    if args.command == "check-package":
        saved = json.loads((Path(args.task) / "evidence" / "manifest.json").read_text(encoding="utf-8")).get("packageHash")
        now = package_hash(Path(args.package))
        print("package: ok" if saved == now else "package files differ from the report's packageHash: the report is for other files",
              file=sys.stdout if saved == now else sys.stderr)
        return 0 if saved == now else 1
    task, report = Path(args.task), Path(args.report)
    if not report.is_absolute() and not report.exists():
        report = task / report
    if not report.is_file():
        print(f"no report: {report}", file=sys.stderr)
        return 2
    err = check_lock(task)
    if err:
        print(err, file=sys.stderr)
        return 1
    site = args.site[:8] if args.site != "-" else "-"
    manifest, missing = build(task, report, site, Path(args.package) if args.package else None)
    (task / "evidence").mkdir(exist_ok=True)
    (task / "evidence" / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    for ac in missing:
        print(f"{ac}: pass without an artifact in evidence/", file=sys.stderr)
    crit = manifest["criteria"]
    print(f"manifest: {len(crit)} criteria, {sum(1 for c in crit.values() if c['artifact'])} artifacts, site {site}")
    return 1 if missing else 0


if __name__ == "__main__":
    for _stream in (sys.stdout, sys.stderr):  # S33-T09: a Cyrillic caption must not need PYTHONIOENCODING
        if hasattr(_stream, "reconfigure"):
            _stream.reconfigure(encoding="utf-8")
    sys.exit(main())
