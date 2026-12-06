"""Checks for sync_tool_docs.py:  python tests/test_sync_tool_docs.py  (runs on a temp copy of the tools folder)."""

import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

TOOLS = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(TOOLS))
from creatio_schemas.facts import load  # noqa: E402
from sync_facts import parse  # noqa: E402

IGNORE = shutil.ignore_patterns("__pycache__", "fixtures", ".creatio-*")


def run(root: Path) -> str:
    return subprocess.run([sys.executable, str(root / "sync_tool_docs.py")], capture_output=True, text=True, check=True, cwd=root).stdout


def test_block_is_written_and_a_second_run_changes_nothing():
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp) / "tools"
        shutil.copytree(TOOLS, root, ignore=IGNORE)
        run(root)
        first = {p: p.read_bytes() for p in root.glob("*/README.md")}
        again = run(root)
        assert all(line.startswith("same") for line in again.splitlines()) and again
        assert first == {p: p.read_bytes() for p in root.glob("*/README.md")}
        objects = (root / "objects" / "README.md").read_text(encoding="utf-8")
        assert "<!-- commands:start -->" in objects and "| `probe` | compare the metadata with the table" in objects
        assert "python objects.py column   <package> <Object> add <Name>" in objects
        assert "### env sql" in (root / "env" / "README.md").read_text(encoding="utf-8")
        # a stale block is rewritten; text outside the markers is untouched
        bare = root / "dcm" / "README.md"
        text = bare.read_bytes().decode("utf-8")
        start, end = text.index("<!-- commands:start -->") + len("<!-- commands:start -->"), text.index("<!-- commands:end -->")
        bare.write_bytes((text[:start] + "\nSTALE\n" + text[end:]).encode("utf-8"))
        run(root)
        assert bare.read_bytes().decode("utf-8") == text
        # a README without the markers gets them under `## Commands`, before its first `##`
        bare.write_bytes(text[:text.index("## Commands")].encode("utf-8") + text[text.index("## Conditions"):].encode("utf-8"))
        run(root)
        assert bare.read_bytes().decode("utf-8") == text


def test_the_repository_readmes_are_in_sync():
    out = run(TOOLS)
    assert all(line.startswith("same") for line in out.splitlines()), out  # run the script and commit the READMEs


def test_the_facts_ledger_is_in_sync():
    records = parse()
    assert load() == records
    assert sum(record["status"] == "verified" for record in records) == 156
    assert sum(record["status"] == "unverified" for record in records) == 14
    by_id = {record["id"]: record for record in records}
    assert by_id["P-2.26"]["scope"] == {"platform": ["8.3.2"]}
    assert by_id["P-1.16"]["proof"] == "run+read"
    assert by_id["P-5.5"]["scope"]["deployment"] == [".NET Framework"]


def test_fact_attachments_and_severity():
    with tempfile.TemporaryDirectory() as tmp:
        source = Path(tmp) / "platform-facts.md"
        source.write_text(
            '## Data\n\n'
            '**P-1 Never omit UsrOrder.** 8.3, run. used by: `push.py (UsrPkg)`, `push.py`, unknown.py.\n\n'
            '**P-2 UsrOrder can be read.** 8.3, run. used by: `proc.py validate`.\n'
            'attach: env_sql, describe_schema, env_sql\n\n'
            '**P-3 Always check UsrOrder.** 8.3, run. used by: `push.py`.\nattach:\n',
            encoding="utf-8",
        )
        inferred, overridden, cleared = parse(source)
        assert inferred["attachTo"] == ["push_package"] and inferred["severity"] == "hard"
        assert overridden["attachTo"] == ["env_sql", "describe_schema"] and overridden["severity"] == "note"
        assert overridden["usedBy"] == ["`proc.py validate`"] and cleared["attachTo"] == []


def test_malformed_facts_report_the_line():
    cases = [
        ("**P-1 UsrOrder**", 1, "fact outside a section"),
        ("## Data\n\n**P-X UsrOrder**", 3, "invalid fact paragraph"),
        ("## Data\n\n**P-1 UsrOrder**\n**P-2 UsrOrder**", 3, "invalid fact paragraph"),
        ("## Data\n\n**P-1 UsrOrder**\n\n**P-1 UsrOrder**", 5, "duplicate fact"),
        ("## Not verified\n\n| N-X | UsrOrder | middle | run |", 3, "invalid unverified row"),
    ]
    with tempfile.TemporaryDirectory() as tmp:
        source = Path(tmp) / "platform-facts.md"
        for text, line, reason in cases:
            source.write_text(text, encoding="utf-8")
            try:
                parse(source)
            except ValueError as exc:
                assert str(exc).startswith(f"platform-facts.md:{line}: {reason}")
            else:
                raise AssertionError(f"parser accepted {reason}")


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            print("ok", name)
