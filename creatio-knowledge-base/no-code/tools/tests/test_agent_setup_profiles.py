"""agent_setup.py --check --profile: what each profile would wire (S56-T08). Run: python tests/test_agent_setup_profiles.py"""
import os
import subprocess
import sys
import tempfile
from pathlib import Path

SETUP = Path(__file__).resolve().parents[4] / "agent_setup.py"


def check(*args: str) -> str:
    with tempfile.TemporaryDirectory() as home:  # an empty home: no stored profile, nothing written by --check
        env = {**os.environ, "HOME": home, "USERPROFILE": home}
        r = subprocess.run([sys.executable, str(SETUP), "--check", *args], capture_output=True, text=True, encoding="utf-8", env=env)
        assert not list(Path(home).rglob("creatio-agent-kit.json")), "--check must not write the profile"
        return r.stdout


def test_lite():
    out = check("--profile", "lite")
    assert "Profile: lite" in out
    assert "Servers: creatio-kb (CREATIO_KB_ROLE=dev), context7" in out and "creatio-tests" not in out
    assert "Skills: creatio-kb, creatio-dev" in out and "creatio-author" not in out


def test_team_is_default():
    out = check()
    assert "Profile: team" in out and "Servers: creatio-kb, creatio-tests" in out
    assert "creatio-author" in out and "creatio-tester" in out


def test_unknown_profile():
    r = subprocess.run([sys.executable, str(SETUP), "--check", "--profile", "x"], capture_output=True, text=True)
    assert r.returncode != 0 and "unknown profile" in r.stderr


def test_doctor_prints_one_json_object_and_exits_by_readiness():  # S55-T01
    import json
    r = subprocess.run([sys.executable, str(SETUP), "--doctor"], capture_output=True, text=True, encoding="utf-8")
    report = json.loads(r.stdout)  # nothing but the JSON on stdout
    assert set(report) == {"ready", "checks"} and {"python", "venv", "mcp_servers", "skills", "clio"} <= set(report["checks"])
    for check in report["checks"].values():
        assert set(check) == {"status", "detail", "fix"} and check["status"] in ("ok", "failed")
        assert (check["status"] == "failed") == bool(check["fix"])  # a failed check names its fix, an ok one does not
    assert report["ready"] == all(c["status"] == "ok" for c in report["checks"].values()) and r.returncode == (0 if report["ready"] else 1)


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            print("ok", name)
