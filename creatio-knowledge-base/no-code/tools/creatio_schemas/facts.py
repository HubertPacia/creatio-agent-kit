"""Read the generated platform facts ledger."""

import json
import re
from pathlib import Path

REFERENCE = Path(__file__).resolve().parents[2] / "reference"
LEDGER = REFERENCE / "facts.jsonl"
FACT_ID = re.compile(r"(?:P-(?:[A-Z]?\d+)(?:\.\d+)?|N-\d+)", re.IGNORECASE)


def load(path: Path = LEDGER) -> list[dict]:
    """Return the fact records in register order."""
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
