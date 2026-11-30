#!/usr/bin/env python3
"""Traceability of a task folder: criterion -> artifacts -> cases -> evidence, and the orphans of each link.

    python trace.py <task folder> --project <project.json> [--md]

Criteria: the `| AC-nn | ... |` rows of `plan.md`. Artifacts: the schemas of `schemas.json` a criterion's row names. Cases: the files under
`<workspace>/tests/<Pkg>/{unit,integration,e2e}` whose `# ac:` / `// ac:` header names the criterion and whose `# task:` header
names this task. Evidence: `evidence/manifest.json` (evidence.py) with an artifact for the criterion.
Prints one row per criterion, then the orphans: cases of this task naming no criterion of it, schemas no criterion names, criteria
with no case, criteria with no evidence. Exit 1 on any orphan (a case orphan is a note for the author, the others stop a report).
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from creatio_schemas.cases import tests_root  # noqa: E402

ROW = re.compile(r"^\|\s*(AC-\d+)\s*\|(.*)\|\s*$")
HEADER = re.compile(r"^\s*(?:#|//)\s*(ac|task):\s*(.+?)\s*$")
TIERS = {"unit": "unit", "integration": "backend", "e2e": "ui"}


def criteria_of(plan: Path) -> dict[str, str]:
    """AC id -> the text of its row."""
    rows = {}
    for line in plan.read_text(encoding="utf-8-sig").splitlines():
        m = ROW.match(line.strip())
        if m:
            rows[m.group(1)] = m.group(2)
    return rows


def cases_of(root: Path) -> list[tuple[str, str, set[str], str]]:
    """(path from the package's tests folder, tier, criteria named, task id) for every case file with an `ac:` header."""
    found = []
    for folder, tier in TIERS.items():
        base = root / folder
        for f in sorted(base.rglob("*")) if base.is_dir() else []:
            if not f.is_file() or f.suffix not in (".act", ".cs") or {"obj", "bin"} & set(f.relative_to(base).parts):
                continue
            ac, task = set(), ""
            for line in f.read_text(encoding="utf-8-sig").splitlines()[:40]:
                m = HEADER.match(line)
                if m and m.group(1) == "ac":
                    ac |= set(re.findall(r"AC-\d+", m.group(2)))
                elif m:
                    task = m.group(2)
            if ac:
                found.append((f.relative_to(root.parent).as_posix(), tier, ac, task))
    return found


def trace(task: Path, project: Path) -> tuple[list[dict], dict[str, list[str]]]:
    """The row per criterion and the orphans by kind."""
    rows_text = criteria_of(task / "plan.md")
    spec = json.loads((task / "schemas.json").read_text(encoding="utf-8-sig"))
    schemas = spec.get("schemas", [])
    task_id = str(spec.get("task") or task.name.split("-")[0])
    pkg = json.loads(project.read_text(encoding="utf-8-sig"))["package"]["name"]
    cases = [c for c in cases_of(tests_root(project) / pkg) if c[3] == task_id]
    manifest = task / "evidence" / "manifest.json"
    evidence = json.loads(manifest.read_text(encoding="utf-8-sig")).get("criteria", {}) if manifest.is_file() else {}
    rows = []
    for ac, text in rows_text.items():
        mine = [c for c in cases if ac in c[2]]
        tiers = {t: sum(1 for c in mine if c[1] == t) for t in ("unit", "backend", "ui")}
        rows.append({"ac": ac, "artifacts": [s for s in schemas if re.search(rf"(?<!\w){re.escape(s)}(?!\w)", text)],
                     "cases": mine, "tiers": {t: n for t, n in tiers.items() if n},
                     "evidence": bool((evidence.get(ac) or {}).get("artifact"))})
    orphans = {
        "cases naming no criterion of the task": [c[0] for c in cases if not c[2] & set(rows_text)],
        "schemas no criterion names": [s for s in schemas if not any(s in r["artifacts"] for r in rows)],
        "criteria with no case": [r["ac"] for r in rows if not r["cases"]],
        "criteria with no evidence": [r["ac"] for r in rows if not r["evidence"]],
    }
    return rows, {k: v for k, v in orphans.items() if v}


def cells(r: dict) -> list[str]:
    kinds = ", ".join(f"{t} {c}" for t, c in r["tiers"].items())
    return [r["ac"], f"artifacts: {len(r['artifacts'])}", f"cases: {len(r['cases'])}" + (f" ({kinds})" if kinds else ""),
            "evidence: ok" if r["evidence"] else "evidence: none"]


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("task")
    p.add_argument("--project", required=True)
    p.add_argument("--md", action="store_true", help="a markdown table for the success report")
    args = p.parse_args(argv)
    task = Path(args.task)
    for name in ("plan.md", "schemas.json"):
        if not (task / name).is_file():
            print(f"no {name} in {task}", file=sys.stderr)
            return 2
    rows, orphans = trace(task, Path(args.project))
    if args.md:
        print("| AC | Artifacts | Cases | Evidence |\n|---|---|---|---|")
        for r in rows:
            print("| " + " | ".join(cells(r)) + " |")
    else:
        for r in rows:
            print(" | ".join(cells(r)))
    for kind, items in orphans.items():
        print(f"orphan - {kind}: {', '.join(items)}")
    return 1 if orphans else 0


if __name__ == "__main__":
    for _stream in (sys.stdout, sys.stderr):  # S33-T09: a Cyrillic caption must not need PYTHONIOENCODING
        if hasattr(_stream, "reconfigure"):
            _stream.reconfigure(encoding="utf-8")
    sys.exit(main())
