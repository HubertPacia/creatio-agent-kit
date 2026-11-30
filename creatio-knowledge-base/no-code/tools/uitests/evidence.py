#!/usr/bin/env python3
"""The evidence manifest of a task folder: every criterion of a report with its artifact and the artifact's hash.

    python evidence.py manifest <task folder> --report <success-report.md | report-N.md> [--site <fingerprint id>]

Reads the report's `| AC-nn | result | evidence |` rows, takes the first `evidence/<file>` the row cites as the artifact and writes
`evidence/manifest.json`. A `pass` row whose artifact is missing or empty gets `"artifact": null` and the exit code is 1.
The last line printed is `manifest: N criteria, N artifacts, site <id>`.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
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


def build(task: Path, report: Path, site: str = "-") -> tuple[dict, list[str]]:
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
                "criteria": criteria}
    return manifest, missing


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="command", required=True)
    m = sub.add_parser("manifest", help="write evidence/manifest.json from a report")
    m.add_argument("task")
    m.add_argument("--report", required=True)
    m.add_argument("--site", default="-", help="site fingerprint id (first 8 characters are kept); - when none")
    args = p.parse_args(argv)
    task, report = Path(args.task), Path(args.report)
    if not report.is_absolute() and not report.exists():
        report = task / report
    if not report.is_file():
        print(f"no report: {report}", file=sys.stderr)
        return 2
    site = args.site[:8] if args.site != "-" else "-"
    manifest, missing = build(task, report, site)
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
