"""Generate reference/facts.jsonl from the platform facts register."""

import sys
import json
import re
from pathlib import Path

from creatio_schemas.describe.registry import KINDS
from creatio_schemas.entity.catalog import STOCK_ENTITIES
from creatio_schemas.facts import FACT_ID, LEDGER, REFERENCE

SOURCE = REFERENCE / "platform-facts.md"
CARD = re.compile(r"\bS\d+-T\d+\b")
VERSION = re.compile(r"(?<![\w.])(?:7|8)\.\d+(?:\.\d+){0,2}(?!\w|\.\d)")
WORD = re.compile(r"[\w]+(?:-[\w]+)*")
OBJECTS = {name.casefold(): name for name in STOCK_ENTITIES}
KIND_NAMES = {kind.name.casefold(): kind.name for kind in KINDS}
PROOF = re.compile(
    r"(?:^|(?<=[.(:;,])\s*)"
    r"(?:(?P<scope>8\.\d+(?:\.\d+)?(?: \([^()]+\)| Shell| binaries| target| site and 8\.\d+\.\d+ assemblies)?)[, ]+)?"
    r"(?P<proof>source|build|binaries|reflection|run|sql|read|measured)"
    r"(?P<extra>(?: \+ (?:8\.\d+\.\d+ )?(?:source|build|binaries|run|sql|read|measured))*)"
    r"(?P<deployment> on PostgreSQL)?(?: on `[^`]+`)?"
    r"(?: \((?P<evidence>(?:[^()]|\([^()]*\))*)\))?(?=\.|[);,]| (?:unless|\+ two))",
    re.IGNORECASE,
)
PROOF_NAMES = {"source": "read", "build": "run", "binaries": "read", "reflection": "read"}
SCRIPT_TOOLS = {
    "push.py": ("push_package",),
    "push": ("push_package",),
    "proc.py": ("run_process", "process_runs", "process_timers", "process_error"),
    "objects.py": ("describe_package", "describe_schema", "describe_item", "schema_deps", "schema_impact"),
    "objects": ("describe_package", "describe_schema", "describe_item", "schema_deps", "schema_impact"),
    "pages.py": ("describe_schema", "describe_item", "page_audit"),
    "classicui.py": ("describe_schema", "describe_item", "page_audit"),
    "site.py": ("env_sql", "env_call"),
}
ATTACH = re.compile(r"^attach:[ \t]*(.*)$", re.MULTILINE)
HARD = re.compile(r"^(never|always|must|refuses|fails)\b", re.IGNORECASE)


def parse(path: Path = SOURCE) -> list[dict]:
    """Parse fact paragraphs and unverified table rows with line diagnostics."""
    records = []
    ids = set()
    area = ""
    unverified = False
    source = path.read_text(encoding="utf-8-sig")
    for block in re.finditer(r"(?:^|\n)([^\n]+(?:\n[^\n]+)*)", source):
        line_number = source.count("\n", 0, block.start(1)) + 1
        override = ATTACH.search(block[1])
        text = " ".join(ATTACH.sub("", block[1]).split())
        if block[1].startswith("## ") and "\n" not in block[1]:
            area = text[3:]
            unverified = area.startswith("Not verified")
            continue
        if not area:
            if re.match(r"(?:\*\*P-|\|\s*N-)", text):
                raise ValueError(f"{path.name}:{line_number}: fact outside a section")
            continue
        if unverified:
            for offset, line in enumerate(block[1].splitlines()):
                if line == "| Id | Claim | Owner | The check that would verify it |" or re.fullmatch(r"\|[\s:|\-]+", line):
                    continue
                row = re.fullmatch(r"\| (N-\d+) \| (.+?) \| [^|]+ \| (.+) \|", line)
                if not row:
                    raise ValueError(f"{path.name}:{line_number + offset}: invalid unverified row")
                fact_id, statement, detail = row.groups()
                records.append(_record(fact_id, statement, detail, area, "unverified", "", ids, path, line_number + offset))
        else:
            entry = re.fullmatch(r"\*\*(P-[\w.]+) (.+?)\*\*(?: ?(.*))?", text)
            if not entry or not FACT_ID.fullmatch(entry[1]) or re.search(r"\n\*\*P-", block[1]):
                raise ValueError(f"{path.name}:{line_number}: invalid fact paragraph")
            fact_id, statement, tail = entry.groups()
            detail, _, used_by = (tail or "").partition("used by:")
            records.append(_record(fact_id, statement.rstrip(":"), detail.strip(), area, "verified", used_by, ids, path, line_number,
                                   override[1] if override else None))
    return records


def _record(fact_id, statement, detail, area, status, used_by, ids, path, line_number, override: str | None = None) -> dict:
    if fact_id in ids:
        raise ValueError(f"{path.name}:{line_number}: duplicate fact {fact_id}")
    ids.add(fact_id)
    text = f"{statement} {detail}"
    words = set(WORD.findall(statement.casefold()))
    proof = PROOF.search(text) if status == "verified" else None
    evidence = proof["evidence"] or "" if proof else ""
    cards = CARD.findall(evidence) or CARD.findall(text) or CARD.findall(used_by)
    scope_text = (proof["scope"] or "") + proof["extra"] if proof else ""
    versions = VERSION.findall(scope_text or (text if status == "unverified" else statement))
    scope = {"platform": list(dict.fromkeys(versions))}
    deployments = re.findall(r"\.NET Framework|PostgreSQL", scope_text + (proof["deployment"] or "") if proof else "")
    if deployments:
        scope["deployment"] = list(dict.fromkeys(deployments))
    methods = re.findall(r"[a-z]+", (proof["proof"] + proof["extra"]).lower()) if proof else []
    uses = [item.strip().removesuffix(".") for item in re.split(r",(?![^()]*\))", used_by) if item.strip() not in ("", "-", "-.")]
    if override is None:
        scripts = [re.split(r"[\s(`]", use.lstrip("`"), maxsplit=1)[0] for use in uses]
        attachments = [tool for script in scripts for tool in SCRIPT_TOOLS.get(script, ())]
    else:
        attachments = [tool.strip() for tool in override.split(",") if tool.strip()]
    return {
        "id": fact_id, "statement": statement, "detail": detail, "area": area,
        "scope": scope,
        "status": status,
        "proof": "+".join(dict.fromkeys(PROOF_NAMES.get(kind, kind) for kind in methods)),
        "card": cards[0] if cards else "",
        "usedBy": uses,
        "objects": sorted(OBJECTS[word] for word in words & OBJECTS.keys()),
        "kinds": sorted(KIND_NAMES[word] for word in words & KIND_NAMES.keys()),
        "invalidatedBy": [],
        "attachTo": list(dict.fromkeys(attachments)),
        "severity": "hard" if HARD.match(statement) else "note",
    }


if __name__ == "__main__":
    for _stream in (sys.stdout, sys.stderr):  # S33-T09: a Cyrillic caption must not need PYTHONIOENCODING
        if hasattr(_stream, "reconfigure"):
            _stream.reconfigure(encoding="utf-8")
    records = parse()
    LEDGER.write_bytes("".join(json.dumps(record, ensure_ascii=False) + "\n" for record in records).encode("utf-8"))
    print(f"{len(records)} fact records")
