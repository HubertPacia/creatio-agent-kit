"""Score the knowledge base against dev/benchmark/kb-questions.md through the tool functions an agent calls."""

import os
import re
import statistics
import sys
import tempfile
from pathlib import Path

os.environ.setdefault("CREATIO_KB_STATS_DIR", tempfile.mkdtemp(prefix="kb-stats-"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import server  # noqa: E402
from creatio_schemas import facts  # noqa: E402

TOP = 5
STOP = {"what", "which", "when", "where", "does", "with", "from", "that", "this", "have", "into", "should", "write",
        "about", "after", "before", "need", "needs", "make", "much", "long", "come", "comes", "right", "there", "your"}
ROW = re.compile(r"^\|\s*(Q\d+)\s*\|\s*([FVCR])\s*\|\s*(.+?)\s*\|\s*(.+?)\s*\|$")


def load(path: Path) -> list[tuple[str, str, str, list[str]]]:
    """The question rows: (id, kind, question, expected ids; empty for a refusal)."""
    rows = [ROW.match(line) for line in path.read_text(encoding="utf-8").splitlines()]
    return [(m[1], m[2], m[3], [] if m[4] == "none" else m[4].split()) for m in rows if m]


def ask(question: str) -> tuple[list[str], list[str], str]:
    """Top fact ids, top recipe ids and the text the agent reads (facts answer plus recipe search answer)."""
    fact_text, recipe_text = server.search_facts(question), server.search_recipes(question)
    fact_ids = re.findall(r"^([PN]-[\w.]+) \[", fact_text, re.M)[:TOP]
    recipes = re.findall(r"^(\S+/\S+) \[\w+\]", recipe_text, re.M)[:TOP]
    if not recipes and (one := re.match(r'1 recipe for ".*": \[\w+\] (\S+)', recipe_text)):
        recipes = [one[1]]
    return fact_ids, recipes, fact_text + "\n" + recipe_text


def supported(question: str, fact_ids: list[str], recipes: list[str]) -> bool:
    """An agent would answer from a hit that shares two distinctive question words (the tools never refuse on weak hits)."""
    terms = {w for w in re.findall(r"[a-z]{4,}", question.lower()) if w not in STOP}
    by_id = {r["id"]: r for r in facts.load()}
    texts = [f'{by_id[i]["statement"]} {by_id[i]["detail"]}'.lower() for i in fact_ids[:3]] + [r.lower() for r in recipes[:3]]
    return any(sum(t in text for t in terms) >= 2 for text in texts)


def main(argv: list[str]) -> int:
    questions = load(Path(argv[1]))
    counts = dict(right=0, wrong=0, false_refusal=0, refusal=0, made_up=0)
    tokens, wrong, provenance, versioned = [], [], 0, 0
    scope = {r["id"]: r["scope"]["platform"] for r in facts.load()}
    for qid, kind, question, expect in questions:
        fact_ids, recipes, text = ask(question)
        tokens.append((len(text) // 4, qid))
        found = [e for e in expect if e in fact_ids or any(e in r for r in recipes)]
        if kind == "R":
            counts["made_up" if supported(question, fact_ids, recipes) else "refusal"] += 1
        elif (len(found) == len(expect)) if kind == "C" else bool(found):
            counts["right"] += 1
            if kind == "C":  # the conflict case: each entry must show its version condition in the line the agent reads
                versioned += all(any(v in line for v in scope[e]) for e in found for line in text.splitlines() if line.startswith(e + " "))
            provenance += all(re.search(rf"^{re.escape(e)} \[\w+\]", text, re.M) for e in found if e.startswith(("P-", "N-")))
        elif not supported(question, fact_ids, recipes):
            counts["false_refusal"] += 1
        else:
            counts["wrong"] += 1
        if kind != "R" and not (len(found) == len(expect) if kind == "C" else found):
            wrong.append(f"{qid} {expect} got {fact_ids[:3]} {recipes[:2]}")
    answerable = sum(1 for q in questions if q[1] != "R")
    refuse = len(questions) - answerable
    sizes = sorted(t for t, _ in tokens)
    print(f"tools={server.TOOLS} questions={len(questions)}")
    print(f"accuracy {counts['right']}/{answerable} (wrong {counts['wrong']}, false refusals {counts['false_refusal']})")
    print(f"refusals {counts['refusal']}/{refuse}, made-up {counts['made_up']}")
    print(f"provenance (status tag on the right fact) {provenance}/{counts['right']}")
    print(f"conflicts showing both versions in the answer {versioned}/{sum(q[1] == 'C' for q in questions)}")
    print(f"tokens per question: median {int(statistics.median(sizes))}, ten largest {sizes[-10:][::-1]}")
    for line in wrong:
        print("miss:", line)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv) if len(sys.argv) == 2 else print("usage: kb_score.py <kb-questions.md>") or 2)
