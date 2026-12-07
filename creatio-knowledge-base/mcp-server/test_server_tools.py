"""MCP push tool checks with a temporary fixture and no environment."""

import contextlib
import importlib
import json
import re
import os
import shutil
import sys
import tempfile
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("CREATIO_KB_STATS_DIR", tempfile.mkdtemp(prefix="kb-stats-"))  # the calls below must not write the real .stats/

import server

TOOLS = Path(__file__).resolve().parent.parent / "no-code" / "tools"
sys.path.insert(0, str(TOOLS / "push" / "tests"))
from test_push_tools import FakeClio, add_process  # noqa: E402

push_module = importlib.import_module("creatio_schemas.push")


def test_dry_run_uses_the_library_without_starting_processes():
    source = next(p for p in (TOOLS / "process" / "tests" / "fixtures").iterdir()
                  if (p / "descriptor.json").is_file())
    with tempfile.TemporaryDirectory() as tmp:
        pkg = Path(tmp) / "UsrPkg"
        shutil.copytree(source, pkg)
        add_process(pkg)
        fake = FakeClio()
        def only_git(args, **kwargs):  # a dry run reads git for the drift (S62-T04); any other process is a failure
            if args and args[0] == "git":  # the fixture is no repository: the drift is skipped, not failed
                return push_module.subprocess.CompletedProcess(args, 128, stdout="", stderr="fatal: not a git repository")
            raise AssertionError(f"dry run started a process: {args}")
        with patch.object(push_module, "Clio", return_value=fake), \
             patch.object(push_module.subprocess, "run", side_effect=only_git):
            output = server.push_package(str(pkg), "dev", dry_run=True)
        assert all(call[0][0] == "sql-rows" for call in fake.calls), fake.calls  # a dry run reads (the drift query), never writes
        for cmd in ("execute-sql-script", "push-pkg", "last-compilation-log"):
            assert "clio " + cmd in output, output
        assert "compile-configuration" not in output, output
        assert output.endswith("exit code 0"), output


def test_a_package_name_is_found_through_the_project_workspace():
    with tempfile.TemporaryDirectory() as tmp:
        pkg = Path(tmp) / "ws" / "packages" / "UsrPkg"
        pkg.mkdir(parents=True)
        (pkg / "descriptor.json").write_text("{}", encoding="utf-8")
        project = Path(tmp) / "project.json"
        project.write_text('{"paths": {"workspace": "ws"}}', encoding="utf-8")
        seen = []
        with patch.object(push_module, "Clio", return_value=FakeClio()), \
             patch.object(push_module, "push", side_effect=lambda package, *a, **k: seen.append(package) or 0):
            assert server.push_package("UsrPkg", "dev", project=str(project)).endswith("exit code 0")
            assert server.push_package("UsrNone", "dev", project=str(project)).startswith("error: package must be a folder")
        assert seen == [pkg]


def test_invalid_arguments_are_refused_before_calling_clio():
    with tempfile.TemporaryDirectory() as tmp:
        with patch.object(push_module, "Clio", side_effect=AssertionError("Clio must not start")):
            assert server.push_package(tmp, "dev").startswith("error:")
            (Path(tmp) / "descriptor.json").write_text("{}", encoding="utf-8")
            assert server.push_package(tmp, "  ").startswith("error:")


def test_v2_options_are_forwarded_and_failure_reason_survives():
    with tempfile.TemporaryDirectory() as tmp:
        pkg = Path(tmp)
        (pkg / "descriptor.json").write_text("{}", encoding="utf-8")
        def fake_push(package, env, clio, probe, dry_run, log, **kwargs):
            assert package == pkg and env == "dev" and probe and dry_run
            assert kwargs == {
                "project": Path("project.json"), "tasks": Path("tasks"), "task": Path("tasks/UsrTask"),
                "force": True, "baseline": Path("baseline.txt"), "skip_drift": True,
                "skip_foreign_files": True, "skip_sql_dates": True, "skip_compile_package": True,
                "allow_removed": ["UsrGone", "UsrOld"], "skip_stale_bin": True, "build": False,
            }
            log("push FAILED at compilation: new errors")
            return 1
        with patch.object(push_module, "Clio", return_value=FakeClio()), patch.object(push_module, "push", side_effect=fake_push):
            output = server.push_package(str(pkg), "dev", True, True, "project.json", "tasks", "tasks/UsrTask",
                                         True, "baseline.txt", True, True, True, True, "UsrGone,UsrOld", skip_stale_bin=True)
        assert "new errors" in output and output.endswith("exit code 1")



def test_push_package_with_a_page_saves_that_page_only():
    """S44-T03: `page` runs push_page (update-page + verify), not the package install."""
    import creatio_schemas.push_page as push_page_module
    with tempfile.TemporaryDirectory() as tmp:
        pkg = Path(tmp) / "UsrPkg"
        pkg.mkdir()
        (pkg / "descriptor.json").write_text('{"Descriptor": {"Name": "UsrPkg", "UId": "00000000-0000-0000-0000-000000000001"}}', encoding="utf-8")
        seen = {}

        def fake(package, page, env, clio, verify_fn, dry_run=False, force=False):
            seen.update(package=package, page=page, env=env, dry_run=dry_run, force=force)
            return ["update-page: dry run ok (UsrPkg, replace)"], 0
        with patch.object(push_page_module, "push_page", side_effect=fake), \
                patch.object(push_module, "push", side_effect=AssertionError("the package must not be installed")):
            out = server.push_package(str(pkg), "dev", dry_run=True, page=" UsrOrder_FormPage ")
        assert out == "update-page: dry run ok (UsrPkg, replace)\nexit code 0", out
        assert seen == {"package": pkg, "page": "UsrOrder_FormPage", "env": "dev", "dry_run": True, "force": False}, seen
        with patch.object(push_page_module, "push_page", side_effect=ValueError("UsrX is not a Freedom UI page")):
            out = server.push_package(str(pkg), "dev", dry_run=True, page="UsrX")
        assert out == "error: ValueError: UsrX is not a Freedom UI page\nexit code 2", out


def test_push_package_passes_build_to_the_push():
    """S47-T05: `build=True` reaches push(..., build=True); the default is False."""
    with tempfile.TemporaryDirectory() as tmp:
        pkg = Path(tmp) / "UsrPkg"
        pkg.mkdir()
        (pkg / "descriptor.json").write_text('{"Descriptor": {"Name": "UsrPkg"}}', encoding="utf-8")
        seen = []

        def fake(*args, **kwargs):
            seen.append(kwargs["build"])
            return 0
        with patch.object(push_module, "push", side_effect=fake):
            server.push_package(str(pkg), "dev", dry_run=True)
            server.push_package(str(pkg), "dev", dry_run=True, build=True)
        assert seen == [False, True], seen


def test_shell_source_answers_through_the_library_and_names_an_error():
    """S44-T02: the tool hands the site, the pattern and the paging to creatio_schemas.shell; an error is `error: <type>: ...`."""
    import creatio_schemas.shell as shell_module
    seen = {}

    def fake(env, pattern, context, limit, offset):
        seen.update(pattern=pattern, context=context, limit=limit, offset=offset)
        return "1 hit(s) of /QuickFilter/ in abcdef12"
    with patch.object(server, "_site", return_value="site"), patch.object(shell_module, "shell_source", side_effect=fake):
        assert server.shell_source("dev", "QuickFilter", 1, 5, 10) == "1 hit(s) of /QuickFilter/ in abcdef12"
        assert seen == {"pattern": "QuickFilter", "context": 1, "limit": 5, "offset": 10}, seen
    with patch.object(server, "_site", return_value="site"), \
            patch.object(shell_module, "shell_source", side_effect=RuntimeError("the shell page names no main.<hash>.js bundle")):
        assert server.shell_source("dev", "x") == "error: RuntimeError: the shell page names no main.<hash>.js bundle"


def test_the_push_answer_is_the_summary_with_a_details_file():
    with tempfile.TemporaryDirectory() as tmp:
        pkg = Path(tmp) / "UsrPkg"
        pkg.mkdir()
        (pkg / "descriptor.json").write_text('{"Descriptor": {"Name": "UsrPkg", "UId": "00000000-0000-0000-0000-000000000001"}}', encoding="utf-8")
        add_process(pkg)
        task = Path(tmp) / "UsrTask"
        with patch.object(push_module, "Clio", return_value=FakeClio()), patch.object(push_module, "_git", return_value=None):
            output = server.push_package(str(pkg), "dev", task=str(task), skip_drift=True, skip_sql_dates=True)
        lines = output.splitlines()
        assert lines[-1] == "exit code 0" and not any(line.startswith("  ") for line in lines), output
        assert "script compile: ok (0 compiled, 1 not checked)" in lines and not any(line.startswith("publish") for line in lines)
        details = Path(next(line for line in lines if line.startswith("details: "))[len("details: "):])
        assert details.parent == task and "  process UsrProcess: script compile not checked (no binaries)" in details.read_text(encoding="utf-8")


def test_raised_failure_keeps_prior_log_and_error():
    with tempfile.TemporaryDirectory() as tmp:
        pkg = Path(tmp)
        (pkg / "descriptor.json").write_text("{}", encoding="utf-8")
        def fake_push(*args, log, **kwargs):
            log("step started")
            raise RuntimeError("specific failure")
        with patch.object(push_module, "Clio", return_value=FakeClio()), patch.object(push_module, "push", side_effect=fake_push):
            output = server.push_package(str(pkg), "dev")
        assert "step started" in output and "error: specific failure" in output
        assert output.endswith("exit code 2")


env_module = importlib.import_module("creatio_schemas.environment")


class FakeEnv:
    clio_name, url = "dev", "https://site.example/"

    def __init__(self):
        self.calls = []

    def sql(self, text, counts=None):
        self.calls.append(("sql", text))
        if "boom" in text:
            raise RuntimeError("sql: [ERR] relation does not exist")
        return [{"Name": "UsrOrder", "ModifiedOn": "2026-11-10"}, {"Name": "Ünïcode", "ModifiedOn": None}]

    def request(self, method, path, body=None, params=None):
        self.calls.append((method, path, body))
        return env_module.Response(200, '{"d": 1}') if path.startswith("rest/") else env_module.Response(500, "<html>fault</html>")

    def odata(self, entity, select=None, filter=None, top=None, orderby=None, skip=None, expand=None):
        self.calls.append((entity, select, filter, top))
        return [{"Id": "1", "Name": "A"}]


def test_env_tools_use_the_environment_layer():
    fake = FakeEnv()
    with patch.object(env_module.Environment, "from_clio", staticmethod(lambda name, **kw: fake)):
        assert server.env_sql("dev", 'select 1').splitlines() == ['{"Name": "UsrOrder", "ModifiedOn": "2026-11-10"}', '{"Name": "Ünïcode", "ModifiedOn": null}']
        assert server.env_sql("dev", "select boom").startswith("error: sql: [ERR]")
        assert "1 more" in server.env_sql("dev", "select 1", limit=1)
        assert server.env_call("dev", "post", "/rest/UsrSvc/Ping", '{"a": 1}') == 'status: 200\n{\n  "d": 1\n}'
        assert fake.calls[-1] == ("POST", "rest/UsrSvc/Ping", {"a": 1})
        assert server.env_call("dev", "GET", "ServiceModel/X.svc/Y").startswith("error: 500:")
        assert server.env_call("dev", "GET", "rest/x", "{not json").startswith("error:")
        assert server.env_odata("dev", "Contact", "Id, Name", "Name eq 'A'", 5) == '{"Id": "1", "Name": "A"}'
        assert fake.calls[-1] == ("Contact", ["Id", "Name"], "Name eq 'A'", 5)
    assert server.env_sql(" ", "select 1").startswith("error: env must be")


def test_schema_layers_reads_custom_layer_from_project():
    import json
    rows = [{"package": "Base", "extendParent": "false", "sl": "0", "pl": "0", "body": "", "size": 10, "md5": "a" * 32},
            {"package": "UsrCustom", "extendParent": "true", "sl": "1", "pl": "1", "body": "", "size": 5, "md5": "b" * 32}]
    fake = FakeEnv()
    fake.sql = lambda text, counts=None: rows
    with tempfile.TemporaryDirectory() as tmp, patch.object(env_module, "open_environment", lambda env, project, **kw: fake):
        project = Path(tmp) / "project.json"
        project.write_text(json.dumps({"environment": {"customLayer": "UsrCustom"}}), encoding="utf-8")
        text = server.schema_layers(str(project), "UsrOrderPage")
        assert text.startswith("UsrOrderPage on dev: 2 copies") and text.endswith("Custom layer present: UsrCustom - it cannot be deleted by the tools; the human removes it on the site"), text
        assert "Custom layer present" not in server.schema_layers("dev", "UsrOrderPage"), "the default customisation package is Custom"

        def failing(text, counts=None):  # the layers query fails, version() answers: a PostgreSQL site
            if "version()" in text:
                return [{"v": "PostgreSQL 16.4"}]
            raise RuntimeError("sql: [ERR] - 42883: function tsp_UsrX(unknown) does not exist")
        fake.sql = failing
        assert server.schema_layers("dev", "UsrOrderPage") == "error: the layers query failed on dev: [ERR] - 42883: function tsp_UsrX(unknown) does not exist"
    with patch.object(env_module, "open_environment", lambda env, project, **kw: (_ for _ in ()).throw(ValueError("no such environment"))):
        assert server.schema_layers("nope", "X") == "error: no such environment"


def test_schema_deps_answers_from_the_fixture_index():
    pages = TOOLS / "pages" / "tests" / "fixtures" / "UsrPkg"
    out = server.schema_deps(str(pages), "UsrOrder", "in", kind="page")
    assert out.splitlines()[:3] == ["UsrOrder  object in UsrPkg", "dependents:", "  page UsrOrder_FormPage  data-source: PDS  [name]"], out
    assert "  object UsrOrderStatus  lookup: UsrStatus" in server.schema_deps(str(pages), "UsrOrder", "out", via="lookup")
    assert server.schema_deps(str(pages), "Nope").startswith("no schema named Nope")


def test_schema_impact_ends_with_the_exit_code():
    pages = TOOLS / "pages" / "tests" / "fixtures" / "UsrPkg"
    out = server.schema_impact(str(pages), "UsrOrderStatus, UsrOrder", md=True)
    assert out.startswith("## Impact") and "affects: UsrOrder_FormPage, UsrTests_FormPage" in out and out.endswith("exit code 0"), out
    assert server.schema_impact(str(pages), " ") == "error: name at least one schema"


def test_merge_plan_prints_and_writes_nothing():
    import json
    import shutil
    import tempfile
    root = Path(tempfile.mkdtemp())
    try:
        for name, deps in (("UsrA", []), ("UsrB", ["UsrA"])):
            folder = root / "packages" / name / "Schemas" / "Contact"
            folder.mkdir(parents=True)
            (root / "packages" / name / "descriptor.json").write_text(json.dumps({"Descriptor": {"UId": f"pkg-{name}", "Name": name, "DependsOn": [{"Name": d} for d in deps]}}), encoding="utf-8")
            (folder / "descriptor.json").write_text(json.dumps({"Descriptor": {"UId": f"uid-{name}", "Name": "Contact", "ExtendParent": True,
                                                                                "ManagerName": "EntitySchemaManager"}}), encoding="utf-8")
            (folder / "metadata.json").write_text(f'= MetaData.Schema.UId "uid-{name}"\r\n', encoding="utf-8")
        before = sorted(p.relative_to(root) for p in root.rglob("*"))
        out = server.merge_plan(str(root))  # upward by default (S27-T09): into the top package
        assert out.splitlines()[0] == "Contact object: 2 layers, target UsrB" and out.endswith("1 schemas, 1 layers to remove, 0 conflicts\nexit code 0"), out
        assert "  depends: unchanged" in out
        assert server.merge_plan(str(root), direction="down").splitlines()[0] == "Contact object: 2 layers, target UsrA"
        assert sorted(p.relative_to(root) for p in root.rglob("*")) == before
        assert server.merge_plan(str(root / "nowhere")).startswith("error: ")
        out = server.merge_layers(str(root), "Contact")
        assert "delete packages/UsrA/Schemas/Contact" in out and out.endswith("(dry run; --apply writes)\nexit code 0"), out
        assert "delete packages/UsrB/Schemas/Contact" in server.merge_layers(str(root), "Contact", direction="down")
        assert sorted(p.relative_to(root) for p in root.rglob("*")) == before  # printed, never written

        # a page: merge_layers prints its merge, schema_snapshot folds it and reads a page file
        body = ('define("UsrP", /**SCHEMA_DEPS*/[]/**SCHEMA_DEPS*/, function/**SCHEMA_ARGS*/()/**SCHEMA_ARGS*/ {{ return {{ '
                'viewConfigDiff: /**SCHEMA_VIEW_CONFIG_DIFF*/[{op}]/**SCHEMA_VIEW_CONFIG_DIFF*/, '
                'handlers: /**SCHEMA_HANDLERS*/[]/**SCHEMA_HANDLERS*/, converters: /**SCHEMA_CONVERTERS*/{{}}/**SCHEMA_CONVERTERS*/, '
                'validators: /**SCHEMA_VALIDATORS*/{{}}/**SCHEMA_VALIDATORS*/ }}; }});')
        for name, op in (("UsrA", '{"operation": "insert", "name": "UsrX", "values": {"type": "crt.Input"}}'), ("UsrB", '{"operation": "remove", "name": "Base1"}')):
            folder = root / "packages" / name / "Schemas" / "UsrP"
            folder.mkdir(parents=True)
            (folder / "descriptor.json").write_text(json.dumps({"Descriptor": {"UId": f"p-{name}", "Name": "UsrP", "ExtendParent": True,
                                                                                "ManagerName": "ClientUnitSchemaManager"}}), encoding="utf-8")
            (folder / "metadata.json").write_text(f'= MetaData.Schema.UId "p-{name}"\n', encoding="utf-8")
            (folder / "UsrP.js").write_text(body.format(op=op), encoding="utf-8")
        page_file = root / "UsrP.json"
        page_file.write_text(json.dumps({"elements": [{"code": "UsrX", "type": "Text", "label": "X"}]}), encoding="utf-8")
        before = sorted(p.relative_to(root) for p in root.rglob("*"))
        out = server.merge_layers(str(root), "UsrP")
        assert out.startswith("UsrP page: 2 layers, target UsrB") and "write packages/UsrB/Schemas/UsrP/UsrP.js" in out and out.endswith("exit code 0"), out
        assert sorted(p.relative_to(root) for p in root.rglob("*")) == before
        snap = server.schema_snapshot("UsrP", workspace=str(root), page_file=str(page_file))
        assert snap.splitlines() == ["layers: UsrA > UsrB", "element UsrX crt.Input", "removed Base1", "page UsrX Text X"], snap
        out = server.merge_package(str(root), "UsrB", "UsrA")
        assert out.startswith("layer   object  Contact") and "layer   page    UsrP" in out and out.endswith("(dry run; --apply writes)\nexit code 0"), out
        assert sorted(p.relative_to(root) for p in root.rglob("*")) == before
    finally:
        shutil.rmtree(root, ignore_errors=True)




def test_schema_diff_compares_a_folder_without_git():
    from creatio_schemas.entity import EntitySchema

    source = TOOLS / "objects" / "tests" / "fixtures" / "UsrPkg"
    with tempfile.TemporaryDirectory() as tmp:
        pkg = Path(tmp) / "UsrPkg"
        shutil.copytree(source, pkg)
        entity = EntitySchema(pkg, "UsrOrder")
        entity.add_column("UsrWeight", "Float", "Weight")
        entity.save()
        text = server.schema_diff(str(pkg), "UsrOrder", str(source))
        assert text.splitlines()[0] == "UsrOrder  object" and "+ UsrWeight Float 'Weight'" in text
        assert server.schema_diff(str(pkg), "UsrNoSuch", str(source)).startswith("error: ")


class ScriptedEnv:
    """sql() answers with the rows of the first needle (longest first) the statement contains."""

    clio_name, url = "dev", "https://site.example/"

    def __init__(self, answers):
        self.answers = answers

    def sql(self, text, counts=None):
        for needle in sorted(self.answers, key=len, reverse=True):
            if needle in text:
                return self.answers[needle]
        raise RuntimeError("sql: 42P01: nothing scripted")


def test_forensics_tools_answer_from_the_database():
    uid = "11111111-1111-1111-1111-111111111111"
    person = "22222222-2222-2222-2222-222222222222"
    role = [{"Id": person, "Name": "UsrManagers", "SysAdminUnitTypeValue": 6}]
    user = [{"Id": uid, "login": "ivan", "contact": "Ivan P"}]
    fake = ScriptedEnv({
        "information_schema.columns": [{"schema": "public", "table": "UsrOrder"}], 'where "Id" =': [{"schema": "public", "table": "UsrOrder"}],
        'select * from "': [{"Id": uid, "Name": "Order 7", "CreatedOn": "2026-11-10T22:30:00Z", "CreatedById": person}],
        'from "Contact" where "Id" in': [{"Id": person, "Name": "Ivan"}], "kcu.table_name": [], "ccu.table_name": [],
        "where \"Name\" = 'UsrManagers'": role, 'm."Name" as "member"': [{"id": uid, "member": "ivan", "contact": "Ivan P", "kind": 4}],
        'u."SysAdminUnitTypeValue" = 4': user, 'r."Name" as "role"': [{"id": person, "role": "UsrManagers", "kind": 6}],
        '"ParentRoleId", "SysAdminUnitTypeValue" from "SysAdminUnit"': [{"Id": person, "Name": "UsrManagers", "ParentRoleId": None, "SysAdminUnitTypeValue": 6}],
        'from "SysFuncRoleInOrgRole"': [], 'from "SysUserInRole" where': [{"SysUserId": uid, "SysRoleId": person}],
        'select "SysAdminUnitId" as "id"': [], 'from "SysSettings" where "Code"': [{"Id": uid, "Name": "Max", "ValueTypeName": "Integer", "ReferenceSchemaUId": None}],
        'from "SysSettingsValue" where': [{"IntegerValue": 5, "SysAdminUnitId": None}]})
    with patch.object(env_module.Environment, "from_clio", staticmethod(lambda name, **kw: fake)):
        found = server.find_record("dev", uid, "UsrOrder", time_zone="+03:00")
        assert found.startswith("UsrOrder  Name = Order 7\n  created  2026-11-10 22:30:00 UTC (01:30 +03:00) 11.11 by Ivan"), found
        context = server.record_context("dev", "UsrOrder", uid, depth=1)
        assert context.startswith("UsrOrder\n  Name = Order 7\n") and f"\n  Id = {uid}\n(no other" in context and f"UsrOrder {uid}" not in context, context
        assert server.record_context("dev", "UsrOrder", uid, depth=1, detail=True).startswith(f"UsrOrder {uid}\n  Id = {uid}\n  Name = Order 7")
        assert server.role_members("dev", "UsrManagers") == "Ivan P  [user]  direct  login ivan"
        assert server.user_roles("dev", "ivan") == "UsrManagers  [functional role]  direct"
        assert server.role_diff("dev", "UsrManagers", "ivan") == "in UsrManagers: -\nnot in UsrManagers: ivan\nexit code 1"
        setting = server.sys_setting("UsrMax", "dev")
        assert "dev: Max [Integer]" in setting and "for all: '5'" in setting
        assert server.find_record("dev", "nope").startswith("error: ")
    fake.answers["where \"Name\" = 'UsrManagers'"] = []
    with patch.object(env_module.Environment, "from_clio", staticmethod(lambda name, **kw: fake)):
        assert server.role_members("dev", "UsrManagers") == "error: no role named 'UsrManagers' (SysAdminUnit.Name)"


def test_snapshot_tools_write_and_compare_evidence(tmp_path=None):
    import tempfile
    cols = [{"column": "Id", "type": "uuid", "length": None, "nullable": "NO"}, {"column": "UsrNote", "type": "text", "length": None, "nullable": "YES"}]
    layer = [{"package": "UsrLayer", "extendParent": "true", "sl": "1", "pl": "1"}]

    def fake(note):
        return ScriptedEnv({"information_schema.columns": cols, "count(*)": [{"n": 3}], "md5(string_agg": [{"c0": note}], 'from "SysSchema" s': layer})
    folder = Path(tempfile.mkdtemp())
    before, after = str(folder / "before.txt"), str(folder / "after.txt")
    for out, note in ((before, "aaa"), (after, "bbb")):
        with patch.object(env_module.Environment, "from_clio", staticmethod(lambda name, **kw: fake(note))):
            assert "rows 3" in server.schema_snapshot("UsrObj", "dev", out=out)
    assert server.snapshot_compare(before, before) == "same"
    assert server.snapshot_compare(before, after) == "~ checksum  UsrNote aaa -> UsrNote bbb\nexit code 1"
    assert server.snapshot_compare(before, str(folder / "none.txt")).startswith("error: ")


def test_cases_from_package_writes_cases_and_reports_stops():
    pages = TOOLS / "pages" / "tests" / "fixtures" / "UsrPkg"
    tmp = Path(tempfile.mkdtemp())
    try:
        text = server.cases_from_package(str(pages), str(tmp / "out"))
        assert "wrote UsrPkg/integration/UsrOrder.act" in text and "stop UsrOrder_FormPage:" in text and text.endswith("exit code 1")
        assert (tmp / "out" / "UsrPkg" / "integration" / "UsrOrder.act").is_file()
        covered = server.cases_from_package(str(pages), str(tmp / "out"), report=True)
        assert "UsrOrder (object): unit 0 | integration 1 | e2e 0" in covered and "not covered: UsrPkg (object)" not in covered
        assert server.cases_from_package(str(pages)).startswith("error: give out or project")
        missing = str(tmp / "UsrMissing")
        assert server.cases_from_package(missing, str(tmp / "out2")).startswith(f"package {missing} not found:")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)



def test_live_record_options_reach_the_fixture_and_case_generators():
    from creatio_schemas import cases
    from env import live_record

    with tempfile.TemporaryDirectory() as folder:
        pkg, out = Path(folder), Path(folder) / "out"
        site = object()
        with patch.object(server, "_site", return_value=site), patch.object(cases, "cases_from_package", return_value=["wrote UsrOrder.act"]) as generate:
            assert server.cases_from_package(str(pkg), str(out), env="dev", from_site=True).endswith("exit code 0")
            generate.assert_called_once_with(str(pkg), str(out), site, "Supervisor", from_site=True)
        with patch.object(server, "_site", return_value=site), patch.object(live_record, "record_fixture", return_value="insert UsrOrder as A set UsrName=UsrTest_UsrOrder") as fixture:
            records = server._family_tool("records", server.FAMILIES["records"])
            assert records("fixture", env="dev", entity="UsrOrder", from_record=True) == "insert UsrOrder as A set UsrName=UsrTest_UsrOrder"
            fixture.assert_called_once_with(site, "UsrOrder", "A")


def test_cases_from_package_resolves_a_name_through_the_project_workspace():
    pages = TOOLS / "pages" / "tests" / "fixtures" / "UsrPkg"
    with tempfile.TemporaryDirectory() as folder:
        tmp = Path(folder)
        pkg = tmp / "workspace" / "packages" / "UsrPkg"
        shutil.copytree(pages, pkg)
        project = tmp / "project.json"
        project.write_text('{"package": {"workspace": "workspace"}}', encoding="utf-8")
        report = server.cases_from_package("UsrPkg", project=str(project), report=True)
        assert "UsrOrder (object):" in report and report.endswith("covered 0 of 5"), report
        assert report == server.cases_from_package(str(pkg), project=str(project), report=True)
        assert server.cases_from_package("UsrMissing", project=str(project), report=True) == (
            "package UsrMissing not found: pass its folder, or project=<project.json> whose workspace holds packages/UsrMissing")


def test_a_tool_call_logs_names_and_sizes_and_the_summary_reads_the_log():
    import json
    import tool_stats
    folder = Path(tempfile.mkdtemp())
    try:
        with patch.dict(os.environ, {"CREATIO_KB_STATS_DIR": str(folder), "CREATIO_KB_STATS": "1"}):
            secret = "C:/secret/UsrPassword-value.txt"
            answer = server.cases_from_package(secret)  # a cheap tool kept in both lists: an error text, no environment
            lines = [json.loads(l) for f in folder.glob("*.jsonl") for l in f.read_text(encoding="utf-8").splitlines()]
            assert len(lines) == 1 and lines[0]["tool"] == "cases_from_package", lines
            assert lines[0]["args"] == {"package": len(secret)} and lines[0]["chars"] == len(answer) and lines[0]["truncated"] is False
            assert set(lines[0]) == {"ts", "tool", "args", "chars", "ms", "truncated"} and isinstance(lines[0]["ms"], int)
            assert "secret" not in "".join(f.read_text(encoding="utf-8") for f in folder.glob("*.jsonl")), "no argument value in the log"
            # a `... N more` tail marks the call as truncated
            tool_stats.instrument(lambda q: "a\nb\n... 7 more; offset=2", folder)("x")
            assert json.loads(next(folder.glob("*.jsonl")).read_text(encoding="utf-8").splitlines()[-1])["truncated"] is True
        with patch.dict(os.environ, {"CREATIO_KB_STATS_DIR": str(folder), "CREATIO_KB_STATS": "0"}):
            before = next(folder.glob("*.jsonl")).read_text(encoding="utf-8")
            server.cases_from_package("a")
            assert next(folder.glob("*.jsonl")).read_text(encoding="utf-8") == before, "off with CREATIO_KB_STATS=0"
    finally:
        shutil.rmtree(folder, ignore_errors=True)


def test_the_summary_over_a_fixture_log():
    import json
    import tool_stats
    folder = Path(tempfile.mkdtemp())
    try:
        today = tool_stats.date.today().isoformat()
        rows = [{"ts": f"{today}T10:00:0{i}", "tool": tool, "args": {"path": 5}, "chars": chars, "ms": 3, "truncated": cut}
                for i, (tool, chars, cut) in enumerate([("describe_schema", 4000, True), ("describe_schema", 2000, False), ("get_recipe", 9000, False), ("env_sql", 100, False)])]
        (folder / f"{today}.jsonl").write_text("\n".join(json.dumps(r) for r in rows) + "\nnot json\n", encoding="utf-8")
        text = tool_stats.summarise(tool_stats.read(1, folder))
        lines = text.splitlines()
        assert lines[0].split() == ["tool", "calls", "chars", "avg", "max"]
        assert lines[1].split() == ["get_recipe", "1", "9000", "9000", "9000"] and lines[2].split() == ["describe_schema", "2", "6000", "3000", "4000"]
        assert "largest answers:" in lines and lines[lines.index("largest answers:") + 1].split()[:2] == ["9000", "get_recipe(path)"]
        assert lines[-1] == "4 calls, 15100 chars, 1 truncated (25%)", lines[-1]
        assert tool_stats.summarise([]) == "(no tool calls logged)"
        with patch.dict(os.environ, {"CREATIO_KB_STATS_DIR": str(folder), "CREATIO_KB_GAPS_DIR": str(folder / "gaps")}):
            lines = server.tool_stats(1).splitlines()  # the tool reads the log, then logs itself
            assert lines[-3] == "4 calls, 15100 chars, 1 truncated (25%)" and lines[-2] == "gaps: 0" and lines[-1] == "errors: 0", lines[-3:]
    finally:
        shutil.rmtree(folder, ignore_errors=True)


def test_report_gap_records_the_line_and_keeps_the_script():
    import json
    import tool_stats
    folder = Path(tempfile.mkdtemp())
    try:
        with patch.dict(os.environ, {"CREATIO_KB_STATS_DIR": str(folder / "stats"), "CREATIO_KB_GAPS_DIR": str(folder / "gaps")}):
            script = folder / "probe.sql"
            script.write_text("select 1", encoding="utf-8")
            first = server.report_gap("missing", "which lookup rows exist on the site", "env_sql over the lookup table", str(script), "012-labels")
            assert first.startswith(f"recorded: {folder / 'gaps' / 'gaps.jsonl'} line 1; script kept as "), first
            today = tool_stats.date.today().isoformat()
            kept = folder / "gaps" / "scripts" / f"{today}-probe.sql"
            assert kept.read_text(encoding="utf-8") == "select 1" and script.is_file(), "a copy, the original stays"
            line = json.loads((folder / "gaps" / "gaps.jsonl").read_text(encoding="utf-8").splitlines()[0])
            assert line["kind"] == "missing" and line["script"] == str(kept) and line["task"] == "012-labels" and set(line) == {"ts", "kind", "need", "instead", "script", "task"}
            # the same name again the same day gets a suffix; a file already under scripts/ is not copied twice
            script.write_text("select 2", encoding="utf-8")
            second = server.report_gap("misbehaved", "the rows with captions", "describe_table, then SQL", str(script))
            assert second.endswith(f"line 2; script kept as {folder / 'gaps' / 'scripts' / (today + '-2-probe.sql')}"), second
            third = server.report_gap("by-hand", "the caption of a status", "read it in the designer", str(kept))
            assert third.endswith(f"line 3; script kept as {kept}") and len(list((folder / "gaps" / "scripts").iterdir())) == 2, third
            assert server.report_gap("missing", "a value", "typed it").endswith("line 4; no script, no text: the workaround is lost"), "no script is fine, with a warning"
            assert server.report_gap("framework", "a step the DSL cannot express", "a probe", task="013-x") == f"recorded: {folder / 'gaps' / 'gaps.jsonl'} line 5", "framework needs no script"
            # refusals write nothing
            before = (folder / "gaps" / "gaps.jsonl").read_text(encoding="utf-8")
            assert server.report_gap("other", "x", "y") == "refused: kind must be one of missing, misbehaved, by-hand, framework"
            assert server.report_gap("missing", " ", "y") == "refused: need and instead must both say something"
            assert server.report_gap("missing", "x", "y", str(folder / "none.py")).startswith("refused: script is not a file")
            assert server.report_gap("missing", "x", "y", str(folder)).startswith("refused: script is not a file"), "a directory"
            for secret in ("login with password=abc", "Authorization: Bearer abc", "token=zz", "api_key: k", "client_secret=1", "passwd 1"):
                assert server.report_gap("missing", secret, "y").startswith("refused: the log is read by other agents"), secret
            assert server.report_gap("missing", "x", "y", task="pwd=1").startswith("refused:"), "task is checked too"
            assert server.report_gap("missing", "the token column of UsrOrder", "y").startswith("refused:"), "a word alone is enough: better refused than leaked"
            assert (folder / "gaps" / "gaps.jsonl").read_text(encoding="utf-8") == before
            # a non-object JSON line in the file is skipped, not fatal
            with open(folder / "gaps" / "gaps.jsonl", "a", encoding="utf-8") as fh:
                fh.write("[1, 2]\n")
            # the summary ends with the count by kind and the last gap
            last = server.tool_stats(1).splitlines()[-2]  # the gaps line; the errors line follows it
            assert last.startswith("gaps: 5 (missing 2, misbehaved 1, by-hand 1, framework 1); last: ") and last.endswith(" framework a step the DSL cannot express"), last
            assert tool_stats.summarise([], []) == "(no tool calls logged)\ngaps: 0"
    finally:
        shutil.rmtree(folder, ignore_errors=True)


def test_report_gap_takes_the_framework_kind():
    import json
    folder = Path(tempfile.mkdtemp())
    try:
        with patch.dict(os.environ, {"CREATIO_KB_STATS_DIR": str(folder / "stats"), "CREATIO_KB_GAPS_DIR": str(folder / "gaps")}):
            answer = server.report_gap("framework", "a drag between two lists", "a probe of the page file", task="013-x")
            assert answer == f"recorded: {folder / 'gaps' / 'gaps.jsonl'} line 1", answer
            line = json.loads((folder / "gaps" / "gaps.jsonl").read_text(encoding="utf-8"))
            assert line["kind"] == "framework" and line["task"] == "013-x"
            assert "framework 1); last: " in server.tool_stats(1)
    finally:
        shutil.rmtree(folder, ignore_errors=True)


def test_report_gap_keeps_a_typed_text_as_a_script_file():
    import json
    folder = Path(tempfile.mkdtemp())
    try:
        with patch.dict(os.environ, {"CREATIO_KB_STATS_DIR": str(folder / "stats"), "CREATIO_KB_GAPS_DIR": str(folder / "gaps")}):
            first = server.report_gap("missing", "a count", "typed a query", text="select count(*) from \"Contact\"", task="013-x")
            second = server.report_gap("by-hand", "a count", "typed again", text="select 2")
            scripts = folder / "gaps" / "scripts"
            names = sorted(p.name for p in scripts.iterdir())
            assert len(names) == 2 and names[0].endswith("-1.txt") and names[1].endswith("-2.txt"), names
            assert first.endswith(f"line 1; script kept as {scripts / names[0]}") and second.endswith(f"line 2; script kept as {scripts / names[1]}"), (first, second)
            assert (scripts / names[0]).read_text(encoding="utf-8") == 'select count(*) from "Contact"\n'
            lines = [json.loads(x) for x in (folder / "gaps" / "gaps.jsonl").read_text(encoding="utf-8").splitlines()]
            assert lines[0]["script"] == str(scripts / names[0]) and lines[0]["task"] == "013-x"
            # a refused call leaves no file; a secret in the text is refused; a script wins over the text
            assert server.report_gap("other", "x", "y", text="select 1").startswith("refused:")
            assert server.report_gap("missing", "x", "y", text="login with password=abc").startswith("refused: the log is read")
            assert sorted(p.name for p in scripts.iterdir()) == names
            own = folder / "own.sql"
            own.write_text("select 3", encoding="utf-8")
            server.report_gap("missing", "x", "y", script=str(own), text="select 4")
            assert len(list(scripts.iterdir())) == 3 and not any("select 4" in p.read_text(encoding="utf-8") for p in scripts.iterdir())
    finally:
        shutil.rmtree(folder, ignore_errors=True)


def test_skills_show_the_current_report_gap_signature():
    for name in ("author", "dev", "tester", "merge"):
        text = (Path(__file__).resolve().parent.parent / "skill" / f"creatio-{name}" / "SKILL.md").read_text(encoding="utf-8")
        assert "report_gap(" in text and "text=" in text and "task=" in text and "script=<" not in text.replace("script=<the file you wrote>, text=", ""), name


def test_offset_reaches_the_describe_tools():
    pages = str(TOOLS / "pages" / "tests" / "fixtures" / "UsrPkg")
    first = server.describe_item(pages, "UsrOrder", "columns", 5).splitlines()
    second = server.describe_item(pages, "UsrOrder", "columns", 5, 5).splitlines()
    assert second[0] != first[0] and second[-1].startswith("  ... ") and "next: offset=10" in second[-1], second[-1]
    assert "next: offset=" not in first[-1] and server.describe_item(pages, "UsrOrder", "columns offset=5", 5).splitlines() == second
    assert server.describe_package(pages, "", 2, 1).splitlines()[-1].startswith("  ... 2 more; next: offset=3")
    assert server.describe_schema(pages, "UsrOrder", 3, 2).splitlines()[-1].startswith("  ... ") and "next: offset=5" in server.describe_schema(pages, "UsrOrder", 3, 2)
    # the workspace lists: find_schema, list_lookups, merge_plan pass offset to their cut (S30-T03 leftovers)
    with patch("creatio_schemas.describe.find_schema", return_value="fs") as fs, \
            patch("creatio_schemas.describe.lookups", return_value="lk") as lk, \
            patch("creatio_schemas.describe.merge.merge_plan", return_value=("mp", 0)) as mp:
        assert server.find_schema(pages, "UsrOrder", 2, 4) == "fs" and fs.call_args.args == (pages, "UsrOrder", 2, 4)
        assert server.list_lookups(pages, 2, 4) == "lk" and lk.call_args.args == (pages, 2, 4)
        assert server.merge_plan(pages, "", "", 2, 4) == "mp\nexit code 0" and mp.call_args.args[-3:] == (2, 4, "up")


def test_get_recipe_takes_a_part():
    rid = "Frontend/FreedomUI/Data/HowToLoadDataWithSdkModel"
    traps, whole, concise = server.get_recipe(rid, "traps"), server.get_recipe(rid, "all"), server.get_recipe(rid)
    assert traps.startswith("# How to load records from an entity using sdk.Model") and "primaryColumnValue" in traps and len(traps) < len(whole) / 2
    assert server.get_recipe(rid, detail=True) == whole and "viewConfigDiff" in server.get_recipe(rid, "code")
    answer = server.get_recipe(rid, "nope")
    assert answer.startswith("error: part must be one of summary, code, traps, all\ntry: ") and rid in answer and "part=" in answer
    # the concise form: summary and traps, one line for the code, the code itself only on request (S54-T03)
    lines = concise.splitlines()
    assert "primaryColumnValue" in concise and "viewConfigDiff" not in concise and len(concise) < len(whole), len(concise)
    code_line = next(line for line in lines if line.startswith("code: "))
    assert re.fullmatch(r"code: \d+ lines - " + re.escape(server._call("get_recipe", f"'{rid}', part=\"code\"")), code_line), code_line
    assert server.get_recipe("Nope/Missing").splitlines()[-1].startswith("try: ") and server.get_recipe("P-9.99").splitlines()[-1].startswith("try: ")


def test_a_cap_cuts_the_three_tools_with_the_tail():
    assert {k: server.CAPS[k] for k in ("get_recipe", "search_recipes", "get_code_style")} == {"get_recipe": 12000, "search_recipes": 4000, "get_code_style": 8000}
    base = server.kb()
    big = base.get("Frontend/FreedomUI/Data/HowToLoadDataWithSdkModel")
    with patch.object(server, "CAPS", {**server.CAPS, "get_recipe": 300}):
        cut = server.get_recipe(big.id)
        assert len(cut.split("\n\nnext:")[0]) < 400 and "\ndetails: " in cut and server.get_recipe(big.id, detail=True) == server.get_recipe(big.id, "all")
    # search: one line per hit, a visible cut with the call that continues, the `Use get_recipe` tail last
    first, second = server.search_recipes("lookup", limit=3), server.search_recipes("lookup", limit=3, offset=3)
    hits = first.splitlines()
    assert len(hits) == 5 and re.search(r"^showing 3 of \d+; next: .*offset=3\)$", hits[3]) and hits[4].startswith("Use "), first
    assert all(re.fullmatch(r"\S+ \[\w+\] .+", h) for h in hits[:3]) and second.splitlines()[0] not in hits[:3]
    assert server.search_recipes("zzqqxx").splitlines()[-1].startswith("try: ")
    with patch.object(server, "CAPS", {**server.CAPS, "search_recipes": 200}):
        assert "details: " in server.search_recipes("lookup", limit=25)
    # code style: the headings, one section, the whole guide only with detail
    headings, one, whole = server.get_code_style(), server.get_code_style("logging"), server.get_code_style(detail=True)
    assert headings.splitlines()[0].startswith("## 1.") and len(headings) < 1000 and len(whole) > 5 * len(headings)
    assert one.startswith("## 5. Logging") and len(one) < len(whole) / 3
    for answer, guide in ((headings, "csharp"), (one, "csharp"), (server.get_code_style(guide="frontend"), "frontend")):
        assert answer.splitlines()[-1] == "next: " + server._call("get_code_style", f"guide='{guide}', section=<heading>"), answer.splitlines()[-1]
    assert server.get_code_style("zzqqxx").splitlines()[-1].startswith("try: ") and server.get_code_style(guide="nope").splitlines()[-1].startswith("try: ")
    with patch.object(server, "CAPS", {**server.CAPS, "get_code_style": 200}):
        assert "details: " in server.get_code_style("logging")


class ProcessEnv(ScriptedEnv):
    """ScriptedEnv that also starts processes: `success` and `processId` as the engine would answer."""

    def __init__(self, answers, success=True, process_id="44444444-4444-4444-4444-444444444444"):
        super().__init__(answers)
        self.success, self.process_id, self.started = success, process_id, []

    def run_process(self, name, params=None, results=None):
        self.started.append((name, params, results))
        return {"process": name, "processId": self.process_id if self.success else "", "success": self.success,
                "error": None if self.success else "Schema not found", "results": {"Total": 42}}

    def process_log(self, process_id, zone=None):
        from creatio_schemas.runs import process_log
        return process_log(self, process_id, zone)


def test_process_tools_run_and_read_the_log():
    run = "44444444-4444-4444-4444-444444444444"
    row = {"Id": run, "Name": "Order", "Status": "Error", "ErrorDescription": "Expression expected\n   at Terrasoft.X()",
           "StartDate": "2026-11-11T08:00:05", "CompleteDate": None, "OwnerId": None, "Process": "UsrOrder_Process"}
    element = {"Caption": "Read order", "Status": "Error", "ErrorDescription": None, "StartDate": "2026-11-11T08:00:06", "CompleteDate": None}
    copy = {"id": "c1000000-0000-4000-8000-000000000001", "uid": "a1000000-0000-4000-8000-000000000001", "name": "UsrOrder_Process", "package": "UsrBase"}
    fake = ProcessEnv({'from "SysSchema" s left join "SysPackage" p': [copy], 'from "SysProcessLog" l': [row], 'from "SysProcessElementLog" e': [element], 'from "Contact" where "Id" in': []})
    with patch.object(env_module.Environment, "from_clio", staticmethod(lambda name, **kw: fake)):
        answer = server.run_process("dev", "UsrOrder_Process", '{"OrderId": "o-1", "Qty": 3}', "Total")
        assert fake.started[-1] == ("UsrOrder_Process", {"OrderId": "o-1", "Qty": 3}, ["Total"])
        assert answer.splitlines()[0] == f"UsrOrder_Process: ok  processId {run}" and "  Total = 42" in answer, answer
        assert answer.splitlines()[1].endswith(f" run-process succeeded via direct UsrOrder_Process; processId {run}"), answer  # S64-T02
        assert "log: Error (failed)" in answer and "error: Expression expected" in answer and answer.endswith("exit code 1"), answer
        fake.answers['from "SysProcessLog" l'] = [dict(row, Status="Completed", ErrorDescription=None, CompleteDate="2026-11-11T08:00:09")]
        assert server.run_process("dev", "UsrOrder_Process").endswith("exit code 0")
        assert server.run_process("dev", "UsrOrder_Process", "[1]").startswith("error: params: params must be a JSON object")
        assert server.run_process("dev", "UsrOrder_Process", "{bad").startswith("error: params:")
        fake.answers['from "SysProcessLog" l'] = [row]
        listed = server.process_runs("dev", process="UsrOrder_Process", time_zone="+03:00")
        assert listed.splitlines()[0] == "1 copy: UsrBase" and "2026-11-11 08:00:05 UTC (11:00 +03:00)  UsrOrder_Process  Error (failed)  " + run in listed, listed
        assert server.process_runs("dev", record="UsrOrder:x").startswith("error: 'x' is not an Id")
        error = server.process_error("dev", run)
        assert "stopped on: Read order (Error" in error and error.splitlines()[-1] == "Expression expected", error
    with tempfile.TemporaryDirectory() as tmp:  # the git tools answer an error line, never a traceback
        assert server.review_download(tmp).startswith("error: ") and "no descriptor.json" in server.review_download(tmp)
        assert server.precommit_check(str(Path(tmp) / "none")).startswith("error: ")
    refused = ProcessEnv({}, success=False)
    with patch.object(env_module.Environment, "from_clio", staticmethod(lambda name, **kw: refused)):
        lines = server.run_process("dev", "UsrMissing").splitlines()
        assert lines[0] == "UsrMissing: FAILED Schema not found" and lines[2] == "exit code 1" and len(lines) == 3, lines
        assert lines[1].startswith("mutation ") and lines[1].endswith(" run-process failed via direct UsrMissing; effect unknown"), lines


def test_merge_run_is_a_registered_rehearsal_that_names_an_unknown_environment():
    import server

    assert server._call("merge_run").split("(")[0] in {t.name for t in server.mcp._tool_manager.list_tools()}  # merge_run, or the family merge
    with tempfile.TemporaryDirectory() as tmp:  # the run log names every clio environment: never in the repo
        out = server.merge_run(".", "UsrChild", "UsrBase", "nosuchenv", str(Path(tmp) / "evidence"))
    assert out.startswith("stop: clio has no environment") and "nosuchenv" in out and out.endswith("exit code 1"), out  # S59-T09: every failure is a stop line in run.log


def test_resolve_caption_answers_from_a_package_and_names_a_bad_kind():
    import server

    pkg = str(TOOLS / "objects" / "tests" / "fixtures" / "UsrPkg")
    out = server.resolve_caption(pkg, "Status", limit=0)
    assert out.splitlines()[0].startswith("column    UsrOrder.UsrStatus 'Status'"), out
    assert server.resolve_caption(pkg, "x", kind="nonsense").startswith("error: unknown kind nonsense")


def test_page_audit_answers_with_the_last_line():
    import server

    pkg = str(TOOLS / "pages" / "tests" / "fixtures" / "UsrPkg")
    assert server.page_audit(pkg, "UsrOrder_FormPage") == "UsrOrder_FormPage: 0 finding(s)"
    assert server.page_audit(pkg, "UsrTests_FormPage").splitlines()[0].startswith("grid ")
    assert server.page_audit(pkg, "NoSuchPage").startswith("error:")


def test_page_audit_resolves_workspace_copies_and_skips_missing_descriptors():
    import server

    ws = TOOLS / "describe" / "tests" / "fixtures" / "UsrClientShaped"
    page = "UsrOrder_FormPage"
    lines = server.page_audit(str(ws), page).splitlines()
    assert lines[0] == f"{page}: folded layers in UsrPkgA, UsrPkgB, UsrPkgC", lines
    assert lines[-1].startswith(f"{page}: ") and lines[-1].endswith(" finding(s)")

    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp) / "packages"
        shutil.copytree(ws, root, ignore=shutil.ignore_patterns(".creatio-index"))
        body = root / "UsrPkgC" / "Schemas" / page / f"{page}.js"
        marker = b"/**SCHEMA_VIEW_CONFIG_DIFF*/"
        insert = b'[{"operation":"insert","name":"UsrStatus","values":{"type":"crt.ComboBox"}}]'
        body.write_bytes(body.read_bytes().replace(marker + b"[]" + marker, marker + insert + marker))
        assert "comboboxes 1" in server.page_audit(tmp, page, all=True).splitlines()

        body.unlink()
        fallback = server.page_audit(tmp, page).splitlines()
        assert fallback[0] == f"{page}: could not fold all layers; auditing lowest layer in UsrPkgA"
        assert fallback[1:] == server.page_audit(str(root / "UsrPkgA"), page).splitlines()

    scratch = ws / "UsrScratch"
    assert server.page_audit(str(scratch), page) == f"skipped {scratch / 'Schemas' / page}: no descriptor.json"


def test_process_text_tools_answer_and_refuse_a_bad_target():
    import server

    pkg = str(TOOLS / "process" / "tests" / "fixtures" / "UsrPkg")
    assert "DeleteDataUserTask1" in server.find_text(pkg, "macro", kind="process")
    assert server.find_text(pkg, "no such text", kind="process").startswith("no process text matches")
    assert not hasattr(server, "find_in_processes")  # folded into find_text(kind="process"), S41-T03
    help_text = server.describe_item(pkg, "UsrOrder", "help")
    assert help_text.startswith("One part of a schema") and 'classic: (a 7.x client schema)' in help_text and "callers onSaveClick" in help_text
    assert server.who_sets(pkg, "UsrOrder").startswith("error: give")
    assert server.who_reads_message(pkg, "Nobody").startswith("no publisher")


class _SqlEnv:
    """A scripted site: a select answers rows, an update answers an affected count."""

    clio_name, url = "dev", "https://site.example/"

    def __init__(self, rows):
        self.rows = rows
        self.ran = []

    def sql(self, text, counts=None):
        self.ran.append(text)
        if text.lower().startswith("update"):
            if counts is not None:
                counts.append(3)
            return []
        if counts is not None:
            counts.append(None)
        return self.rows


def test_env_sql_writes_a_whole_csv_answers_each_statement_and_guards_writes():
    import csv
    import tempfile

    rows = [{"Id": i, "Name": f"n{i};x" if i == 2 else f"n{i}", "Empty": None} for i in range(1, 9)]
    fake = _SqlEnv(rows)
    with tempfile.TemporaryDirectory() as tmp, patch.object(env_module.Environment, "from_clio", staticmethod(lambda name, **kw: fake)):
        target = Path(tmp) / "sub" / "rows.csv"
        answer = server.env_sql("dev", "select * from \"UsrOrder\"", limit=2, out=str(target))
        assert answer.splitlines()[0] == f"8 rows -> {target}" and len(answer.splitlines()) == 6 and "more" not in answer, answer
        raw = target.read_bytes()
        assert raw.startswith(b"\xef\xbb\xbf")  # UTF-8 with BOM, as Excel wants it
        parsed = list(csv.reader(raw.decode("utf-8-sig").splitlines(), delimiter=";"))
        assert parsed[0] == ["Id", "Name", "Empty"] and len(parsed) == 9 and parsed[2] == ["2", "n2;x", ""]
        # a writing statement is refused, then runs with write=true and reports the count; each statement has its own answer
        before = len(fake.ran)
        refusal = "error: a writing statement needs write=true\ntry: env_sql(env, sql, write=true)"
        assert server.env_sql("dev", 'update "UsrOrder" set "Name" = null') == refusal
        assert server.env_sql("dev", "-- a comment\nselect 1;\nupdate x set y = 1") == refusal
        assert len(fake.ran) == before, "a refused statement must not reach the site"
        two = server.env_sql("dev", 'update "UsrOrder" set "Name" = null;\nselect 1', write=True).splitlines()
        assert two[0] == "-- statement 1" and two[1] == "affected: 3" and two[2] == "-- statement 2" and two[-1] == "affected: 3", two
        assert server.env_sql("dev", "with a as (select 1) select * from a", limit=1).count("\n") == 1  # a with-select needs no flag


def test_describe_table_lists_columns_and_keys_and_refuses_a_bad_name():
    env = ScriptedEnv({
        "information_schema.columns": [{"column": "Id", "type": "uuid", "length": None, "nullable": "NO"},
                                       {"column": "Name", "type": "character varying", "length": "250", "nullable": "YES"}],
        "information_schema.table_constraints": [{"column": "Id", "kind": "PRIMARY KEY", "target": "UsrOrder", "target_column": "Id"},
                                                 {"column": "OwnerId", "kind": "FOREIGN KEY", "target": "Contact", "target_column": "Id"}]})
    with patch.object(env_module.Environment, "from_clio", staticmethod(lambda name, **kw: env)):
        assert server.describe_table("dev", "UsrOrder").splitlines() == [
            "Id uuid", "Name character varying(250) null", "primary key: Id", "foreign key: OwnerId -> Contact.Id"]
        assert server.describe_table("dev", "x; drop table y").startswith("error: give a table name")
    with patch.object(env_module.Environment, "from_clio", staticmethod(lambda name, **kw: ScriptedEnv({"information_schema.columns": []}))):
        assert server.describe_table("dev", "UsrNope").startswith("no table UsrNope")


def test_history_and_timer_tools_answer_refuse_and_write_only_on_a_dev_project():
    import tempfile

    rec, boss = "11111111-1111-1111-1111-111111111111", "22222222-2222-2222-2222-222222222222"
    ins, upd = "a852c33f-0bdd-e011-92c3-00155d04c01d", "a952c33f-0bdd-e011-92c3-00155d04c01d"
    snap = lambda at, kind, status: {"Id": "x", "ChangeTrackedOn": at, "ChangeTrackedById": boss, "ChangeTypeId": kind, "ChangeTrackedId": rec, "UsrStatus": status}  # noqa: E731
    run = "44444444-4444-4444-4444-444444444444"
    element = "99999999-9999-4999-8999-999999999999"
    timer = {"trigger": "t-1", "state": "WAITING", "next": 639308422800000000, "element_id": element, "caption": "1 d.", "element_start": "2026-11-20T07:18:00",
             "run_id": run, "run_start": "2026-11-20T07:18:00", "process": "UsrOrder_Process"}
    copy = {"id": "c1000000-0000-4000-8000-000000000001", "uid": "a1000000-0000-4000-8000-000000000001", "name": "UsrOrder_Process", "package": "UsrBase"}

    class Recording(ScriptedEnv):
        def __init__(self, answers):
            super().__init__(answers)
            self.statements = []

        def sql(self, text, counts=None):
            self.statements.append(text)
            if counts is not None:
                counts.append(1 if text.startswith("update") else None)
            return super().sql(text, counts)

    fake = Recording({"information_schema.tables where table_name = 'SysUsrOrderLog'": [{"table_name": "SysUsrOrderLog"}],
                      "information_schema.columns where table_name = 'SysUsrOrderLog'": [{"column_name": "UsrStatus"}],
                      'from "SysUsrOrderLog" where "ChangeTrackedId"': [snap("2026-11-11T08:00:00", ins, "Draft"), snap("2026-11-11T08:00:05", upd, "Closed")],
                      'from "SysUsrOrderLog" order by "ChangeTrackedId"': [{"ChangeTrackedId": rec, "ChangeTrackedOn": "2026-11-11T08:00:00", "ChangeTrackedById": boss,
                                                                           "ChangeTypeId": ins, "value": "Draft"},
                                                                          {"ChangeTrackedId": rec, "ChangeTrackedOn": "2026-11-11T08:00:05", "ChangeTrackedById": boss,
                                                                           "ChangeTypeId": upd, "value": "Closed"}],
                      'from "SysEntityChangeType"': [{"Id": ins, "Name": "Inserted"}, {"Id": upd, "Name": "Updated"}],
                      'from "Contact" where "Id" in': [{"Id": boss, "Name": "Ivan"}],
                      'from "SysSchema" s left join "SysPackage" p': [copy], "from qrtz_triggers t": [timer], "update qrtz_triggers": [],
                      'from "SysProcessLog" l': [], 'from "SysProcessLog" offset': []})
    with tempfile.TemporaryDirectory() as tmp, patch.object(env_module.Environment, "from_clio", staticmethod(lambda name, **kw: fake)):
        history = server.record_history("dev", f"UsrOrder:{rec}", time_zone="+02:00")
        assert history.splitlines()[0] == f"UsrOrder {rec}: 2 logged change(s)" and "    UsrStatus: Draft -> Closed" in history and "Updated by Ivan" in history, history
        assert "UsrStatus: -> Draft" not in server.record_history("dev", f"UsrOrder:{rec}", column="Nope"), "a column filter keeps only that column"
        assert server.record_history("dev", "UsrOrder:x").startswith("error: 'x' is not an Id")
        target = Path(tmp) / "t.csv"
        transitions = server.column_transitions("dev", "UsrOrder.UsrStatus", to="Closed", out=str(target))
        assert transitions.splitlines()[0] == "UsrOrder.UsrStatus: 1 transition(s)" and f"1 rows -> {target}" in transitions and target.is_file(), transitions
        assert server.column_transitions("dev", "UsrOrder").startswith("error: ")
        assert "no pending timers" not in server.process_timers("dev", "UsrOrder_Process", time_zone="+02:00") and "1 d." in server.process_timers("dev", "UsrOrder_Process")
        assert server.process_runs("dev", process="UsrOrder_Process").endswith("process logging is off (SysProcessLog empty); enable it in the process settings")
        # fire_timer: refused without a dev project, and a refusal touches nothing
        assert server.fire_timer("dev", "UsrOrder_Process", f"UsrOrder:{rec}", "") == "refused: dev is not a dev environment (project.json environment.kind must be \"dev\" for it)"
        project = Path(tmp) / "project.json"
        project.write_text('{"environment": {"clioName": "dev", "url": "https://p.example", "kind": "test"}}', encoding="utf-8")
        assert server.fire_timer("dev", "UsrOrder_Process", f"UsrOrder:{rec}", str(project)).startswith("refused: dev is not a dev environment")
        assert not any(s.startswith("update") for s in fake.statements)
        project.write_text('{"environment": {"clioName": "dev", "url": "https://p.example", "kind": "dev"}}', encoding="utf-8")
        fake.answers['select "ModifiedOn" from "UsrOrder" where'] = [{"ModifiedOn": "2026-11-20T07:18:00"}]
        fake.answers["ccu.table_name = 'UsrOrder'"] = []
        fired = server.fire_timer("dev", "UsrOrder_Process", f"UsrOrder:{rec}", str(project), delay=5, time_zone="+02:00")
        assert "was due 2026-11-21 07:18:00" in fired and "now due" in fired and "(in 5 s)" in fired, fired
        assert sum(s.startswith("update qrtz_triggers set next_fire_time = ") for s in fake.statements) == 1
    names = {t.name for t in server.mcp._tool_manager.list_tools()} if hasattr(server.mcp, "_tool_manager") else None
    assert names is None or {server._call(n).split("(")[0] for n in ("record_history", "column_transitions", "process_timers", "fire_timer")} <= names


def test_ci_tools_run_the_pipeline_in_process_and_capture_its_output():
    import json
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp) / "packages"
        for name, deps in (("UsrBase", []), ("UsrApp", ["UsrBase"])):
            schema = root / name / "Schemas" / f"{name}Page"
            schema.mkdir(parents=True)
            (root / name / "descriptor.json").write_text(json.dumps({"Descriptor": {"Name": name, "UId": f"uid-{name}",
                                                                                      "DependsOn": [{"Name": d} for d in deps]}}), encoding="utf-8")
            (schema / "descriptor.json").write_text(json.dumps({"Descriptor": {"UId": "same-uid"}}), encoding="utf-8")
            (schema / f"{name}Page.js").write_text("debugger;\n", encoding="utf-8")
        out = server.ci_check(str(root))
        assert "UsrApp" in out and "debugger" in out and "duplicate schema UId" in out and "metadata.json not found" in out, out
        assert out.endswith("exit code 1"), out
        assert server.ci_check(str(root), package="UsrNone").endswith("exit code 1")  # sys.exit("not under ...") captured
        out = server.ci_hierarchy(str(root))
        assert "--- level 1 (1) ---" in out and "UsrApp" in out and out.endswith("exit code 0"), out
        out = server.ci_lint(str(root))
        assert "missing localization" in out and "Read Data" in out and out.count("exit code") == 2, out
        with patch.object(server, "_ci", side_effect=lambda script, argv: " ".join(argv)):
            assert server.ci_deploy(str(root), "dev", package="UsrApp", restart=False) == f"deploy {root} -e dev --package UsrApp --no-restart"
            assert server.ci_build(str(root), "Build") == f"build {root} --out Build"
            assert server.ci_deploy(str(root), "dev", artifact="Build/Pkg.zip", redis=False) == "deploy --artifact Build/Pkg.zip -e dev --no-redis"
            assert server.ci_backup(str(root), "dev") == f"backup {root} -e dev --out Backup"
            assert server.ci_verify(str(root), "dev", package="UsrApp") == f"verify {root} -e dev --package UsrApp"
            assert server.ci_push_all(str(root), "dev", retry=True) == f"push-all -p {root} -e dev --list {root.parent / 'error-pkg.txt'}"


def test_test_data_tools_answer_from_the_database():
    status = "5d2a1c3e-0000-4000-8000-000000000001"
    order = "5d2a1c3e-0000-4000-8000-000000000002"
    cols = lambda *names: [{"column": n, "type": "character varying", "length": "250", "nullable": "YES", "default": "''"} for n in names]
    fake = ScriptedEnv({
        "table_name = 'UsrOrderStatus' order by ordinal_position": cols("Id", "Name"), "count(*)": [{"n": 1}],
        'from "UsrOrderStatus" order by "Name", "Id" offset': [{"Id": status, "Name": "Draft"}],
        "table_name = 'UsrOrder' order by ordinal_position": cols("Id", "UsrNumber") + [{"column": "UsrStatusId", "type": "uuid", "length": None, "nullable": "NO", "default": None}],
        "kcu.table_name = 'UsrOrder'": [{"table": "UsrOrder", "column": "UsrStatusId", "ref_table": "UsrOrderStatus"}],
        'select * from "UsrOrder"': [{"Id": order, "UsrNumber": "N-1", "UsrStatusId": status}],
        "column_name = 'Name' and table_name in": [{"table": "UsrOrderStatus"}], 'as "table", "Id", "Name" from': [{"table": "UsrOrderStatus", "Id": status, "Name": "Draft"}],
        "with recursive up": [{"table": "UsrOrderStatus"}], 'from "UsrOrderStatus" order by "Name", "Id" limit 1': [{"Id": status, "Name": "Draft"}],
        "information_schema.columns": []})
    with patch.object(env_module.Environment, "from_clio", staticmethod(lambda name, **kw: fake)):
        assert server.lookup_values("dev", "UsrOrderStatus") == f"UsrOrderStatus: 1 rows\nDraft  Id {status}"
        assert server.lookup_values("dev", "UsrOrderStatus", detail=True) == f"UsrOrderStatus: 1 rows\n{status}  Draft"
        sample = server.sample_records("dev", "UsrOrder", n=1)
        assert sample.startswith("UsrOrder: 1 record(s)") and "  UsrStatusId (lookup UsrOrderStatus) = Draft\n" in sample and sample.endswith("columns: 2, lookups resolved: 1"), sample
        assert f"\n  Id = {order}\ncolumns:" in sample and f"UsrOrder {order}" not in sample and status not in sample, sample
        assert f"  UsrStatusId (lookup UsrOrderStatus) = Draft ({status})" in server.sample_records("dev", "UsrOrder", n=1, detail=True)
        assert server.sample_records("dev", "UsrOrder", filter="1=1; drop table x") == "error: filter must be one where fragment: no ';'"
        fixture = server.make_fixture("dev", "UsrOrder")
        assert fixture == ("# UsrStatus = Draft (the first UsrOrderStatus by Name)\n"
                           f"insert UsrOrder as A set UsrStatus={status}\n# the end of the case: delete what the block inserted, newest first\ndelete UsrOrder $A\ncolumns: 1 required (database), 1 lookups resolved, 0 references inserted"), fixture
        assert server.lookup_values("dev", "OrderStatus").startswith('error: no table "OrderStatus" on the site; UsrOrderStatus exists')


def test_env_diff_and_set_feature_wrap_clio():
    calls = []

    def clio(args):
        calls.append(args)
        if args[0] == "save-state":
            Path(args[1]).write_text("features:\n- code: UsrFeatureA\n  users_values:\n    All employees: true\npackages:\n- name: UsrPkg\n  hash: 0A\n", encoding="utf-8")
        return 0, "[INF] - Loading packages\n[INF] - No differences found.\n"

    import json
    from creatio_schemas import environment as env_module_lib
    with tempfile.TemporaryDirectory() as tmp, patch.object(env_module_lib, "_run_clio", clio):
        before, after = Path(tmp) / "before.yaml", Path(tmp) / "after.yaml"
        assert server.env_diff("dev", save=str(before)) == f"saved {before.resolve()}: features 1, packages 1"
        after.write_text(before.read_text(encoding="utf-8").replace("hash: 0A", "hash: 0B"), encoding="utf-8")
        assert server.env_diff(before=str(before), after=str(after)) == "packages: 1 change(s)\n  ~ UsrPkg hash: 0A -> 0B"
        assert server.env_diff(before=str(before), after=str(before)) == "no differences"
        assert server.env_diff("dev", other="test") == "[INF] - No differences found."
        assert server.env_diff(save=str(before)) == "error: save needs env" and server.env_diff("dev").startswith("error: give env and save")
        project = Path(tmp) / "project.json"
        project.write_text(json.dumps({"environment": {"clioName": "dev", "kind": "dev"}}), encoding="utf-8")
        assert server.set_feature("dev", "UsrFeatureA", "on", str(project)) == "feature UsrFeatureA on for all users on dev"
        project.write_text(json.dumps({"environment": {"clioName": "dev", "kind": "client"}}), encoding="utf-8")
        assert server.set_feature("dev", "UsrFeatureA", "on", str(project)).startswith("refused: dev is not a dev environment")
        assert server.set_feature("dev", "UsrFeatureA", "soon", str(project)).startswith("error: state must be on or off")
    assert [c[0] for c in calls] == ["save-state", "show-diff", "set-feature"]  # the refused ones never reached clio


def _profile_run(role):
    """The server imported fresh under CREATIO_KB_ROLE=<role>: (registered tool names, the stderr, the tool_stats first line)."""
    import json
    import subprocess
    code = ("import asyncio, json, server; names = sorted(t.name for t in asyncio.run(server.mcp.list_tools())); "
            "print(json.dumps([names, server.tool_stats(1).splitlines()[0]]))")
    env = dict(os.environ, CREATIO_KB_STATS="0", KB_TOOLS="flat")  # the profiles are sets of flat names; their families view has its own test
    env.pop("CREATIO_KB_ROLE", None)
    if role is not None:
        env["CREATIO_KB_ROLE"] = role
    run = subprocess.run([sys.executable, "-c", code], cwd=Path(__file__).resolve().parent, env=env, capture_output=True, text=True, timeout=120)
    assert run.returncode == 0, run.stderr
    names, first = json.loads(run.stdout.strip().splitlines()[-1])
    return set(names), run.stderr, first


def test_role_profiles_register_their_tools_only():
    everything, err, first = _profile_run(None)
    assert len(everything) > 60 and not err.strip() and first == f"profile: all ({len(everything)} tools)", first
    assert set().union(*server.PROFILES.values()) <= everything, "a profile names a tool the server does not define"
    for role in ("dev", "tester"):
        names, err, first = _profile_run(role)
        assert names == server.PROFILES[role], (role, names ^ server.PROFILES[role])
        assert first == f"profile: {role} ({len(names)} of {len(everything)} tools)", first
        assert {"report_gap", "tool_stats", "get_recipe", "env_sql"} <= names and not {"ci_deploy", "merge_run"} & names, role
    assert "push_package" not in server.PROFILES["tester"] and "fire_timer" not in server.PROFILES["dev"]
    assert "push_package" in server.PROFILES["dev"] and "fire_timer" in server.PROFILES["tester"]
    names, err, first = _profile_run("Reviewer")
    assert names == everything and "unknown CREATIO_KB_ROLE 'reviewer'" in err and first.startswith("profile: all"), err
    names, _, first = _profile_run(" Tester ")
    assert names == server.PROFILES["tester"], "the value is read case- and space-blind"


def test_tester_profile_holds_no_package_writer():
    # S64-T01: the tester never writes a package; the wrapper does not register these tools for it
    writers = {"push_package", "merge_run", "ci_deploy", "ci_push_all", "ci_build"}
    assert all(server.CAPABILITIES[w]["risk"] != "read" for w in writers), "a package writer must declare a write risk"
    assert not writers & server.PROFILES["tester"], writers & server.PROFILES["tester"]


def _families_run(tools, code, role=None):
    """`code` run in a fresh subprocess with the server imported under KB_TOOLS=<tools> (None: unset): (stdout last line, stderr)."""
    import subprocess
    env = dict(os.environ, CREATIO_KB_STATS="0")
    for key in ("KB_TOOLS", "CREATIO_KB_ROLE"):
        env.pop(key, None)
    if tools is not None:
        env["KB_TOOLS"] = tools
    if role is not None:
        env["CREATIO_KB_ROLE"] = role
    run = subprocess.run([sys.executable, "-c", "import asyncio, json, server\n" + code], cwd=Path(__file__).resolve().parent, env=env,
                         capture_output=True, text=True, timeout=120)
    assert run.returncode == 0, run.stderr
    return run.stdout.strip().splitlines()[-1], run.stderr


_NAMES = "print(json.dumps(sorted(t.name for t in asyncio.run(server.mcp.list_tools()))))"


def test_registered_tool_descriptions_open_with_short_search_keys():
    nouns = {
        "object", "column", "lookup", "page", "process", "rule", "user task", "package",
        "record", "user", "role", "test", "case", "push", "merge", "split", "recipe", "fact",
        "code style", "site", "sql", "odata", "timer", "feature", "index", "layer", "schema",
        "workspace", "ci", "deploy",
    }
    code = "print(json.dumps({t.name: t.description for t in asyncio.run(server.mcp.list_tools())}))"
    for mode in ("families", "flat"):
        descriptions = json.loads(_families_run(mode, code)[0])
        assert descriptions, mode
        for name, description in descriptions.items():
            first, period, _ = " ".join((description or "").split()).partition(".")
            subject, colon, actions = first.partition(": ")
            assert period and len(first) + len(period) < 160, (mode, name, first)
            assert colon and actions and any(
                subject.lower() == noun or subject.lower().startswith(noun + " ") for noun in nouns
            ), (mode, name, first)


def test_server_instructions_are_a_thin_router():
    import re

    code = "print(json.dumps([server.mcp.instructions, [t.name for t in asyncio.run(server.mcp.list_tools())]]))"
    for mode in (None, "flat"):
        instructions, published = json.loads(_families_run(mode, code)[0])
        assert len(instructions) / 3.5 < 500, (mode, len(instructions))
        assert len(instructions) / 3.5 < 200, (mode, len(instructions))
        calls = set(re.findall(r"\b(\w+)\(", instructions))
        assert calls <= set(published), (mode, calls - set(published))
        assert calls == ({"recipe", "code_style"} if mode is None
                         else {"search_recipes", "get_code_style", "search_facts"}), (mode, calls)


def test_router_guidance_is_in_tool_answers():
    code = """
print(json.dumps([
    server.kb_overview().splitlines()[2:5],
    server.search_recipes("lookup", "FreedomUI").splitlines()[-1],
    server.get_recipe("Frontend/FreedomUI/Data/HowToLoadDataWithSdkModel").splitlines()[-1],
    [server.get_code_style(guide=guide).splitlines()[-1] for guide in ("csharp", "frontend")],
]))
"""
    for mode in (None, "flat"):
        overview, search, recipe, guides = json.loads(_families_run(mode, code)[0])
        search_call, get_call, style_call = (
            ('recipe("search"', 'recipe("get", ', 'code_style("get", ')
            if mode is None else ("search_recipes(", "get_recipe(", "get_code_style(")
        )
        assert search_call in overview[0] and get_call in overview[0], overview[0]
        assert "guide='csharp'" in overview[1] and "guide='frontend'" in overview[1], overview[1]
        assert "area='Clio'" in overview[2] and get_call + "'execute-sql-script')" in overview[2], overview[2]
        assert search.startswith(f"Use {get_call}<id>)"), search
        assert recipe.startswith(f"next: {style_call}guide=<guide>) before writing code."), recipe
        assert guides == [f"next: {style_call}guide='{g}', section=<heading>)" for g in ("csharp", "frontend")], guides


def test_two_lists_families_is_the_default_and_a_nonsense_value_falls_back():
    import json
    from families import FAMILIES, FOLDED
    for value in (None, "families", " FAMILIES ", "nonsense"):
        out, err = _families_run(value, _NAMES)
        names = set(json.loads(out))
        assert len(names) == 29 and set(FAMILIES) <= names and "run_tests" not in names and not FOLDED & names, (value, len(names))
        assert ("unknown KB_TOOLS 'nonsense'" in err) == (value == "nonsense"), err
    out, err = _families_run("flat", _NAMES)
    assert len(json.loads(out)) == 68 and not err.strip()
    # an answer that names a tool names it as the published list has it (gap 100)
    calls = "print(server._call('get_recipe', '<id>') + '|' + server._call('env_sql', 'e') + '|' + server._call('get_code_style'))"
    assert _families_run("families", calls)[0] == 'recipe("get", <id>)|env_sql(e)|code_style("get")'
    assert _families_run("flat", calls)[0] == "get_recipe(<id>)|env_sql(e)|get_code_style()"


def test_families_register_the_families_and_the_kept_tools_only():
    import json
    from families import FAMILIES, FOLDED, kept
    flat = set(json.loads(_families_run("flat", _NAMES)[0]))
    out, err = _families_run("families", "print(json.dumps({t.name: (t.input_schema['properties'].get('action') or {}) for t in asyncio.run(server.mcp.list_tools())}))")
    schemas = json.loads(out)
    names = set(schemas)
    assert not err.strip() and names == set(FAMILIES) | kept(flat) and not FOLDED & names and len(names) == 29, names ^ (set(FAMILIES) | kept(flat))
    assert FOLDED <= flat and len(kept(flat)) == 17 and {"fire_timer", "set_feature", "ci_deploy", "env_sql"} <= names
    for family, actions in FAMILIES.items():
        assert (schemas[family].get("enum") or [schemas[family]["const"]]) == list(actions), family


def test_every_family_action_reaches_its_member_and_an_unknown_action_is_one_line():
    from families import FAMILIES
    members = {t: getattr(server, t) for actions in FAMILIES.values() for t in actions.values() if hasattr(server, t)}
    assert len(members) == sum(len(a) for a in FAMILIES.values()), "a member the flat module no longer defines"
    # the module imported flat holds the functions; the dispatchers are built by the same code over them
    import inspect
    import typing
    seen = []
    for family, actions in FAMILIES.items():
        dispatcher = server._family_tool(family, actions)
        assert list(inspect.signature(dispatcher).parameters)[0] == "action" and typing.get_args(inspect.signature(dispatcher).parameters["action"].annotation) == tuple(actions)
        assert dispatcher.__doc__.partition(". ")[2].startswith(family + ": ") and all(f"{a}: " in dispatcher.__doc__ for a in actions)
        for action, tool in actions.items():
            real = inspect.signature(members[tool])
            args = {p: ("x" if q.annotation in (str, "str") else 7 if q.annotation in (int, "int") else True) for p, q in real.parameters.items()
                    if q.default is inspect.Parameter.empty}
            with patch.object(server, tool, lambda *a, _t=tool, **kw: seen.append((_t, kw)) or "ok"):
                assert dispatcher(action, **args) == "ok", (family, action)
            assert seen[-1] == (tool, args), (family, action, seen[-1])
        assert dispatcher("nope") == f"error: unknown action nope; actions: {', '.join(actions)}"
    seen.clear()
    recipe = server._family_tool("recipe", FAMILIES["recipe"])
    with patch.object(server, "get_recipe", lambda *a, **kw: seen.append((a, kw)) or "ok"):
        assert recipe("get", "HowToX") == "ok" and seen[-1] == ((), {"recipe_id": "HowToX"})  # the action and the member's arguments, positionally
    doc = server._family_tool("process", FAMILIES["process"]).__doc__
    assert " with the; runs: " in doc
    assert all(f"; {a}: " in doc for a in ("runs", "timers", "error")) and doc.partition(". ")[2].startswith("process: run: "), doc  # cut at a space, never mid-word
    # a value at the dispatcher's default is not forwarded (the member's own default holds); another value is
    process = server._family_tool("process", FAMILIES["process"])  # built before the patch: the signatures come from the real functions
    describe = server._family_tool("describe", FAMILIES["describe"])
    with patch.object(server, "process_runs", lambda *a, **kw: kw):
        assert process("runs", env="dev") == {"env": "dev"} and process("runs", env="dev", limit=5, steps=True) == {"env": "dev", "limit": 5, "steps": True}
    with patch.object(server, "describe_package", lambda *a, **kw: kw):
        assert describe("package", package="UsrPkg", limit=0) == {"package": "UsrPkg", "limit": 0}


def test_fact_recipe_search_get_and_evidence():
    from families import FAMILIES
    recipe = server._family_tool("recipe", FAMILIES["recipe"])
    matches = recipe("facts", "OData compile configuration", kind="OBJECT", version="8.3.2").splitlines()
    assert any(line.startswith("P-2.26 [verified]") for line in matches)
    assert len(recipe("facts", "").splitlines()) == 10
    assert "P-3.6 [verified]" in recipe("facts", "", object="contact")
    assert recipe("facts", "P-2.26", version="8.2.3") == "No facts matched."
    assert recipe("facts", "P-2.26", object="Contact") == "No facts matched."
    assert recipe("facts", "P-2.26", kind="data") == "No facts matched."
    assert json.loads(recipe("get", "n-28"))["status"] == "unverified"
    assert "No fact" in recipe("get", "P-999")
    assert "No fact" in recipe("evidence", "P-999")
    with tempfile.TemporaryDirectory() as tmp, patch.object(server, "_ROOT", Path(tmp) / "kb"):
        record = json.loads(recipe("get", "p-2.26"))
        assert record["card"] == "S50-T01" and record["proof"] == "run" and record["evidencePath"] is None
        assert "no local evidence card" in recipe("evidence", "P-2.26")
        path = Path(tmp) / "dev/tasks/done/S50-usr/T01-evidence.md"
        path.parent.mkdir(parents=True)
        path.write_text("## Report\n\nP-2.260 is another fact.", encoding="utf-8")
        assert "no explicit reference" in recipe("evidence", "P-2.26")
        path.write_text("## Report\n\nP-2.26. An OData check returned 200.\n\nOther text.", encoding="utf-8")
        assert json.loads(recipe("get", "P-2.26"))["evidencePath"] == "dev/tasks/done/S50-usr/T01-evidence.md"
        evidence = recipe("evidence", "P-2.26")
        assert "An OData check returned 200." in evidence and "Other text." not in evidence


def test_family_profiles_follow_the_members_and_the_kept_names():
    import json
    from families import FAMILIES, kept
    flat = set(json.loads(_families_run("flat", _NAMES)[0]))
    for role in ("dev", "tester"):
        want = {f for f, actions in FAMILIES.items() if set(actions.values()) & server.PROFILES[role]} | kept(server.PROFILES[role] & flat)
        out, err = _families_run("families", _NAMES, role)
        assert set(json.loads(out)) == want and not err.strip(), (role, set(json.loads(out)) ^ want)
        line, _ = _families_run("families", "print(server.tool_stats(1).splitlines()[0])", role)
        assert line == f"profile: {role} ({len(want)} of 29 tools)", line
    assert "fire_timer" not in json.loads(_families_run("families", _NAMES, "dev")[0]) and "push_package" not in json.loads(_families_run("families", _NAMES, "tester")[0])


def test_a_tool_that_raises_answers_an_error_line_and_is_logged():
    """A parser that chokes inside a tool is an `error: ...` answer the agent can read, one line of `.stats/errors.jsonl`
    (tool, argument names, the error, the last frames - no value) and an `errors:` line in tool_stats."""
    import json
    import tool_stats
    folder = Path(tempfile.mkdtemp())
    try:
        def broken(path: str, limit: int = 5) -> str:
            raise TypeError("object of type 'NoneType' has no len()")

        with patch.dict(os.environ, {"CREATIO_KB_STATS_DIR": str(folder)}):
            answer = tool_stats.instrument(broken, folder)("C:/secret/pkg", limit=3)
        assert answer.startswith("error: TypeError: object of type 'NoneType' has no len() - the parser or the tool failed; the call is logged in ") and answer.endswith("errors.jsonl (tool_stats lists it)"), answer
        lines = [json.loads(l) for l in (folder / "errors.jsonl").read_text(encoding="utf-8").splitlines()]
        assert len(lines) == 1 and lines[0]["tool"] == "broken" and lines[0]["args"] == {"path": 13, "limit": 1} and "secret" not in json.dumps(lines[0])
        assert lines[0]["where"][-1].endswith("in broken") and lines[0]["error"].startswith("TypeError")
        errors = tool_stats.read_errors(1, folder)
        assert len(errors) == 1 and tool_stats.errors_line(errors).startswith("errors: 1 (broken x 1); last: broken TypeError")
        assert tool_stats.summarise([], [], errors).endswith("\n" + tool_stats.errors_line(errors)) and tool_stats.summarise([], []) == "(no tool calls logged)\ngaps: 0"
    finally:
        shutil.rmtree(folder, ignore_errors=True)


def test_precommit_check_outside_git_answers_one_line_and_the_push_log_follows_tasks():
    """S46-T08 items 1 and 3."""
    with tempfile.TemporaryDirectory() as tmp:
        answer = server.precommit_check(tmp)
        assert answer == "not a git work tree: nothing checked (the staged-files rules need git)\nexit code 1", answer  # S52-T05: never `ok`
        pkg = Path(tmp) / "UsrPkg"
        pkg.mkdir()
        (pkg / "descriptor.json").write_text('{"Descriptor": {"Name": "UsrPkg", "UId": "00000000-0000-0000-0000-000000000001"}}', encoding="utf-8")
        (Path(tmp) / "011-shipments").mkdir()
        (Path(tmp) / "tasks" / "011-shipments").mkdir(parents=True)
        old = Path.cwd()
        os.chdir(tmp)
        try:
            with patch.object(push_module, "Clio", return_value=FakeClio()), patch.object(push_module, "_git", return_value=None):
                output = server.push_package(str(pkg), "dev", tasks=str(Path(tmp) / "tasks"), task="011-shipments", skip_drift=True, skip_sql_dates=True)
        finally:
            os.chdir(old)
        details = Path(next(line for line in output.splitlines() if line.startswith("details: "))[len("details: "):])
        assert details.parent == Path(tmp) / "tasks" / "011-shipments", details


def test_schema_layers_takes_a_comma_list():
    rows = [{"package": "Base", "extendParent": "false", "sl": "0", "pl": "0", "body": "", "size": 10, "md5": "a" * 32}]
    fake = FakeEnv()
    fake.sql = lambda text, counts=None: rows
    with patch.object(env_module, "open_environment", lambda env, project, **kw: fake):
        one, two = server.schema_layers("dev", "UsrA"), server.schema_layers("dev", "UsrA, UsrB")
    assert one.startswith("UsrA on dev: 1 copy") and "\n" in one and two == "\n".join([one, one.replace("UsrA", "UsrB", 1)]), two


def test_search_recipes_returns_a_single_hit_whole_and_lists_an_area():
    base = server.kb()
    top = base.search("HowToLoadDataWithSdkModel", area="FreedomUI", limit=1)
    with patch.object(type(base), "search", lambda self, q, area=None, limit=8: top):
        one = server.search_recipes("HowToLoadDataWithSdkModel", "FreedomUI")
    many = server.search_recipes("lookup", "FreedomUI")
    assert one.startswith('1 recipe for "HowToLoadDataWithSdkModel"') and "primaryColumnValue" in one and "\ncode: " in one, one[:300]
    assert "[FreedomUI]" in many.splitlines()[0] and f"Use {server._call('get_recipe', '<id>')}" in many and "viewConfigDiff" not in many
    assert server.search_recipes("", "Tools").count("[Tools]") > 1 and not hasattr(server, "list_recipes")


def test_verify_pushed_ends_with_each_schemas_layer_line():
    rows = [{"package": "Base", "extendParent": "false", "sl": "0", "pl": "0", "body": "", "size": 10, "md5": "a" * 32},
            {"package": "UsrCustom", "extendParent": "true", "sl": "1", "pl": "1", "body": "", "size": 5, "md5": "b" * 32}]
    fake = FakeEnv()
    fake.sql = lambda text, counts=None: rows
    results = [("UsrOrder", "same"), ("UsrOrder_FormPage", "not on the site")]
    with patch.object(env_module, "open_environment", lambda env, *a, **kw: fake), patch("creatio_schemas.cli.resolve_package", lambda p, project=None: p), \
            patch("creatio_schemas.verify.verify", lambda *a, **kw: results):
        lines = server.verify_pushed("UsrPkg", "dev").splitlines()
        assert lines[-1] == "1 same, 1 not" and lines[2:4] == ["UsrOrder: UsrCustom < Base", "UsrOrder_FormPage: UsrCustom < Base"], lines

        def failing(text, counts=None):
            raise RuntimeError("sql: [ERR] boom")
        fake.sql = failing
        lines = server.verify_pushed("UsrPkg", "dev").splitlines()
        assert lines[0].endswith("same") and lines[2].startswith("layers: not read (") and lines[-1] == "1 same, 1 not", lines


def test_site_takes_a_clio_name_or_a_project_path():
    seen = []
    with patch.object(env_module, "open_environment", lambda env=None, project=None, **kw: seen.append((env, project)) or FakeEnv()):
        server._site(" dev ")
        server._site("C:/work/project.json")
        assert seen == [("dev", None), (None, "C:/work/project.json")], seen
        for tool, args in (("env_sql", ("select 1",)), ("env_odata", ("Contact",)), ("env_call", ("GET", "rest/x")),
                           ("describe_table", ("UsrOrder",)), ("sample_records", ("UsrOrder",)), ("lookup_values", ("UsrStatus",)),
                           ("make_fixture", ("UsrOrder",)), ("run_process", ("UsrProcess",)), ("process_runs", ())):
            seen.clear()
            with contextlib.suppress(AttributeError):  # the fake has no run_process; on flat the instrumented tool answers error:, on families the bare function raises
                getattr(server, tool)("p/project.json", *args)
            assert seen == [(None, "p/project.json")], (tool, seen)


def test_verify_pushed_resolves_a_name_through_a_project_env():
    import json
    with tempfile.TemporaryDirectory() as tmp:
        pkg = Path(tmp) / "ws" / "packages" / "UsrPkg"
        pkg.mkdir(parents=True)
        project = Path(tmp) / "project.json"
        project.write_text(json.dumps({"package": {"workspace": "ws"}}), encoding="utf-8")
        seen = []
        with patch.object(env_module, "open_environment", lambda env=None, project=None, **kw: FakeEnv()), \
                patch("creatio_schemas.verify.verify", lambda package, *a, **kw: seen.append(package) or [("UsrOrder", "same")]):
            assert server.verify_pushed("UsrPkg", str(project)).endswith("1 same, 0 not")
            missing = server.verify_pushed("UsrNone", str(project))
        assert seen == [pkg], seen
        assert missing.startswith("error: no package folder named UsrNone: looked under ") and str(Path(tmp) / "ws" / "packages") in missing \
            and str(Path.cwd() / "packages") in missing, missing


def _capability_table():
    rows = ["| Tool | Risk | Scope | Site write prerequisites | Evidence | May read secrets | May modify tests |",
            "| --- | --- | --- | --- | --- | --- | --- |"]
    for tool, cap in sorted(server.CAPABILITIES.items()):
        risk = cap["risk"] + (f' / {cap["write_risk"]}' if cap["write_risk"] else "")
        requirements = ", ".join(cap["requires"]).replace("|", " or ") or "-"
        flags = ["yes" if cap[key] else "no" for key in ("produces_evidence", "may_read_secrets", "may_modify_tests")]
        rows.append("| " + " | ".join([f"`{tool}`", risk, cap["scope"], requirements, *flags]) + " |")
    return "\n".join(rows)


def test_capability_coverage_readme_and_published_annotations():
    import asyncio
    import json
    from families import FAMILIES

    flat, _ = _families_run("flat", _NAMES)
    assert set(json.loads(flat)) == set(server.CAPABILITIES)
    readme = Path(__file__).with_name("README.md").read_text(encoding="utf-8")
    assert readme.split("<!-- capabilities:start -->\n")[1].split("\n<!-- capabilities:end -->")[0] == _capability_table()
    for published in asyncio.run(server.mcp.list_tools()):
        members = FAMILIES[published.name].values() if published.name in FAMILIES else [published.name]
        risks = {server.CAPABILITIES[t][key] for t in members for key in ("risk", "write_risk")} - {""}
        hints = published.annotations.model_dump(by_alias=True)
        assert hints["readOnlyHint"] == (risks == {"read"}), published.name
        assert hints["destructiveHint"] == ("destructive" in risks), published.name


def test_published_site_writes_check_the_project_before_dispatch():
    import asyncio
    import json

    def call(tool, **arguments):
        result = asyncio.run(server.mcp.call_tool(tool, arguments))
        return result.content[0].text

    with tempfile.TemporaryDirectory() as tmp:
        folder = Path(tmp)
        project = folder / "project.json"
        package = folder / "UsrPkg"
        package.mkdir()
        (package / "descriptor.json").write_text("{}", encoding="utf-8")

        def write_project(kind, may_break=False):
            project.write_text(json.dumps({"environment": {"kind": kind, "clioName": "dev", "mayBreak": may_break}}),
                               encoding="utf-8")

        with patch.dict(os.environ, {"CREATIO_KB_STATS_DIR": tmp, "CREATIO_KB_STATS": "1"}), \
                patch.object(push_module, "push", return_value=0) as push, \
                patch.object(server, "_site") as site, patch.object(server, "_ci", return_value="ok") as ci:
            site.return_value.sql.return_value = [{"UsrStatus": "ok"}]
            args = {"package": str(package), "env": str(project), "dry_run": True}
            write_project("prod")
            assert call("push_package", **args) == (
                "refused: push_package needs kind dev or test, the project says prod (project.json environment.kind)")
            assert call("env_sql", env=str(project), sql="select 1") == '{"UsrStatus": "ok"}'
            assert call("env_sql", env=str(project), sql="select 1", write=True).startswith("refused: env_sql needs kind")
            push.assert_not_called()
            assert site.call_count == 1
            write_project("dev")
            assert call("push_package", **args) == "exit code 0"
            assert push.call_args.args[1] == "dev" and push.call_args.kwargs["project"] == project
            assert call("push_package", **(args | {"env": "dev"})).startswith("refused: push_package needs the site's kind")
            assert call("push_package", **(args | {"env": "test", "project": str(project)})).endswith("environment.clioName")
            assert call("push_package", **(args | {"env": str(folder / "missing.json")})).endswith("readable project.json environment")
            assert call("ci_deploy", packages=tmp, env=str(project)).endswith("environment.mayBreak=true")
            ci.assert_not_called()
            write_project("test", may_break=True)
            assert call("ci_deploy", packages=tmp, env=str(project)) == "ok"
            assert ci.call_args.args[1][3] == "dev"
            writer = {"env": "dev", "path": tmp, "child": "UsrOrder", "parent": "UsrPkg", "evidence": tmp}
            assert (call("merge", action="run", **writer) if server.TOOLS == "families" else call("merge_run", **writer)).startswith(
                "refused: merge_run needs the site's kind")
            reader = {"env": "dev", "entity": "UsrOrder"}
            with patch("creatio_schemas.testdata.make_fixture", return_value="ok"):
                assert (call("records", action="fixture", **reader) if server.TOOLS == "families" else call("make_fixture", **reader)) == "ok"
            rows = server.stats_log.read(1)
            assert len([r for r in rows if r.get("refused") is True]) == 7
            assert "refused: 7" in call("tool_stats").splitlines()


def test_published_tools_append_matching_facts_and_count_them():
    import asyncio

    def record(n, version="8.3.2", severity="hard", term="object"):
        return {"id": f"P-{n}", "statement": f"Check Order rule {n}.", "attachTo": ["describe_package"],
                "severity": severity, "scope": {"platform": [version]}, "objects": [], "kinds": [term]}

    def call(tool, **arguments):
        return asyncio.run(server.mcp.call_tool(tool, arguments)).content[0].text

    records = [record(1, severity="note"), record(2), record(3, "8.2.3"), record(4),
               record(5, term="Contact"), record(6)]
    with tempfile.TemporaryDirectory() as tmp:
        folder = Path(tmp)
        args = {"package": str(folder / "UsrPkg"), "kind": "object"}
        with patch.object(server, "_FACT_COUNTS", server.Counter()), \
                patch.dict(os.environ, {"CREATIO_KB_STATS": "1", "CREATIO_KB_STATS_DIR": tmp}), \
                patch("creatio_schemas.describe.describe_package", return_value="answer"), \
                patch.object(server.facts, "load", return_value=records), \
                patch.object(server, "_platform_version", return_value="8.3.2.4199"):
            out = (call("describe", action="package", **args) if server.TOOLS == "families"
                   else call("describe_package", **args))
            assert re.findall(r"^fact (P-\d+):", out, re.M) == ["P-2", "P-4", "P-6"], out
            assert f'({server._call("get_recipe", json.dumps("P-2"))})' in out
            assert "facts appended (session): describe_package 3" in call("tool_stats")
            assert server._with_facts("describe_item", "answer", args) == "answer"


def test_fact_version_fallback_and_caps_keep_the_answer_tail():
    records = [
        {"id": "P-1", "statement": "Check " + "Order " * 100, "severity": "hard"},
        {"id": "P-2", "statement": "Check Order.", "severity": "hard"},
        {"id": "P-3", "statement": "Read Order.", "severity": "note"},
    ]
    for record in records:
        record.update(attachTo=["search_recipes", "env_sql", "process_runs"], objects=["Order"], kinds=[],
                      scope={"platform": ["8.3"]})
    with tempfile.TemporaryDirectory() as tmp:
        folder = Path(tmp)
        project = folder / "project.json"
        project.write_text(json.dumps({"paths": {"workspace": "."},
                                       "environment": {"clioName": "dev", "platformVersion": "8.2.3"}}),
                           encoding="utf-8")
        tail = "showing 1 of 2 rows; details: UsrOrder.jsonl"
        args = {"query": "Order", "project": str(project)}
        assert server._platform_version(str(project)) == "8.2.3"
        assert server._platform_version("dev") == server._platform_version(str(folder / "missing.json")) == ""
        with patch.object(server.facts, "load", return_value=records), \
                patch.object(server, "_FACT_COUNTS", server.Counter()), \
                patch.object(server, "CAPS", {"search_recipes": len(tail) + 62}), \
                patch.object(server, "ENV_SQL_CAP", len(tail)), \
                patch.object(server, "DETAILS_CAP", len(tail)):
            assert server._with_facts("search_recipes", tail, args) == tail
            assert server._with_facts("env_sql", tail, {"sql": "Order"}) == tail
            assert server._with_facts("process_runs", tail, {"process": "Order"}) == tail
            cache = folder / ".creatio-env"
            cache.mkdir()
            (cache / "dev.json").write_text('{"platformVersion":"8.3.2"}', encoding="utf-8")
            result = server._with_facts("search_recipes", tail, args)
            assert len(result) <= server.CAPS["search_recipes"]
            assert result.startswith(tail + "\nfact P-2:")
            uncapped = server._with_facts("search_recipes", tail, {"query": "Order", "detail": True})
            assert len(uncapped) - len(tail) <= 600 and re.findall(r"^fact (P-\d+):", uncapped, re.M) == ["P-2", "P-3"]
            assert server._with_facts("search_recipes", "error: UsrOrder", args) == "error: UsrOrder"
            with patch.object(server.facts, "load", side_effect=OSError):
                assert server._with_facts("search_recipes", tail, args) == tail


def test_with_details_uses_the_temp_folder_and_keeps_each_answer():
    full = "UsrOrder\n" * 100
    with tempfile.TemporaryDirectory() as tmp, patch.object(server.tempfile, "gettempdir", return_value=tmp), \
            patch.object(server, "strftime", return_value="20261130-120000"):
        assert server._with_details("UsrOrder", 250, "schema_layers") == "UsrOrder"
        assert not list(Path(tmp).iterdir())
        for sequence in (1, 2):
            answer = server._with_details(full, 250, "schema_layers")
            path = Path(tmp) / "creatio-kb" / f"schema_layers-20261130-120000-{sequence}.jsonl"
            assert answer.startswith("UsrOrder\n")
            assert len(answer) <= 250 and answer.endswith(f"details: {path}")
            assert [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()] == full.split("\n")


def test_env_sql_details_contain_every_row():
    rows = [{"Id": i, "Name": "UsrOrder"} for i in range(500)]
    with tempfile.TemporaryDirectory() as tmp, patch.object(server.tempfile, "gettempdir", return_value=tmp), \
            patch.object(server, "_site", return_value=_SqlEnv(rows[:5])) as site:
        assert "details:" not in server.env_sql("dev", "select 1")
        assert not list(Path(tmp).iterdir())
        site.return_value = _SqlEnv(rows)
        lines = server.env_sql("dev", "select 1", limit=0).splitlines()
        shown = len(lines) - 1
        assert 0 < shown < 500
        assert lines[-1].startswith(f"showing {shown} of 500 rows; details: ")
        assert len("\n".join(lines)) <= server.ENV_SQL_CAP
        assert [json.loads(line) for line in lines[:-1]] == rows[:shown]
        path, = (Path(tmp) / "creatio-kb").glob("env_sql-*.jsonl")
        assert str(path) in lines[-1]
        assert [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()] == rows
        assert server.env_sql("dev", "select 1", limit=2).splitlines()[-1].startswith("showing 2 of 500 rows;")


def _assert_large_answer(name, call):
    full = "UsrOrder started\nstopped on: UsrStatus\n" + "UsrOrder detail\n" * 600
    with tempfile.TemporaryDirectory() as tmp, patch.object(server.tempfile, "gettempdir", return_value=tmp):
        answer = call(full)
        path, = (Path(tmp) / "creatio-kb").glob(f"{name}-*.jsonl")
        assert answer.startswith("UsrOrder started\nstopped on: UsrStatus\n")
        assert len(answer) <= server.DETAILS_CAP
        assert answer.splitlines()[-1] == f"details: {path}"
        return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


def test_process_runs_details():
    def call(full):
        with patch.object(server, "_site"), patch("creatio_schemas.runs.process_runs"), \
                patch("creatio_schemas.runs.render_runs", return_value=full):
            return server.process_runs("dev")
    assert _assert_large_answer("process_runs", call).count("UsrOrder detail") == 600


def test_process_error_details():
    def call(full):
        with patch.object(server, "_site"), patch("creatio_schemas.runs.process_error"), \
                patch("creatio_schemas.runs.render_error", return_value=full):
            return server.process_error("dev", "5d2a1c3e-0000-4000-8000-000000000001")
    assert _assert_large_answer("process_error", call).count("UsrOrder detail") == 600


def test_verify_pushed_details():
    def call(full):
        with patch.object(server, "_site"), patch("creatio_schemas.cli.resolve_package"), \
                patch("creatio_schemas.verify.verify", return_value=[]), \
                patch("creatio_schemas.verify.render", return_value=full + "1 same, 0 not"):
            return server.verify_pushed("UsrPkg", "dev")
    assert _assert_large_answer("verify_pushed", call)[-1] == "1 same, 0 not"


def test_schema_layers_details():
    def call(full):
        with patch.object(server, "_site", return_value=_SqlEnv([])), \
                patch("creatio_schemas.describe.layers.schema_layers"), \
                patch("creatio_schemas.describe.layers.render", return_value=full):
            return server.schema_layers("dev", "UsrOrder")
    assert _assert_large_answer("schema_layers", call).count("UsrOrder detail") == 600


def test_published_definitions_carry_no_date_path_or_name():
    import re
    bad = [re.compile(r"\d{4}-\d{2}-\d{2}"), re.compile(r"C:.Users", re.I), re.compile("DESKTOP")]
    private = next((p / ".private" / "real-names.txt" for p in Path(__file__).resolve().parents if (p / ".private" / "real-names.txt").is_file()), None)
    if private is None:
        print("note: no private names list readable; the pattern part only")
    else:
        bad += [re.compile(s) for s in (l.strip() for l in private.read_text(encoding="utf-8-sig").splitlines()) if s and not s.startswith("#")]
    for t in server.mcp._tool_manager.list_tools():
        text = (t.description or "") + json.dumps(t.parameters)
        for rx in bad:
            assert not rx.search(text), f"{t.name}: {rx.pattern!r}"


def test_push_and_index_answers_start_with_the_site_line(tmp_path=None):
    root = Path(tempfile.mkdtemp())
    (root / ".creatio-env").mkdir()
    (root / ".creatio-env" / "dev.json").write_text(json.dumps({"fingerprint": "abcdef0123456789"}), encoding="utf-8")
    project = root / "project.json"
    project.write_text(json.dumps({"paths": {"workspace": "."}, "environment": {"clioName": "dev"}}), encoding="utf-8")
    assert server._site_line(str(project)) == "site abcdef01" + chr(10)
    assert server._site_line("") == "" and server._site_line(str(root / "none.json")) == ""
    server._tools_path()
    with patch("creatio_schemas.describe.index_workspace", return_value="indexed"):
        assert server.index_workspace(str(root), project=str(project)) == "site abcdef01" + chr(10) + "indexed"
    shutil.rmtree(root)


def test_ci_check_runs_the_architecture_gate():
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp) / "packages"
        shutil.copytree(TOOLS / "objects/tests/fixtures/UsrPkg", root / "UsrPkg")
        config = Path(tmp) / "architecture.json"
        config.write_text(json.dumps({"levels": [{"level": 1, "package": "UsrModel"},
                                                  {"level": 4, "package": "UsrPkg"}]}), encoding="utf-8")
        result = server.ci_check(str(root), architecture=str(config))
        assert "arch: object  UsrOrder defined in UsrPkg" in result and result.endswith("exit code 1"), result
        assert server.ci_check(str(root)).endswith("exit code 0")


def test_ci_check_json_answers_the_architecture_report():
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp) / "packages"
        shutil.copytree(TOOLS / "objects/tests/fixtures/UsrPkg", root / "UsrPkg")
        config = Path(tmp) / "architecture.json"
        config.write_text(json.dumps({"levels": [{"level": 1, "package": "UsrModel"}, {"level": 4, "package": "UsrPkg"}]}), encoding="utf-8")
        report = json.loads(server.ci_check(str(root), architecture=str(config), json=True))
        assert report["status"] == "blocked" and report["violations"] and "lines" not in report, report
        assert server.ci_check(str(root), json=True).endswith("exit code 0")  # no architecture: the package rules as before


def test_describe_brief_is_the_describe_family_action_with_a_cap():
    from families import FAMILIES
    pages = str(TOOLS / "pages" / "tests" / "fixtures" / "UsrPkg")
    text = server.describe_brief(pages)
    assert text.startswith("UsrPkg  assembly package, no architecture config") and "\nobjects:\n  UsrOrder  parent BaseEntity" in text
    assert server._family_tool("describe", FAMILIES["describe"])("brief", package=pages) == text
    with patch.dict(server.CAPS, {"describe_brief": 300}):
        cut = server.describe_brief(pages)
        assert len(cut) <= 300 and cut.splitlines()[-1].startswith("details: ") and server.describe_brief(pages, detail=True).startswith(text.splitlines()[0])
    error = server.describe_brief(str(TOOLS / "nope")).splitlines()
    assert error[0].startswith("error: ") and error[1].startswith("try: ") and "describe" in error[1], error


def test_env_sql_names_the_guid_columns_and_ends_an_error_with_the_next_call():
    person, status, row = (f"5d2a1c3e-0000-4000-8000-00000000000{n}" for n in (1, 2, 3))

    class Site(_SqlEnv):
        def sql(self, text, counts=None):
            if 'from "Contact"' in text:
                return [{"Id": person.upper(), "Name": "Supervisor"}]
            if 'from "UsrStatus"' in text:
                raise RuntimeError("sql: 42P01: no such table")  # the lookup table cannot be named: the GUID stays
            return super().sql(text, counts)

    rows = [{"Id": row, "CreatedById": person, "UsrStatusId": status, "Qty": 3}]
    with patch.object(server, "_site", return_value=Site(rows)):
        assert json.loads(server.env_sql("dev", "select 1")) == {"Id": row, "CreatedBy": "Supervisor", "UsrStatusId": status, "Qty": 3}
        assert json.loads(server.env_sql("dev", "select 1", detail=True)) == rows[0]
    with patch.object(server, "_site", side_effect=RuntimeError("sql: [ERR] boom")):
        assert server.env_sql("dev", "select boom").splitlines()[-1] == 'try: env_sql(env, "select ... limit 20")'


def test_record_answers_name_lookups_print_the_id_last_and_end_a_cut_with_one_tail():
    head, other = "5d2a1c3e-0000-4000-8000-000000000001", "5d2a1c3e-0000-4000-8000-000000000002"
    text = f"UsrOrder: 1 record(s)\nUsrOrder {head}\n  Name (text) = A\n  UsrStatusId (lookup UsrOrderStatus) = Draft ({other})\n  Gone (lookup X) = {other} (no row)\ncolumns: 3"
    answer = server._ids_last(text)
    assert answer == f"UsrOrder: 1 record(s)\nUsrOrder\n  Name (text) = A\n  UsrStatusId (lookup UsrOrderStatus) = Draft\n  Gone (lookup X) = {other} (no row)\n  Id = {head}\ncolumns: 3"
    assert server._tail("a\nb\n  ... 7 more; add limit=0 for all", "sample_records", "env, entity") == \
        f"a\nb\nshowing 2 of 9; next: {server._call('sample_records', 'env, entity, limit=0')}"
    assert server._tail("a\n  ... 2 more; next: offset=1; add limit=0 for all", "lookup_values", "env, lookup") == \
        f"a\nshowing 1 of 3; next: {server._call('lookup_values', 'env, lookup, offset=1')}"
    assert server._tail("a\nb", "lookup_values", "env, lookup") == "a\nb"
    cols = lambda *names: [{"column": n, "type": "character varying", "length": "250", "nullable": "YES", "default": "''"} for n in names]
    fake = ScriptedEnv({"table_name = 'UsrOrderStatus' order by ordinal_position": cols("Id", "Name"), "count(*)": [{"n": 3}],
                        'from "UsrOrderStatus" order by "Name", "Id" offset': [{"Id": head, "Name": "Draft"}], "information_schema.columns": []})
    with patch.object(env_module.Environment, "from_clio", staticmethod(lambda name, **kw: fake)):
        lines = server.lookup_values("dev", "UsrOrderStatus", limit=1).splitlines()
        assert lines == ["UsrOrderStatus: 3 rows", f"Draft  Id {head}", f"showing 1 of 3; next: {server._call('lookup_values', 'env, lookup, offset=1')}"]


def test_roles_name_only_and_detail_adds_the_ids_asked_about():
    uid, person = "11111111-1111-1111-1111-111111111111", "22222222-2222-2222-2222-222222222222"
    fake = ScriptedEnv({"where \"Name\" = 'UsrManagers'": [{"Id": person, "Name": "UsrManagers", "SysAdminUnitTypeValue": 6}],
                        'm."Name" as "member"': [{"id": uid, "member": "ivan", "contact": "Ivan P", "kind": 4}],
                        'u."SysAdminUnitTypeValue" = 4': [{"Id": uid, "login": "ivan", "contact": "Ivan P"}],
                        'r."Name" as "role"': [{"id": person, "role": "UsrManagers", "kind": 6}],
                        '"ParentRoleId", "SysAdminUnitTypeValue" from "SysAdminUnit"': [{"Id": person, "Name": "UsrManagers", "ParentRoleId": None, "SysAdminUnitTypeValue": 6}],
                        'from "SysFuncRoleInOrgRole"': [], 'from "SysUserInRole" where': [{"SysUserId": uid, "SysRoleId": person}], 'select "SysAdminUnitId" as "id"': []})
    with patch.object(env_module.Environment, "from_clio", staticmethod(lambda name, **kw: fake)):
        assert uid not in server.role_members("dev", "UsrManagers") + server.user_roles("dev", "ivan") + server.role_diff("dev", "UsrManagers", "ivan")
        assert server.role_members("dev", "UsrManagers", detail=True).endswith(f"\nids: UsrManagers={person}")
        assert server.user_roles("dev", "ivan", detail=True).endswith(f"\nids: ivan={uid}")
        assert server.role_diff("dev", "UsrManagers", "ivan", detail=True) == \
            f"in UsrManagers: -\nnot in UsrManagers: ivan\nids: UsrManagers={person}, ivan={uid}\nexit code 1"


def test_detail_lifts_the_cap_of_the_site_answers_and_a_cut_names_its_file():
    full = "UsrOrder detail\n" * 600
    whole = full.rstrip("\n")
    assert all(server.CAPS[name] == server.DETAILS_CAP for name in ("process_runs", "process_error", "verify_pushed", "schema_layers", "cases_from_package",
                                                                    "record_context", "role_diff")) and server.CAPS["env_sql"] == server.ENV_SQL_CAP
    with tempfile.TemporaryDirectory() as tmp, patch.object(server.tempfile, "gettempdir", return_value=tmp), patch.object(server, "_site", return_value=_SqlEnv([])):
        with patch("creatio_schemas.runs.process_runs"), patch("creatio_schemas.runs.render_runs", return_value=full):
            assert server.process_runs("dev").splitlines()[-1].startswith("details: ") and server.process_runs("dev", detail=True) == whole
        with patch("creatio_schemas.runs.process_error"), patch("creatio_schemas.runs.render_error", return_value=full):
            assert server.process_error("dev", "x", detail=True) == whole
        with patch("creatio_schemas.describe.layers.schema_layers"), patch("creatio_schemas.describe.layers.render", return_value=full):
            assert server.schema_layers("dev", "UsrOrder", detail=True) == full
        with patch("creatio_schemas.cli.resolve_package"), patch("creatio_schemas.verify.verify", return_value=[]), \
                patch("creatio_schemas.verify.render", return_value=full + "1 same, 0 not"):
            assert server.verify_pushed("UsrPkg", "dev", detail=True).startswith(full)
        lines = [f"wrote integration/UsrOrder{n}.act" for n in range(600)]
        with patch("creatio_schemas.cases.cases_from_package", return_value=lines):
            answer = server.cases_from_package(tmp, out=tmp)
            *shown, tail = answer.splitlines()
            assert len(answer) <= server.DETAILS_CAP
            assert re.fullmatch(r"showing (\d+) of 601 lines; details: .+", tail) and int(re.match(r"showing (\d+)", tail)[1]) == len(shown), tail
            assert server.cases_from_package(tmp, out=tmp, detail=True).endswith("exit code 0") and len(server.cases_from_package(tmp, out=tmp, detail=True)) > server.DETAILS_CAP
    # the family dispatcher forwards `detail` to the member that declares it
    dispatch = server._family_tool("records", server.FAMILIES["records"])
    with patch.object(server, "lookup_values", lambda env, lookup, limit=40, offset=0, detail=False: f"detail={detail}"):
        assert dispatch("lookup", "dev", "UsrOrderStatus", detail=True) == "detail=True" and dispatch("lookup", "dev", "UsrOrderStatus") == "detail=False"


def test_merge_options_are_optional_in_both_tool_lists():
    code = """
tools = {tool.name: tool.input_schema for tool in asyncio.run(server.mcp.list_tools())}
name = "merge" if server.TOOLS == "families" else "merge_layers"
schema = tools[name]
print(json.dumps(schema))
"""
    for mode in ("families", "flat"):
        schema = json.loads(_families_run(mode, code)[0])
        assert schema["properties"]["decisions"]["type"] == "string", schema
        assert schema["properties"]["across_branches"]["type"] == "boolean", schema
        assert schema["properties"]["order"]["type"] == "string", schema
        assert schema["properties"]["only"]["type"] == "string", schema
        assert not {"decisions", "across_branches", "order", "only"} & set(schema.get("required", [])), schema

    from unittest.mock import patch

    layers = server._family_tool("merge", server.FAMILIES["merge"])
    with patch("creatio_schemas.describe.merge.merge_schema", return_value=("ok", 0)) as merge:
        assert layers("layers", path=".", schema="UsrOrderPage", decisions="decisions.json",
                      across_branches=True, order="hierarchy", only="UsrA, UsrB") == "ok\nexit code 0"
        assert merge.call_args.kwargs["across_branches"] is True
        assert merge.call_args.kwargs["order"] == "hierarchy"
        assert merge.call_args.kwargs["decisions"] == "decisions.json"
        assert merge.call_args.kwargs["only"] == {"UsrA", "UsrB"}


def test_ten_knowledge_base_questions_return_their_fact_ids():
    import kb_score
    questions = {q[0]: q for q in kb_score.load(Path(__file__).resolve().parent.parent.parent / "dev" / "benchmark" / "kb-questions.md")}
    if not questions:  # the kitchen (dev/) is gitignored: a clone without it has no question file
        return
    for qid in ("Q03", "Q04", "Q06", "Q12", "Q16", "Q17", "Q19", "Q22", "Q26", "Q28"):
        _, kind, question, expect = questions[qid]
        fact_ids, recipes, _ = kb_score.ask(question)
        assert all(e in fact_ids for e in expect) if kind == "C" else any(e in fact_ids for e in expect), (qid, expect, fact_ids)


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            print("ok", name)
