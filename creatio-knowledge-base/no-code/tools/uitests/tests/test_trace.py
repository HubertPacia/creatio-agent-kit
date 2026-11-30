"""traceability: python tests/test_trace.py (no site)."""

import contextlib
import io
import json
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from trace import main  # noqa: E402

PLAN = """# 007 Plan

| AC | Action | Expected result | Tier |
|---|---|---|---|
| AC-01 | push the package | `UsrShipment.UsrLabel` exists | probe |
| AC-02 | `ShipmentLabel.Build("Parcel", 7)` | `PARCEL-0007` | unit |
"""


def build(tmp: str) -> tuple[Path, Path]:
    root = Path(tmp)
    task, tests = root / "007-label", root / "ws" / "tests" / "UsrPkg"
    (task / "evidence").mkdir(parents=True)
    (task / "plan.md").write_text(PLAN, encoding="utf-8")
    (task / "schemas.json").write_text(json.dumps({"task": "007", "schemas": ["UsrShipment", "UsrOrder"]}), encoding="utf-8")
    (task / "evidence" / "manifest.json").write_text(
        json.dumps({"criteria": {"AC-01": {"artifact": "evidence/AC-01-run-1.txt"}, "AC-02": {"artifact": None}}}), encoding="utf-8")
    for rel, text in {"integration/007-AC-01.act": "# ac: AC-01\n# task: 007\n", "integration/007-AC-09.act": "# ac: AC-09\n# task: 007\n",
                      "integration/003-AC-01.act": "# ac: AC-01\n# task: 003\n"}.items():
        (tests / rel).parent.mkdir(parents=True, exist_ok=True)
        (tests / rel).write_text(text, encoding="utf-8")
    project = root / "project.json"
    project.write_text(json.dumps({"package": {"name": "UsrPkg", "workspace": "ws"}}), encoding="utf-8")
    return task, project


def run(*args: str) -> tuple[int, str]:
    out = io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
        code = main(list(args))
    return code, out.getvalue()


def test_rows_and_orphans() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        task, project = build(tmp)
        code, out = run(str(task), "--project", str(project))
        assert code == 1, code
        assert "AC-01 | artifacts: 1 | cases: 1 (backend 1) | evidence: ok" in out, out  # the case of task 003 is not counted
        assert "AC-02 | artifacts: 0 | cases: 0 | evidence: none" in out, out
        assert "orphan - cases naming no criterion of the task: UsrPkg/integration/007-AC-09.act" in out, out
        assert "orphan - schemas no criterion names: UsrOrder" in out, out
        assert "orphan - criteria with no case: AC-02" in out, out
        assert "orphan - criteria with no evidence: AC-02" in out, out
        code, out = run(str(task), "--project", str(project), "--md")
        assert out.startswith("| AC | Artifacts | Cases | Evidence |") and "| AC-01 | artifacts: 1 |" in out, out


def test_clean_task_exits_zero() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        task, project = build(tmp)
        (task / "plan.md").write_text(PLAN.split("| AC-02")[0].replace("push the package", "push `UsrOrder`"), encoding="utf-8")
        (task / "evidence" / "manifest.json").write_text(json.dumps({"criteria": {"AC-01": {"artifact": "e"}}}), encoding="utf-8")
        (project.parent / "ws" / "tests" / "UsrPkg" / "integration" / "007-AC-09.act").unlink()
        (task / "schemas.json").write_text(json.dumps({"task": "007", "schemas": ["UsrOrder"]}), encoding="utf-8")
        code, out = run(str(task), "--project", str(project))
        assert code == 0 and out.strip() == "AC-01 | artifacts: 1 | cases: 1 (backend 1) | evidence: ok", (code, out)


if __name__ == "__main__":
    test_rows_and_orphans()
    test_clean_task_exits_zero()
    print("test_trace: ok")
