"""evidence manifest: python tests/test_evidence.py (no site)."""

import contextlib
import hashlib
import io
import json
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from evidence import main  # noqa: E402

REPORT = """# 001 Success report

| AC | Result | Evidence |
|---|---|---|
| AC-01 | pass | `objects.py probe UsrPkg UsrOrder`: ok, `evidence/AC-01-run-1.txt` |
| AC-02 | pass | `tests/UsrPkg/integration/001-AC-02.act`: PASS, `evidence/AC-02-run-1.txt` |
"""


FROZEN_PLAN = """| AC | Action | Expected result | Tier |
|---|---|---|---|
| AC-01 | probe | column exists | probe |
| AC-02 | case | record saved | backend |
"""


def task(tmp: str, second: bool, freeze: bool = True) -> Path:
    t = Path(tmp)
    (t / "plan.md").write_text(FROZEN_PLAN, encoding="utf-8")
    (t / "schemas.json").write_text('{"task": "001"}', encoding="utf-8")
    if freeze:
        cmd("freeze", str(t))
    (t / "evidence").mkdir()
    (t / "success-report.md").write_text(REPORT, encoding="utf-8")
    (t / "evidence" / "AC-01-run-1.txt").write_bytes(b"ok\n")
    if second:
        (t / "evidence" / "AC-02-run-1.txt").write_bytes(b"PASS\n")
    return t


def run(t: Path) -> tuple[int, str]:
    out = io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
        code = main(["manifest", str(t), "--report", "success-report.md"])
    return code, out.getvalue().strip()


def test_manifest_with_hashes() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        t = task(tmp, True)
        code, last = run(t)
        assert code == 0 and last == "manifest: 2 criteria, 2 artifacts, site -", (code, last)
        crit = json.loads((t / "evidence" / "manifest.json").read_text(encoding="utf-8"))["criteria"]
        assert crit["AC-01"]["sha256"] == hashlib.sha256(b"ok\n").hexdigest()
        assert crit["AC-01"]["proofType"] == "probe" and crit["AC-02"]["proofType"] == "backend"
        assert crit["AC-02"]["artifact"] == "evidence/AC-02-run-1.txt"


def test_missing_artifact_exits_1() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        t = task(tmp, False)
        code, last = run(t)
        assert code == 1 and last == "manifest: 2 criteria, 1 artifacts, site -", (code, last)
        crit = json.loads((t / "evidence" / "manifest.json").read_text(encoding="utf-8"))["criteria"]
        assert crit["AC-02"]["artifact"] is None and crit["AC-01"]["artifact"]


PLAN = """# 001 Plan

## Acceptance criteria

| AC | Action | Expected result | Tier |
|---|---|---|---|
| AC-01 | push | column exists | probe |
| AC-02 | build | label | unit |
"""


def cmd(*args: str) -> tuple[int, str]:
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = main(list(args))
    return code, (out.getvalue() + err.getvalue()).strip()


def test_lock_refuses_a_changed_row() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        t = task(tmp, True)
        (t / "plan.md").write_text(PLAN, encoding="utf-8")
        (t / "schemas.json").write_text('{"task": "001"}', encoding="utf-8")
        assert cmd("freeze", str(t))[0] == 0
        assert "acceptance" in json.loads((t / "schemas.json").read_text(encoding="utf-8"))
        assert cmd("check-lock", str(t)) == (0, "lock: ok")
        (t / "plan.md").write_text(PLAN.replace("label", "other label"), encoding="utf-8")
        code, msg = cmd("check-lock", str(t))
        assert code == 1 and msg.startswith("acceptance criteria changed since the plan was frozen"), (code, msg)
        code, msg = run(t)  # the manifest refuses too and writes nothing
        assert code == 1 and not (t / "evidence" / "manifest.json").exists(), (code, msg)
        (t / "plan.md").write_text(PLAN + "\nprose after the table\n", encoding="utf-8")  # only the rows are hashed
        assert cmd("check-lock", str(t))[0] == 0


def test_manifest_hashes_and_package_check() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        t = task(tmp, True)
        pkg = Path(tmp) / "pkg"
        pkg.mkdir()
        (pkg / "a.txt").write_bytes(b"one")
        assert cmd("manifest", str(t), "--report", "success-report.md", "--package", str(pkg))[0] == 0
        man = json.loads((t / "evidence" / "manifest.json").read_text(encoding="utf-8"))
        assert len(man["packageHash"]) == 64 and man["treeHash"]  # tree is - or a git tree hash
        assert cmd("check-package", str(t), "--package", str(pkg))[0] == 0
        (pkg / "a.txt").write_bytes(b"two")
        assert cmd("check-package", str(t), "--package", str(pkg))[0] == 1
        assert cmd("manifest", str(t), "--report", "success-report.md")[0] == 0
        assert json.loads((t / "evidence" / "manifest.json").read_text(encoding="utf-8"))["packageHash"] == "-"


def gate(tmp: str, report: str | None = None, freeze: bool = True, files: dict | None = None) -> tuple[Path, int, str]:
    t = task(tmp, True, freeze)
    for name, data in (files or {}).items():
        (t / "evidence" / name).write_bytes(data)
    if report is not None:
        (t / "success-report.md").write_text(report, encoding="utf-8")
    code, msg = cmd("manifest", str(t), "--report", "success-report.md")
    return t, code, msg


def test_gate_refuses_without_a_freeze() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        t, code, msg = gate(tmp, freeze=False)
        assert code == 1 and msg == "acceptance table not frozen: the author runs evidence.py freeze after the human's approval", msg
        assert not (t / "evidence" / "manifest.json").exists()
        assert cmd("check-lock", str(t))[0] == 1


def test_gate_refuses_a_missing_or_duplicated_criterion() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        _, code, msg = gate(tmp, REPORT.replace("| AC-02 |", "| AC-09 |"))
        assert code == 1 and "AC-02: in the AC table, not in the report" in msg, msg
    with tempfile.TemporaryDirectory() as tmp:
        _, code, msg = gate(tmp, REPORT + REPORT.splitlines()[-1] + "\n")
        assert code == 1 and "AC-02: listed twice in the report" in msg, msg


def test_gate_refuses_a_probe_under_a_case_tier_and_a_failed_runner() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        _, code, msg = gate(tmp, REPORT.replace("`tests/UsrPkg/integration/001-AC-02.act`: PASS", "`objects.py probe`: ok"))
        assert code == 1 and "AC-02: tier backend needs a .act case run" in msg, msg
    with tempfile.TemporaryDirectory() as tmp:
        t, code, msg = gate(tmp, files={"AC-02-run-1.txt": b"1 passed, 1 failed\n"})
        assert code == 1 and "AC-02: pass, but the artifact holds a failed or blocked runner result" in msg, msg
    with tempfile.TemporaryDirectory() as tmp:
        _, code, msg = gate(tmp, files={"AC-02-run-1.txt": b"2 passed, 0 failed\n"})
        assert code == 0, msg


def test_gate_refuses_an_empty_artifact() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        _, code, msg = gate(tmp, files={"AC-02-run-1.txt": b""})
        assert code == 1 and "AC-02: pass without an artifact in evidence/" in msg, msg


def test_check_package_refuses_changed_artifact_other_site_and_other_tree() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        t = task(tmp, True)
        pkg = Path(tmp) / "pkg"
        pkg.mkdir()
        (pkg / "a.txt").write_bytes(b"one")
        assert cmd("manifest", str(t), "--report", "success-report.md", "--site", "abcdef123456", "--package", str(pkg))[0] == 0
        assert cmd("check-package", str(t), "--package", str(pkg), "--site", "abcdef123456")[0] == 0
        code, msg = cmd("check-package", str(t), "--package", str(pkg), "--site", "zzzzzzzz")
        assert code == 1 and msg == "the report is for site abcdef12, not zzzzzzzz", msg
        man = t / "evidence" / "manifest.json"
        data = json.loads(man.read_text(encoding="utf-8"))
        data["treeHash"] = "0" * 40
        man.write_text(json.dumps(data), encoding="utf-8")
        assert "treeHash" in cmd("check-package", str(t), "--package", str(pkg))[1]
        data["treeHash"] = "-"
        man.write_text(json.dumps(data), encoding="utf-8")
        (t / "evidence" / "AC-02-run-1.txt").write_bytes(b"PASS edited\n")
        assert cmd("check-package", str(t), "--package", str(pkg)) == (1, "AC-02: the artifact changed after the run")


if __name__ == "__main__":
    test_gate_refuses_without_a_freeze()
    test_gate_refuses_a_missing_or_duplicated_criterion()
    test_gate_refuses_a_probe_under_a_case_tier_and_a_failed_runner()
    test_gate_refuses_an_empty_artifact()
    test_check_package_refuses_changed_artifact_other_site_and_other_tree()
    test_lock_refuses_a_changed_row()
    test_manifest_hashes_and_package_check()
    test_manifest_with_hashes()
    test_missing_artifact_exits_1()
    print("test_evidence: ok")
