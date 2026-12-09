"""The typed graph measured against a reference corpus (S64-T05): precision and recall per edge class.

`truth.csv` has one row per planted dependency: `source,target,class,layer,expected,critical`. A row's outcome is
`found` (an edge of ref uid or name from the source to the target), `found as candidate` (only a `text` edge), for the
classes `transitive` and `cyclic` a path of edges (`found as candidate` when one edge of the best path is `text`),
`unknown` (no edge, but the source says what the index cannot read: a `not covered` edge) or `miss` (nothing, silently).

Recall of a class is the rows found or found as candidate over the rows planted; precision is the edges the index holds
from the class's sources to schemas of the workspace that some truth row names, over all such edges. A critical row
that is not found is a `stop` line when the source is not covered, a `MISS` line (and exit 1) when it is silent.
"""

from __future__ import annotations

import csv
import time
from pathlib import Path

CANDIDATE = "found as candidate"


def graph_score(path: Path | str, truth: Path | str) -> tuple[str, int]:
    """The scoreboard of the workspace's index against the truth rows; (text, 1 when a critical row is a silent miss)."""
    from .deps import impact
    from .index import Indexed, index_workspace
    with open(truth, encoding="utf-8-sig", newline="") as fh:
        rows = list(csv.DictReader(fh))
    t0 = time.perf_counter()
    index_workspace(path, rebuild=True)
    cold = time.perf_counter() - t0
    t0 = time.perf_counter()
    ws = Indexed(path)
    warm = time.perf_counter() - t0
    edges: dict[str, dict[str, str]] = {}  # source -> target -> the surest ref
    uncovered: dict[str, list[str]] = {}
    for node, target, via, ref in ws.query("select node, to_name, via, ref from edges where {pkgs}"):
        if via == "uncovered":
            uncovered.setdefault(node.lower(), []).append(target)
        elif edges.setdefault(node.lower(), {}).get(target.lower()) != "uid":
            edges[node.lower()][target.lower()] = "text" if ref == "text" else "uid"
    nodes = {n.lower() for (n,) in ws.query("select name from nodes where {pkgs}")}
    planted = {(r["source"].lower(), r["target"].lower()) for r in rows}

    def path_ref(source: str, target: str) -> str | None:
        """`uid` when a path of sure edges leads there, `text` when only a path through a text edge does, None otherwise."""
        for sure in (True, False):
            seen, todo = set(), [source]
            while todo:
                for t, ref in edges.get(todo.pop(), {}).items():
                    if t == target and not (sure and ref == "text"):
                        return "uid" if sure else "text"
                    if t not in seen and not (sure and ref == "text"):
                        seen.add(t)
                        todo.append(t)
        return None

    def outcome(r: dict) -> str:
        s, t = r["source"].lower(), r["target"].lower()
        ref = edges.get(s, {}).get(t) or (path_ref(s, t) if r["class"] in ("transitive", "cyclic") else None)
        if ref:
            return "found" if ref == "uid" else CANDIDATE
        return "unknown" if s in uncovered else "miss"

    by_class: dict[str, list[tuple[dict, str]]] = {}
    for r in rows:
        by_class.setdefault(r["class"], []).append((r, outcome(r)))
    head = f"{'class':<17} {'planted':>7} {'found':>5} {'cand':>4} {'unkn':>4} {'miss':>4} {'precision':>9} {'recall':>6} {'impact ms':>9} {'answer':>6}"
    out = [f"index: cold {cold:.2f} s (full rebuild), warm {warm * 1000:.0f} ms (up-to-date check); {len(rows)} rows", "", head]
    totals = [0, 0, 0, 0, 0]
    for cls, items in by_class.items():
        counts = [len(items)] + [sum(o == k for _, o in items) for k in ("found", CANDIDATE, "unknown", "miss")]
        totals = [a + b for a, b in zip(totals, counts)]
        answered = {(s, t) for s in {r["source"].lower() for r, _ in items} for t in edges.get(s, {}) if t in nodes}
        precision = f"{len(answered & planted) / len(answered):.2f}" if answered else "-"
        targets = sorted({r["target"] for r, _ in items})
        t0, size = time.perf_counter(), 0
        for t in targets:
            size += len(impact(path, [t])[0])
        ms = (time.perf_counter() - t0) * 1000 / len(targets)
        out.append(f"{cls:<17} {counts[0]:>7} {counts[1]:>5} {counts[2]:>4} {counts[3]:>4} {counts[4]:>4} {precision:>9} "
                   f"{(counts[1] + counts[2]) / counts[0]:>6.2f} {ms:>9.0f} {size // len(targets):>6}")
    out.append(f"{'all':<17} {totals[0]:>7} {totals[1]:>5} {totals[2]:>4} {totals[3]:>4} {totals[4]:>4} {'':>9} "
               f"{(totals[1] + totals[2]) / totals[0]:>6.2f}")
    out.append("(answer: the mean length of `impact <target>` in characters; precision over edges into the workspace's own schemas)")
    misses = 0
    lines = []
    for cls, items in by_class.items():
        for r, o in items:
            if o not in ("found", CANDIDATE) and r["critical"] == "yes":
                if o == "unknown":
                    lines.append(f"stop: {r['source']} -> {r['target']} ({cls}): not covered: {', '.join(sorted(set(uncovered[r['source'].lower()])))}")
                else:
                    misses += 1
                    lines.append(f"MISS: {r['source']} -> {r['target']} ({cls}): critical, nothing says it")
            elif o != r["expected"]:
                lines.append(f"{o}: {r['source']} -> {r['target']} ({cls}), expected {r['expected']}")
    if lines:
        out += [""] + lines
    out.append(f"\n{misses} critical row(s) missed silently")
    return "\n".join(out), 1 if misses else 0
