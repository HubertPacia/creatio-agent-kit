#!/usr/bin/env python3
"""The evidence manifest of a task folder: every criterion of a report with its artifact and the artifact's hash.

    python evidence.py manifest <task folder> --report <success-report.md | report-N.md> [--site <fingerprint id>] [--package <folder>]
    python evidence.py freeze <task folder>          # author: write the AC table's hash into schemas.json
    python evidence.py check-lock <task folder>      # tester: exit 1 when plan.md's AC table differs from the frozen hash or was never frozen
    python evidence.py check-package <task folder> --package <folder> [--site <id>]   # author: exit 1 when the files differ from the manifest

Reads the report's `| AC-nn | result | evidence |` rows, takes the first `evidence/<file>` the row cites as the artifact and writes
`evidence/manifest.json`. A `pass` row whose artifact is missing or empty gets `"artifact": null` and the exit code is 1.
The manifest also carries `treeHash` (git tree of HEAD in the package folder, `-` when it is not a git tree) and `packageHash`
(sha256 over the package folder's files, `-` without `--package`). `manifest` runs the lock check first and refuses an unfrozen table; the Tier column of the AC table sets `proofType`
(`tierSource` table, else guessed). Problems (a duplicated or missing criterion, a ui/process/backend row with no `.act`, a failed or blocked
runner result under `pass`) print one per line and exit 1. `check-package` also compares treeHash, `--site` and the artifacts' hashes. The last line printed is `manifest: N criteria, N artifacts, site <id>`.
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
FAILED = re.compile(r"\b(fail|failed|failure|blocked)\b")
NEEDS_CASE = {"ui", "process", "backend", "rights"}  # tiers a probe or a unit run cannot prove: the row must cite a `.act` case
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


def table_tiers(task: Path) -> dict[str, str]:
    """AC id -> the lower-cased value of the AC table's `Tier` column; empty when the table has no such column."""
    plan = task / "ACCEPTANCE.md" if (task / "ACCEPTANCE.md").is_file() else task / "plan.md"
    tiers, col = {}, None
    for ln in plan.read_text(encoding="utf-8-sig").splitlines():
        cells = [c.strip() for c in ln.strip().strip("|").split("|")]
        if cells and cells[0].lower() == "ac" and "tier" in [c.lower() for c in cells]:
            col = [c.lower() for c in cells].index("tier")
        elif col is not None and re.match(r"AC-\d+$", cells[0]) and col < len(cells):
            tiers[cells[0]] = cells[col].strip("` ").lower()
    return tiers


def check_lock(task: Path, require: bool = False) -> str | None:
    """An error text when the AC table differs from the frozen hash; nothing frozen is an error only when `require` (the report gates)."""
    lock = task / "schemas.json"
    frozen = json.loads(lock.read_text(encoding="utf-8-sig")).get("acceptance") if lock.is_file() else None
    if not frozen:
        return "acceptance table not frozen: the author runs evidence.py freeze after the human's approval" if require else None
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
    """The manifest dict and the problems that stop a report: one line each."""
    criteria, problems, tiers = {}, [], table_tiers(task)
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
        if ac in criteria:
            problems.append(f"{ac}: listed twice in the report")
        tier = tiers.get(ac)
        if result == "pass":
            if artifact is None:
                problems.append(f"{ac}: pass without an artifact in evidence/")
            elif FAILED.search(re.sub(r"\b0 failed\b", "", path.read_text(encoding="utf-8", errors="replace").lower())):
                problems.append(f"{ac}: pass, but the artifact holds a failed or blocked runner result")
            if tier in NEEDS_CASE and ".act" not in cell.lower():
                problems.append(f"{ac}: tier {tier} needs a .act case run, the row cites none")
        run = RUN.search(cell)
        criteria[ac] = {"result": result, "proofType": tier or proof_type(cell), "tierSource": "table" if tier else "guessed",
                        "artifact": artifact, "sha256": sha, "run": run.group(1) if run else None}
    problems += [f"{ac}: in the AC table, not in the report" for ac in tiers if ac not in criteria]
    manifest = {"task": task.name, "site": site, "written": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
                "treeHash": tree_hash(package) if package else "-", "packageHash": package_hash(package) if package else "-",
                "criteria": criteria}
    return manifest, problems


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
            c.add_argument("--site", default="-", help="the site fingerprint id the manifest must name")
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
        err = check_lock(Path(args.task), require=True)
        print(err or "lock: ok", file=sys.stderr if err else sys.stdout)
        return 1 if err else 0
    if args.command == "check-package":
        man = json.loads((Path(args.task) / "evidence" / "manifest.json").read_text(encoding="utf-8"))
        err = None
        if man.get("packageHash") != package_hash(Path(args.package)):
            err = "package files differ from the report's packageHash: the report is for other files"
        elif man.get("treeHash", "-") not in ("-", tree_hash(Path(args.package))):
            err = "package tree hash differs from the report's treeHash: the report is for another commit"
        elif args.site != "-" and man.get("site") != args.site[:8]:
            err = f"the report is for site {man.get('site')}, not {args.site[:8]}"
        else:
            for ac, c in man.get("criteria", {}).items():
                f = Path(args.task) / c["artifact"] if c.get("artifact") else None
                if f and (not f.is_file() or hashlib.sha256(f.read_bytes()).hexdigest() != c["sha256"]):
                    err = f"{ac}: the artifact changed after the run"
                    break
        print(err or "package: ok", file=sys.stderr if err else sys.stdout)
        return 1 if err else 0
    task, report = Path(args.task), Path(args.report)
    if not report.is_absolute() and not report.exists():
        report = task / report
    if not report.is_file():
        print(f"no report: {report}", file=sys.stderr)
        return 2
    err = check_lock(task, require=True)
    if err:
        print(err, file=sys.stderr)
        return 1
    site = args.site[:8] if args.site != "-" else "-"
    manifest, problems = build(task, report, site, Path(args.package) if args.package else None)
    (task / "evidence").mkdir(exist_ok=True)
    (task / "evidence" / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    for line in problems:
        print(line, file=sys.stderr)
    crit = manifest["criteria"]
    print(f"manifest: {len(crit)} criteria, {sum(1 for c in crit.values() if c['artifact'])} artifacts, site {site}")
    return 1 if problems else 0


if __name__ == "__main__":
    for _stream in (sys.stdout, sys.stderr):  # S33-T09: a Cyrillic caption must not need PYTHONIOENCODING
        if hasattr(_stream, "reconfigure"):
            _stream.reconfigure(encoding="utf-8")
    sys.exit(main())
