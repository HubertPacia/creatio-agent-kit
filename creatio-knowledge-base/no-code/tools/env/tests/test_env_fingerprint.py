"""Checks for env/fingerprint.py (S55-T01):  python tests/test_env_fingerprint.py  (a fake site; no network)."""

import json
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))

import fingerprint  # noqa: E402

INFO = '[INF] - x\n{\n  "coreVersion": "8.3.2.4199",\r\n  "customer": null\n}'


class FakeSite:
    net_core, clio_name = False, "dev"

    def __init__(self, pg=True, installed="2026-01-01"):
        self.pg, self.installed = pg, installed

    def _clio_run(self, args):
        return (0, INFO) if args[0] == "get-info" else (0, "[INF] - clio:   8.1.0.158\n")

    def sql(self, text):
        if "version()" in text:
            if not self.pg:
                raise RuntimeError("sql: no such function")
            return [{"v": "PostgreSQL 18.4 on x86_64-windows"}]
        if "@@VERSION" in text:
            return [{"v": "Microsoft SQL Server 2022 (RTM) - 16.0.1000.6"}]
        if '"SysPackage"' in text:
            assert "like 'Usr%'" in text
            return [{"Name": "UsrPkg", "Version": "1.0", "CreatedOn": self.installed}]
        return [{"Code": "UsrFeatureA", "FeatureState": 1}, {"Code": "UsrFeatureB", "FeatureState": 0}]


def test_keys_and_values():
    data = fingerprint.collect(FakeSite(), "Usr", "Custom", "dev")
    assert set(data) == {"platformVersion", "clio", "framework", "database", "packages", "features", "customLayer", "kind", "fingerprint", "takenAt"}
    assert (data["platformVersion"], data["clio"], data["framework"], data["database"]) == ("8.3.2.4199", "8.1.0.158", "net framework", "PostgreSQL 18.4")
    assert data["packages"] == [{"name": "UsrPkg", "version": "1.0", "installed": "2026-01-01"}]
    assert data["features"] == {"UsrFeatureA": True, "UsrFeatureB": False} and len(data["fingerprint"]) == 64


def test_hash_ignores_dates_and_follows_content():
    a = fingerprint.collect(FakeSite(), now=datetime(2026, 1, 1, tzinfo=timezone.utc))
    b = fingerprint.collect(FakeSite(installed="2027-05-05"), now=datetime(2027, 6, 1, tzinfo=timezone.utc))
    assert a["takenAt"] != b["takenAt"] and a["fingerprint"] == b["fingerprint"]
    assert fingerprint.collect(FakeSite(), "Usr", "Other")["fingerprint"] != a["fingerprint"]


def test_mssql_fallback():
    assert fingerprint.collect(FakeSite(pg=False))["database"] == "MSSQL 16.0.1000.6"


def test_main_writes_beside_the_workspace_without_credentials():
    with tempfile.TemporaryDirectory() as tmp:
        project = Path(tmp) / "project.json"
        project.write_text(json.dumps({"environment": {"url": "https://dev.example.com", "login": "Supervisor", "password": "secret", "clioName": "dev",
                                                       "kind": "dev", "customLayer": "Custom"}, "package": {"prefix": "Usr", "workspace": str(Path(tmp) / "ws")}}), encoding="utf-8")
        import creatio_schemas.environment as environment
        real = environment.Environment.from_project
        environment.Environment.from_project = classmethod(lambda cls, path, **kw: FakeSite())
        try:
            assert fingerprint.main(["--project", str(project)]) == 0
        finally:
            environment.Environment.from_project = real
        text = (Path(tmp) / "ws" / ".creatio-env" / "dev.json").read_text(encoding="utf-8")
        assert "secret" not in text and "example.com" not in text and json.loads(text)["kind"] == "dev"


def test_usage_error():
    assert fingerprint.main([]) == 2


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            print("ok", name)
