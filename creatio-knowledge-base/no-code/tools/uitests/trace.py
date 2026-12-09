#!/usr/bin/env python3
"""Traceability of a task folder: criterion -> artifacts -> cases -> evidence, and the orphans of each link.

    python trace.py <task folder> --project <project.json> [--md]
    python trace.py <task folder> --compile            # the AC rows NFR.md compiles into; exit 1 on an undecided line

Criteria: the `| AC-nn | ... |` rows of `plan.md`. Artifacts: the schemas of `schemas.json` a criterion's row names. Cases: the files under
`<workspace>/tests/<Pkg>/{unit,integration,e2e}` whose `# ac:` / `// ac:` header names the criterion and whose `# task:` header
names this task. Evidence: `evidence/manifest.json` (evidence.py) with an artifact for the criterion.
Prints one row per criterion, then the orphans: cases of this task naming no criterion of it, schemas no criterion names, criteria
with no case, criteria with no evidence. When `REQUIREMENTS.md` exists it is the top of the chain (`REQ-nn: text (AC-01, AC-02)`):
a requirement with no criterion, or naming a criterion the table lacks, is an orphan too. The criteria come from `ACCEPTANCE.md` when
the task has one, else from `plan.md`. Exit 1 on any orphan (a case orphan is a note for the author, the others stop a report).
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


LOAD_KEYS = ("performance.load_records", "performance.load_concurrency")
NFR_LINE = re.compile(r"^\s*(?:[-*]\s*)?`?([a-z]+\.[a-z0-9_]+)`?\s*:\s*(.+?)\s*$")


def compile_nfr(nfr: Path) -> list[tuple[str, str, str]]:
    """(action, expected result, tier) per `section.key: value` line of NFR.md; tier `undecided` for a shape the compiler does not know."""
    rows = []
    pairs = [m.groups() for m in map(NFR_LINE.match, nfr.read_text(encoding="utf-8-sig").splitlines()) if m]
    load = {k: v for k, v in pairs if k in LOAD_KEYS}
    for key, value in pairs:
        if key in LOAD_KEYS:
            continue
        if key == "performance.request_p95_ms" and value.isdigit():
            records, conc = load.get("performance.load_records", ""), load.get("performance.load_concurrency", "")
            if not (records.isdigit() and conc.isdigit()):
                rows.append(("performance", "inconclusive: no load description (performance.load_records, performance.load_concurrency)", "inconclusive"))
            elif int(conc) > 1:
                rows.append(("performance", f"inconclusive: concurrency {conc} needs a parallel runner, the DSL has none", "inconclusive"))
            else:
                rows.append(("performance", f"the request p95 within {value} ms: `within {value}ms over 20 warm 2 p95` on the test site with {records} records, concurrency 1",
                             "process case with within over"))
        elif key == "security.roles":
            rows += [(f"role {role}", "the role's rights hold: allowed actions pass, the others are refused", "rights")
                     for role in (x.strip() for x in value.split(",")) if role]
        elif key == "audit.required_events":
            rows.append(("audit", f"the change log holds: {value}", "backend"))
        else:
            rows.append((key, f"undecided: {value}", "undecided"))
    return rows


def requirements_of(path: Path) -> dict[str, set[str]]:
    """REQ id -> the AC ids its line names."""
    found = {}
    for line in path.read_text(encoding="utf-8-sig").splitlines():
        m = re.search(r"REQ-\d+", line)
        if m:
            found.setdefault(m.group(0), set()).update(re.findall(r"AC-\d+", line))
    return found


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
    rows_text = criteria_of(task / "ACCEPTANCE.md" if (task / "ACCEPTANCE.md").is_file() else task / "plan.md")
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
    if (task / "REQUIREMENTS.md").is_file():
        reqs = requirements_of(task / "REQUIREMENTS.md")
        orphans["requirements with no criterion"] = [q for q, acs in reqs.items() if not acs]
        orphans["requirements naming an unknown criterion"] = [q for q, acs in reqs.items() if acs - set(rows_text)]
    return rows, {k: v for k, v in orphans.items() if v}


def cells(r: dict) -> list[str]:
    kinds = ", ".join(f"{t} {c}" for t, c in r["tiers"].items())
    return [r["ac"], f"artifacts: {len(r['artifacts'])}", f"cases: {len(r['cases'])}" + (f" ({kinds})" if kinds else ""),
            "evidence: ok" if r["evidence"] else "evidence: none"]


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("task")
    p.add_argument("--project")
    p.add_argument("--compile", action="store_true", help="print the AC rows NFR.md compiles into")
    p.add_argument("--md", action="store_true", help="a markdown table for the success report")
    args = p.parse_args(argv)
    task = Path(args.task)
    if args.compile:
        rows = compile_nfr(task / "NFR.md")
        for action, expected, tier in rows:
            print(f"| AC-?? | {action} | {expected} | {tier} |")
        return 1 if any(t in ("undecided", "inconclusive") for _, _, t in rows) else 0
    if not args.project:
        p.error("--project is required")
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
