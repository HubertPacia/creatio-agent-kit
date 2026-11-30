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


def task(tmp: str, second: bool) -> Path:
    t = Path(tmp)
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


if __name__ == "__main__":
    test_manifest_with_hashes()
    test_missing_artifact_exits_1()
    print("test_evidence: ok")
