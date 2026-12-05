"""Checks for env/fingerprint.py (S55-T01):  python tests/test_env_fingerprint.py  (a fake site; no network)."""

import json
import sys
import tempfile
from contextlib import redirect_stdout
from datetime import datetime, timezone
from io import StringIO
from pathlib import Path
from unittest.mock import patch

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


UID = "5d2a1c3e-0000-4000-8000-000000000001"
OTHER = "5d2a1c3e-0000-4000-8000-000000000002"


class MergeSite:
    def sql(self, query):
        if 'from "SysSchema"' in query:
            return [{"Name": "UsrOrder", "UId": UID, "Package": "UsrPkg"}]
        if 'from "SysPackageSqlScript"' in query:
            return [{"UId": OTHER, "Package": "UsrPkg", "NeedInstall": False}]
        if 'from "SysSettings"' in query:
            assert "md5(" in query
            return [{"Code": "UsrSetting", "Value": "digest"}]
        if 'from "SysPackageDependency"' in query:
            return [{"Package": "UsrPkg", "Dependency": "UsrPkg2"}]
        assert query == 'select count(*) as "Count" from "UsrOrder"'
        return [{"Count": "3"}]


def test_merge_collect_and_compare_cli():
    before = fingerprint.collect_merge(MergeSite(), ["UsrOrder", "UsrOrder"])
    assert before == {
        "schemas": {"UsrOrder": [{"uid": UID, "package": "UsrPkg"}]},
        "scripts": {OTHER: [{"Package": "UsrPkg", "NeedInstall": False}]},
        "settings": {"UsrSetting": ["digest"]}, "boundCounts": {"UsrOrder": 3},
        "dependencies": {"UsrPkg": ["UsrPkg2"]},
    }
    after = {**before, "schemas": {"UsrOrder": [{"uid": UID, "package": "UsrPkg2"}]},
             "scripts": {OTHER: [{"Package": "UsrPkg2", "NeedInstall": False}]},
             "dependencies": {"UsrPkg2": ["UsrPkg3"]}}
    with tempfile.TemporaryDirectory() as folder:
        paths = [Path(folder) / name for name in ("before.json", "after.json", "depends.json")]
        for path, payload in zip(paths, (before, after, {"UsrPkg": [], "UsrPkg2": ["UsrPkg3"]})):
            path.write_text(json.dumps(payload), encoding="utf-8")
        args = ["compare", "--merge", str(paths[0]), str(paths[1]), "--dependencies", str(paths[2])]
        output = StringIO()
        with redirect_stdout(output):
            assert fingerprint.main(args + ["--moved-script", OTHER]) == 0
            assert fingerprint.main(args) == 1
        assert "moved UsrOrder: UsrPkg -> UsrPkg2" in output.getvalue()
        assert f"stop: SQL script {OTHER} changed" in output.getvalue()


def test_merge_assertions_report_each_failure():
    before = fingerprint.collect_merge(MergeSite(), ["UsrOrder"])
    for changes, line in (
        ({"schemas": {}}, "stop: schema UsrOrder missing"),
        ({"schemas": {"UsrOrder": before["schemas"]["UsrOrder"] * 2}}, "stop: schema UsrOrder has 2 rows after, expected 1"),
        ({"schemas": {"UsrOrder": [{"uid": OTHER, "package": "UsrPkg"}]}}, "stop: schema UsrOrder UId changed"),
        ({"schemas": {"UsrOrder": [{"uid": UID, "package": "Custom"}]}}, "stop: Custom layer appeared for UsrOrder"),
        ({"settings": {"UsrSetting": ["other digest"]}}, "stop: system setting UsrSetting changed"),
        ({"boundCounts": {"UsrOrder": 2}}, "stop: bound table UsrOrder changed"),
        ({"dependencies": {}}, "stop: dependencies of UsrPkg differ from expected: UsrPkg2"),
        ({"dependencies": {"UsrPkg": ["UsrPkg2", "UsrPkg2"]}}, "stop: dependencies of UsrPkg differ from expected: UsrPkg2"),
    ):
        lines, passed = fingerprint.compare_merge(before, {**before, **changes}, {"UsrPkg": ["UsrPkg2"]})
        assert not passed and line in lines, lines


def test_existing_duplicate_schema_is_only_a_stop_in_the_merge_packages():
    before = fingerprint.collect_merge(MergeSite())
    before["schemas"]["UsrOrder"] *= 2
    assert fingerprint.compare_merge(before, before, {})[1]
    lines, passed = fingerprint.compare_merge(before, before, {"UsrPkg": ["UsrPkg2"]})
    assert not passed and "stop: schema UsrOrder has 2 rows after, expected 1" in lines


def test_merge_capture_cli():
    with tempfile.TemporaryDirectory() as folder:
        out = Path(folder) / "fingerprint.json"
        with patch.object(fingerprint, "open_environment", return_value=MergeSite()):
            assert fingerprint.main(["-e", "dev", "--merge", "--bound-table", "UsrOrder", "--out", str(out)]) == 0
        assert json.loads(out.read_text(encoding="utf-8"))["boundCounts"] == {"UsrOrder": 3}


def test_merge_fingerprint_keeps_the_third_package_layer_and_expects_redirected_dependencies():
    before = fingerprint.collect_merge(MergeSite())
    layers = [{"uid": uid, "package": package}
              for uid, package in ((UID, "UsrBase"), (UID, "UsrParent"), (OTHER, "UsrChild"))]
    before["schemas"] = {"UsrOrder": layers}
    before["dependencies"] = {"Custom": ["UsrChild", "UsrOther"]}
    after = {**before, "schemas": {"UsrOrder": layers[:2]},
             "dependencies": {"Custom": ["UsrOther", "UsrParent"]}}
    expected = {"Custom": ["UsrParent", "UsrOther"]}
    folded = {"UsrOrder": {"UsrChild": "UsrParent"}}
    lines, passed = fingerprint.compare_merge(before, after, expected, folded=folded)
    assert passed and "moved UsrOrder: UsrChild -> UsrParent" in lines, lines
    swapped = {**after, "schemas": {"UsrOrder": [layers[1], {"uid": UID, "package": "UsrOther"}]}}
    lines, passed = fingerprint.compare_merge(before, swapped, expected, folded=folded)
    assert not passed and "stop: schema UsrOrder surviving layers changed" in lines, lines
    changes = {**after, "schemas": {"UsrOrder": layers[1:2]}, "dependencies": before["dependencies"]}
    lines, passed = fingerprint.compare_merge(before, changes, expected, folded=folded)
    assert not passed and "stop: schema UsrOrder has 1 rows after, expected 2" in lines, lines
    assert any(line.startswith("stop: dependencies of Custom") for line in lines), lines


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            print("ok", name)
