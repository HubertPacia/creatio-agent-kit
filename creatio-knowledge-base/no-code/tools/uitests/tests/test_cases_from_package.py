"""cases-from-package on fixture packages: python tests/test_cases_from_package.py (no site; a fake env answers the lookup)."""

import contextlib
import io
import json
import shutil
import sys
import tempfile
from pathlib import Path
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
TOOLS = HERE.parent.parent
sys.path.insert(0, str(TOOLS))
sys.path.insert(0, str(HERE.parent))

from creatio_schemas import EntitySchema  # noqa: E402
from creatio_schemas.cases import HEADER_START, Stop, cases_from_package, coverage_report, page_case, sample, tests_root  # noqa: E402
from creatio_schemas.cases import compare_signal_runs, signal_case, signal_runs, smoke_case  # noqa: E402
from creatio_schemas.page.fold import folded_page_file  # noqa: E402
from creatio_schemas.page.schema import PageSchema  # noqa: E402
from uitests import main  # noqa: E402

PAGES = TOOLS / "pages" / "tests" / "fixtures" / "UsrPkg"
PROCS = TOOLS / "process" / "tests" / "fixtures" / "UsrPkg"


def package(tmp: Path) -> Path:
    """The pages fixture (objects UsrOrder, UsrOrderStatus, UsrPkg and two form pages) plus a process from the process fixture."""
    pkg = tmp / "UsrPkg"
    shutil.copytree(PAGES, pkg)
    name = "UsrProcess_0d4c445"
    shutil.copytree(PROCS / "Schemas" / name, pkg / "Schemas" / name)
    shutil.copytree(PROCS / "Resources" / (name + ".Process"), pkg / "Resources" / (name + ".Process"))
    return pkg


class FakeEnv:
    def __init__(self, rows):
        self.rows, self.asked = rows, []

    def odata(self, entity, select=None, filter=None, top=None):
        self.asked.append(entity)
        return self.rows.get(entity, [])


def test_an_object_a_process_and_a_page_give_their_cases_and_configuration():
    tmp = Path(tempfile.mkdtemp())
    try:
        out = tmp / "out"
        report = cases_from_package(package(tmp), out)
        assert "wrote UsrPkg/integration/UsrOrder.act" in report and "wrote UsrPkg/integration/UsrProcess_0d4c445.act" in report
        assert "wrote UsrPkg/integration/UsrProcess_0d4c445.json" in report and "wrote UsrPkg/pages/UsrOrderForm.json" in report
        case = (out / "UsrPkg" / "integration" / "UsrOrder.act").read_text(encoding="utf-8").splitlines()
        assert case[0].startswith(HEADER_START) and case[1] == "# schema: UsrOrder" and "use Supervisor" in case
        assert any(l.startswith("insert UsrOrder as R set UsrName=UsrName") and "UsrEmail=test" in l for l in case)  # the required columns only
        assert "check-record UsrOrder Id=$R exists" in case and "delete UsrOrder $R" in case
        update = next(l for l in case if l.startswith("update UsrOrder $R set "))
        assert f"check-record UsrOrder Id=$R has {update.split()[4].split('=')[0]} eq {update.split('=')[1]}" in case
        process = (out / "UsrPkg" / "integration" / "UsrProcess_0d4c445.act").read_text(encoding="utf-8")
        assert "start UsrProcess_0d4c445" in process and process.startswith(HEADER_START)
        assert '"parameters"' in (out / "UsrPkg" / "integration" / "UsrProcess_0d4c445.json").read_text(encoding="utf-8")
        # a page whose form lacks the required columns is a stop, in the case and in the report, never a guess
        assert "stop UsrOrder_FormPage: required column UsrName is not an element of UsrOrder_FormPage" in report
        assert "# stop: required column UsrName" in (out / "UsrPkg" / "e2e" / "UsrOrder_FormPage.act").read_text(encoding="utf-8")
        page_file = (out / "UsrPkg" / "pages" / "UsrOrderForm.json").read_text(encoding="utf-8")
        assert '"SaveButton"' in page_file
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_an_edited_case_survives_a_second_run():
    tmp = Path(tempfile.mkdtemp())
    try:
        pkg, out = package(tmp), tmp / "out"
        cases_from_package(pkg, out)
        edited = out / "UsrPkg" / "integration" / "UsrOrder.act"
        edited.write_text(edited.read_text(encoding="utf-8").replace(HEADER_START, "# mine"), encoding="utf-8")
        regenerated = out / "UsrPkg" / "integration" / "UsrPkg.act"
        regenerated.write_text(regenerated.read_text(encoding="utf-8") + "# appended\n", encoding="utf-8")
        report = cases_from_package(pkg, out)
        assert "kept UsrPkg/integration/UsrOrder.act (edited: no generated header)" in report
        assert "wrote UsrPkg/integration/UsrPkg.act" in report and "# appended" not in regenerated.read_text(encoding="utf-8")  # still generated: rewritten
        assert edited.read_text(encoding="utf-8").startswith("# mine")
        assert "same UsrPkg/integration/UsrProcess_0d4c445.json" in report
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_a_lookup_needs_env_or_it_is_a_stop():
    column = {"A2": "UsrStatus", "S2": "x"}
    try:
        sample(column, "Lookup", None, ref="UsrOrderStatus")
    except Stop as e:
        assert str(e) == "lookup UsrStatus: no value - give --env or edit"
    else:
        raise AssertionError("expected Stop")
    env = FakeEnv({"UsrOrderStatus": [{"Id": "11111111-1111-4111-8111-111111111111"}]})
    cache = {}
    assert sample(column, "Lookup", env, cache, ref="UsrOrderStatus") == "11111111-1111-4111-8111-111111111111"
    sample(column, "Lookup", env, cache, ref="UsrOrderStatus")
    assert env.asked == ["UsrOrderStatus"]  # one read per object
    try:
        sample(column, "Lookup", FakeEnv({}), ref="UsrEmpty")
    except Stop as e:
        assert "UsrEmpty has no row" in str(e)
    else:
        raise AssertionError("expected Stop")
    assert sample({"A2": "UsrN"}, "Integer") == "1" and sample({"A2": "UsrM"}, "Money") == "100" and sample({"A2": "UsrB"}, "Boolean") == "false"
    try:
        sample({"A2": "UsrBlob"}, "Binary")
    except Stop as e:
        assert "no sample value for type Binary" in str(e)
    else:
        raise AssertionError("expected Stop")


def test_a_page_that_shows_the_required_columns_gets_a_full_case():
    tmp = Path(tempfile.mkdtemp())
    try:
        pkg = package(tmp)
        entity, page = EntitySchema(pkg, "UsrOrder"), PageSchema(pkg, "UsrOrder_FormPage")
        elements = [{"code": "UsrName", "label": "Name", "type": "Text"}, {"code": "UsrEmail", "label": "Email", "type": "Email"},
                    {"code": "SaveButton", "label": "Save", "type": "Button"}]
        text, stops = page_case(page, entity, "UsrOrderForm", "Supervisor", {"elements": elements})
        lines = text.splitlines()
        assert stops == [] and "open UsrOrderForm" in lines and "click SaveButton" in lines
        assert any(l.startswith('set UsrName "UsrName') for l in lines) and any(l.startswith('set UsrEmail "test') for l in lines)
        assert any(l.startswith("check-record UsrOrder UsrName=UsrName") and l.endswith(" exists") for l in lines)
        assert any(l.startswith("delete-record UsrOrder UsrName=") for l in lines)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_command_line_reports_and_exits_one_on_a_stop():
    tmp = Path(tempfile.mkdtemp())
    try:
        out = tmp / "out"
        with contextlib.redirect_stdout(io.StringIO()) as printed:
            code = main(["cases-from-package", str(package(tmp)), "--out", str(out)])
        assert code == 1 and "stop UsrOrder_FormPage" in printed.getvalue() and (out / "UsrPkg" / "integration" / "UsrOrder.act").is_file()
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_command_line_passes_from_site_to_the_generator():
    args = ["cases-from-package", "UsrPkg", "--out", "out", "-e", "dev"]
    env = FakeEnv({})
    with patch("creatio_schemas.environment.open_environment", return_value=env) as open_env:
        for options in ([], ["--from-site"]):
            with patch("creatio_schemas.cases.cases_from_package", return_value=[]) as generate:
                with contextlib.redirect_stdout(io.StringIO()):
                    assert main(args + options) == 0
                generate.assert_called_once_with("UsrPkg", "out", env, "Supervisor", from_site=bool(options))
    assert open_env.call_count == 2
    open_env.assert_called_with("dev", None)


def test_the_root_layout_is_the_test_utilitys_own_root():
    tmp = Path(tempfile.mkdtemp())
    try:
        report = cases_from_package(package(tmp), tmp / "out", layout="root")
        assert "wrote Cases/UsrPkg/UsrOrder.act" in report and "wrote ProcessCases/UsrPkg/UsrProcess_0d4c445.act" in report
        assert "wrote Configuration/pages/UsrOrderForm.json" in report and "wrote Configuration/processes/UsrProcess_0d4c445.json" in report
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_the_coverage_report_counts_the_cases_per_schema_and_names_what_is_not_covered():
    tmp = Path(tempfile.mkdtemp())
    try:
        pkg, out = package(tmp), tmp / "out"
        cases_from_package(pkg, out)
        unit = out / "UsrPkg" / "unit"
        unit.mkdir()
        (unit / "UsrOrderStatusTests.cs").write_text("// a test", encoding="utf-8")  # counted by its file name
        (out / "UsrPkg" / "e2e" / "hand.act").write_text("# my case" + chr(10) + "# schema: UsrPkg, UsrOrder" + chr(10), encoding="utf-8")  # counted by its header
        (pkg / "Files" / "cs").mkdir(parents=True)
        (pkg / "Files" / "cs" / "UsrHelper.cs").write_text("class UsrHelper {}", encoding="utf-8")
        lines = coverage_report(pkg, out)
        assert "UsrOrder (object): unit 0 | integration 1 | e2e 1" in lines and "UsrOrderStatus (object): unit 1 | integration 1 | e2e 0" in lines
        assert "UsrPkg (object): unit 0 | integration 1 | e2e 1" in lines
        assert "UsrOrder_FormPage (page): unit 0 | integration 0 | e2e 1" in lines  # the generator's page case, even though it holds a stop
        assert "UsrProcess_0d4c445 (process): unit 0 | integration 1 | e2e 0" in lines
        assert [l for l in lines if l.startswith("not covered")] == ["not covered: UsrHelper (class)"] and lines[-1] == "covered 6 of 7"
        # the same through the command line: no file is written, the exit code is 0
        before = sorted(p for p in out.rglob("*"))
        with contextlib.redirect_stdout(io.StringIO()) as printed:
            code = main(["cases-from-package", str(pkg), "--out", str(out), "--report"])
        assert code == 0 and "covered 6 of 7" in printed.getvalue() and before == sorted(p for p in out.rglob("*"))
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_page_rule_addons_get_the_e2e_cases_of_their_pages():
    with tempfile.TemporaryDirectory() as folder:
        tmp = Path(folder)
        pkg, out = package(tmp), tmp / "out"
        page = "UsrOrder_FormPage"
        page_uid = PageSchema(pkg, page).descriptor.data["UId"]
        addons = {
            page + "BusinessRule": {},
            "UsrParentBusinessRule": {"Parent": {"Name": page}},
            "UsrUidBusinessRule": {"Parent": {"UId": page_uid}},
            "UsrTargetBusinessRule": {},
            "UsrOrderBusinessRule": {"Parent": {"Name": "UsrOrder"}},
            "UsrTests_FormPageBusinessRule": {},
            "UsrOrderAddon": {"Parent": {"Name": page}},
        }
        for name, fields in addons.items():
            schema = pkg / "Schemas" / name
            schema.mkdir()
            (schema / "descriptor.json").write_text(
                json.dumps({"Descriptor": {"ManagerName": "AddonSchemaManager", **fields}}), encoding="utf-8")
        (pkg / "Schemas" / "UsrTargetBusinessRule" / "properties.json").write_text(
            json.dumps({"Properties": {"TargetSchemaUId": page_uid.upper()}}), encoding="utf-8")
        tests = out / "UsrPkg"
        for tier in ("integration", "e2e"):
            (tests / tier).mkdir(parents=True)
        (tests / "integration" / "UsrOrder.act").write_text(f"# schema: {page}, UsrTests_FormPage\n", encoding="utf-8")
        (tests / "e2e" / "UsrOrder.act").write_text(f"# schema: {page}, UsrTargetBusinessRule\n", encoding="utf-8")

        lines = coverage_report(pkg, out)
        for name in (page + "BusinessRule", "UsrParentBusinessRule", "UsrUidBusinessRule", "UsrTargetBusinessRule"):
            assert f"{name} (Addon): unit 0 | integration 0 | e2e 1" in lines
            assert f"{name} credited with the cases of {page}" in lines
        assert "not covered: UsrTests_FormPageBusinessRule (Addon)" in lines
        assert not any("UsrTests_FormPageBusinessRule credited" in line for line in lines)
        assert not any(line.startswith(("UsrOrderBusinessRule ", "UsrOrderAddon ")) for line in lines)


def test_an_entity_event_listener_gets_the_integration_and_e2e_cases_of_its_object():
    tmp = Path(tempfile.mkdtemp())
    try:
        pkg, out = tmp / "UsrPkg", tmp / "out"
        (pkg / "Files" / "cs").mkdir(parents=True)
        (pkg / "Files" / "cs" / "UsrOrderEventListener.cs").write_text(
            '[EntityEventListener(SchemaName = "UsrOrder")]\npublic class UsrOrderEventListener : BaseEntityEventListener {}', encoding="utf-8")
        (pkg / "Files" / "cs" / "UsrOrderLabel.cs").write_text("public class UsrOrderLabel {}", encoding="utf-8")
        (out / "UsrPkg" / "integration").mkdir(parents=True)
        for k in range(4):
            (out / "UsrPkg" / "integration" / f"UsrOrder{k}.act").write_text("# schema: UsrOrder\n", encoding="utf-8")
        lines = coverage_report(pkg, out)
        assert "UsrOrderEventListener (class, listens to UsrOrder): unit 0 | integration 4 | e2e 0" in lines, lines
        assert "UsrOrderLabel (class): unit 0 | integration 0 | e2e 0" in lines
        assert [l for l in lines if l.startswith("not covered")] == ["not covered: UsrOrderLabel (class)"] and lines[-1] == "covered 1 of 2"
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_a_unit_test_file_counts_for_every_class_it_names_outside_obj_and_bin():
    tmp = Path(tempfile.mkdtemp())
    try:
        pkg, out = tmp / "UsrPkg", tmp / "out"
        (pkg / "Files" / "cs").mkdir(parents=True)
        for name in ("UsrOrderEventListener", "UsrOrderLabel"):
            (pkg / "Files" / "cs" / (name + ".cs")).write_text("class " + name + " {}", encoding="utf-8")
        unit = out / "UsrPkg" / "unit"
        (unit / "obj" / "Debug").mkdir(parents=True)
        (unit / "UsrOrderTests.cs").write_text("var l = new UsrOrderEventListener();", encoding="utf-8")
        (unit / "obj" / "Debug" / "Generated.cs").write_text("UsrOrderEventListener UsrOrderLabel", encoding="utf-8")
        lines = coverage_report(pkg, out)
        assert "UsrOrderEventListener (class): unit 1 | integration 0 | e2e 0" in lines
        assert "UsrOrderLabel (class): unit 0 | integration 0 | e2e 0" in lines
        assert [l for l in lines if l.startswith("not covered")] == ["not covered: UsrOrderLabel (class)"] and lines[-1] == "covered 1 of 2"
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_out_defaults_to_the_workspace_tests_folder_of_the_project():
    tmp = Path(tempfile.mkdtemp())
    try:
        (tmp / "project.json").write_text('{"package": {"workspace": "ws"}}', encoding="utf-8")
        assert tests_root(tmp / "project.json") == tmp.resolve() / "ws" / "tests"
        (tmp / "empty.json").write_text("{}", encoding="utf-8")
        try:
            tests_root(tmp / "empty.json")
        except ValueError as e:
            assert "package.workspace" in str(e)
        else:
            raise AssertionError("expected ValueError")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_an_object_with_a_rights_binding_gets_the_rights_case():
    from creatio_schemas.data.binding import DataBinding
    tmp = Path(tempfile.mkdtemp())
    try:
        pkg, out = package(tmp), tmp / "out"
        report = cases_from_package(pkg, out)
        assert not any("rights-" in l for l in report)  # no binding, no rights case
        uid = EntitySchema(pkg, "UsrOrder").uid
        DataBinding.create(pkg, "UsrOrderRights", "SysEntitySchemaOperationRight", ["Id"],
                           [{"SysAdminUnit": "5d2a1c3e-0000-4000-8000-0000000000a1", "SubjectSchemaUId": uid, "CanRead": "true", "Position": "0"}])
        report = cases_from_package(pkg, out)
        assert "wrote UsrPkg/integration/rights-UsrOrder.act" in report and not any("rights-UsrOrderStatus" in l for l in report)
        case = (out / "UsrPkg" / "integration" / "rights-UsrOrder.act").read_text(encoding="utf-8").splitlines()
        assert case[0].startswith(HEADER_START) and case[1] == "# schema: UsrOrder" and "# writes" in case
        refused = next(i for i, l in enumerate(case) if l.startswith("insert UsrOrder as R set ") and l.endswith('expect error "Insufficient permissions to add record in object"'))
        assert case[refused - 1] == "use UsrTest_NoRole" and case[refused + 1] == "use UsrTest_Role" and case[refused + 2].startswith("insert UsrOrder as R set ")
        assert case[refused + 3:] == ["check-record UsrOrder Id=$R exists", "delete UsrOrder $R"]
        env = FakeEnv({})
        with patch("creatio_schemas.cases.find_user", side_effect=[KeyError(), {"login": "UsrTest_Role"}]):
            report = cases_from_package(pkg, out, env)
        blocked = [line for line in report if "blocked:" in line]
        assert blocked == ["stop rights-UsrOrder: blocked: missing UsrTest_NoRole; use clio manage-user -e <env> --action create --user-login UsrTest_NoRole"]
        case = (out / "UsrPkg" / "integration" / "rights-UsrOrder.act").read_text(encoding="utf-8")
        assert "# stop: blocked: missing UsrTest_NoRole" in case and "\ninsert " not in case
    finally:
        shutil.rmtree(tmp, ignore_errors=True)



def test_live_case_updates_each_writable_own_column_across_layers():
    from creatio_schemas.entity.hierarchy import save_base
    from creatio_schemas.files import dump_json, write_text

    sys.path.insert(0, str(TOOLS / "env" / "tests"))
    from test_env_data import DONE, DRAFT, LiveRecordEnv

    with tempfile.TemporaryDirectory() as folder:
        root = Path(folder)
        packages = root / "packages"
        pkg, layer = packages / "UsrPkg", packages / "UsrPkg2"
        uid = "5d2a1c3e-0000-4000-8000-000000000001"
        for path, package_uid, depends in (
            (pkg, uid, []),
            (layer, "5d2a1c3e-0000-4000-8000-000000000002", [{"Name": pkg.name, "UId": uid}]),
        ):
            write_text(path / "descriptor.json", dump_json({"Descriptor": {
                "Name": path.name, "UId": package_uid, "DependsOn": depends}}), True)
        entity = EntitySchema.create(pkg, "UsrOrder", "UsrOrder")
        for name, kind in (("UsrName", "ShortText"), ("UsrNotes", "MediumText"),
                           ("UsrAmount", "Float2"), ("UsrDone", "Boolean"), ("UsrDue", "Date"),
                           ("UsrAt", "DateTime"), ("UsrComputed", "Integer"), ("UsrReadOnly", "Integer")):
            entity.add_column(name, kind)
        entity.add_column("UsrStatus", "Lookup", ref=uid)
        entity.save()
        save_base(layer, {"object": entity.name, "uid": entity.uid, "caption": entity.name, "schema": entity.effective})
        replacing = EntitySchema.create_replacing(layer, entity.name)
        replacing.add_column("UsrRating", "Integer")
        replacing.save()

        out = root / "out"
        assert cases_from_package(pkg, out, LiveRecordEnv(), from_site=True) == ["wrote UsrPkg/integration/UsrOrder.act"]
        lines = (out / "UsrPkg/integration/UsrOrder.act").read_text(encoding="utf-8").splitlines()
        assert "# skipped UsrReadOnly: read-only" in lines and "# skipped UsrComputed: computed" in lines
        assert "# UsrStatus: UsrTest_Status" in lines
        insert = next(line for line in lines if line.startswith("insert "))
        inserted = dict(pair.split("=", 1) for pair in insert.partition(" set ")[2].split(";"))
        assert inserted["UsrName"] == "UsrTest_UsrOrder" and inserted["UsrStatus"] == DRAFT
        assert inserted["UsrRating"] == "1"
        for i, line in enumerate(lines):
            if line.startswith("update "):
                key, value = line.partition(" set ")[2].split("=", 1)
                assert inserted.pop(key) != value
                assert lines[i + 1] == f"check-record UsrOrder Id=$R has {key} eq {value}"
        assert not inserted and f"update UsrOrder $R set UsrStatus={DONE}" in lines
        assert lines[-1] == "delete UsrOrder $R"
        report = cases_from_package(pkg, out, LiveRecordEnv(empty=True), from_site=True)
        assert report[0] == "stop UsrOrder: no record of UsrOrder on the site: fixture without --from-record"
        assert cases_from_package(pkg, out, from_site=True)[0] == "stop UsrOrder: live record: give an environment"


def test_live_case_stops_if_a_lookup_has_no_different_value():
    from creatio_schemas.cases import _second_value
    from creatio_schemas.files import DVT_OF

    env = FakeEnv({})
    with patch.object(env, "odata", return_value=[]) as odata:
        status = "5d2a1c3e-0000-4000-8000-000000000001"
        column = {"A2": "UsrStatus", "S2": DVT_OF["Lookup"]}
        try:
            _second_value(column, status, env, "UsrOrderStatus")
        except Stop as e:
            assert str(e) == "lookup UsrStatus: UsrOrderStatus has no second row - add one or edit"
        else:
            raise AssertionError("expected Stop")
        odata.assert_called_once_with("UsrOrderStatus", ["Id"], filter=f"Id ne {status}", top=1)


def test_smoke_case_opens_a_record_and_checks_tabs_and_unconditional_elements():
    uid = "5d2a1c3e-0000-4000-8000-000000000001"
    page = {"name": "UsrOrderForm", "elements": [
        {"code": "UsrName", "type": "Text"},
        {"code": "UsrHidden", "type": "Text", "conditional": True},
        {"code": "UsrTab", "type": "Tab"},
        {"code": "UsrNotes", "type": "Text", "parent": "UsrTab"},
        {"code": "UsrTabs", "type": "ToggleTab", "parent": "UsrTab", "panels": {"Notes": "UsrPanel"}},
        {"code": "UsrPanel", "type": "Text", "parent": "UsrTab"},
        {"code": "UsrDetail", "type": "Text", "parent": "UsrPanel"},
    ]}
    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder) / "UsrOrderForm.json"
        path.write_text(json.dumps(page), encoding="utf-8")
        env = FakeEnv({"UsrOrder": [{"Id": uid}]})
        assert smoke_case(path, env, "UsrOrder").splitlines()[1:] == [
            "use Supervisor", f"remember-record UsrOrder Id={uid} as $Record", "open UsrOrderForm for $Record",
            "check UsrName exists", "click UsrTab", "check UsrNotes exists", "check UsrTab exists",
            "check UsrTabs exists", 'set UsrTabs "Notes"', "check UsrDetail exists", "check UsrPanel exists",
        ]
        assert env.asked == ["UsrOrder"]
        assert smoke_case(path, FakeEnv({}), "UsrOrder").splitlines()[2] == "open UsrOrderForm"
        page["elements"][2]["parent"] = "UsrTab"
        path.write_text(json.dumps(page), encoding="utf-8")
        try:
            smoke_case(path, env, "UsrOrder")
        except ValueError as exc:
            assert "cyclic parent" in str(exc)
        else:
            raise AssertionError("expected a cyclic parent error")


def test_t24_finding_4_smoke_checks_visible_template_and_own_controls():
    name = "UsrOrder_FormPage"
    uid = "5d2a1c3e-0000-4000-8000-000000000001"
    hidden = {"AttachmentAddButton", "AttachmentRefreshButton", "CancelButton", "SaveButton"}
    env = FakeEnv({"UsrOrder": [{"Id": uid}]})
    with tempfile.TemporaryDirectory() as folder:
        root = Path(folder)
        pkg = root / "UsrPkg"
        shutil.copytree(PAGES, pkg)
        schema = PageSchema(pkg, name)
        schema.add_field("UsrShipDate")
        schema.save()
        path = root / "UsrOrderForm.json"
        for page in (schema.page_file()[0], folded_page_file(root, name)[0]):
            assert hidden <= {element["code"] for element in page["elements"]}
            path.write_text(json.dumps(page), encoding="utf-8")
            lines = smoke_case(path, env, "UsrOrder").splitlines()
            assert "open UsrOrderForm for $Record" in lines
            assert "check CloseButton exists" in lines
            assert "check UsrShipDate exists" in lines
            assert all(f"check {code} exists" not in lines for code in hidden)


def test_smoke_on_a_new_record_skips_close_and_attachments_but_keeps_save_and_cancel():
    page = {"name": "UsrSmokeItemForm", "elements": [
        {"code": code, "type": "Button"} for code in (
            "AttachmentAddButton", "AttachmentRefreshButton", "BackButton", "CancelButton", "CloseButton", "SaveButton", "SetRecordRightsButton")] + [
        {"code": "GeneralInfoTab", "type": "Tab"},
        {"code": "UsrNote", "type": "Text", "parent": "SideAreaProfileContainer"},
        {"code": "CardButtonToggleGroup", "type": "ToggleTab"}]}
    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder) / "UsrSmokeItemForm.json"
        path.write_text(json.dumps(page), encoding="utf-8")
        fresh = smoke_case(path, FakeEnv({}), "UsrSmokeItem").splitlines()
        opened = smoke_case(path, FakeEnv({"UsrSmokeItem": [{"Id": "5d2a1c3e-0000-4000-8000-000000000001"}]}), "UsrSmokeItem").splitlines()
    assert "open UsrSmokeItemForm" in fresh
    checked = {line.split()[1] for line in fresh if line.startswith("check ")}
    assert checked == {"BackButton", "CancelButton", "CardButtonToggleGroup", "GeneralInfoTab", "SaveButton", "SetRecordRightsButton", "UsrNote"}
    checked = {line.split()[1] for line in opened if line.startswith("check ")}
    assert checked == {"BackButton", "CardButtonToggleGroup", "CloseButton", "GeneralInfoTab", "SetRecordRightsButton", "UsrNote"}


def test_signal_fixture_and_run_count_line():
    uid = "5d2a1c3e-0000-4000-8000-000000000001"
    record = f"UsrOrder:{uid}"
    env = FakeEnv({})
    with patch("env.live_record.masked_record", return_value=({"UsrName": "UsrOrder", "UsrSkip": "1"}, {}, {}, {"UsrSkip": "read-only"})):
        assert signal_case(env, "UsrOrder", uid).splitlines()[1:] == [
            "# writes", "use Supervisor", f"insert UsrOrder as R keep set Id={uid};UsrName=UsrOrder",
            "check-record UsrOrder Id=$R exists",
        ]
    name = "UsrOrder_Process"
    with patch("creatio_schemas.cases.process_runs", side_effect=[{"runs": [{}, {}]}, {"runs": [{}]}, {"runs": [], "loggingOff": True}]) as runs:
        before, after = signal_runs(env, name, record), signal_runs(env, name, record)
        assert compare_signal_runs(name, before, after) == (f"signal {name}: 2 runs before, 1 after", False)
        assert compare_signal_runs(name, before, before) == (f"signal {name}: 2 runs before, 2 after", True)
        assert runs.call_args.kwargs["record"] == record and runs.call_args.kwargs["process"] == name
        try:
            signal_runs(env, name, record)
        except Stop as exc:
            assert str(exc) == f"signal {name}: process logging is off"
        else:
            raise AssertionError("expected a process logging stop")


def test_cases_from_package_with_rules_writes_rules_case_and_counts_addon_coverage():
    from creatio_schemas import RuleSchema, Workspace

    with tempfile.TemporaryDirectory() as folder:
        tmp = Path(folder)
        pkg, out = package(tmp), tmp / "out"
        page_name = "UsrOrder_FormPage"
        page = PageSchema(pkg, page_name)
        page.add_field("UsrName")
        page.add_field("UsrEmail")
        page.save()
        Workspace.forget(tmp)
        rs = RuleSchema.create(pkg, page_name)
        r = rs.add({"caption": "Email required when name filled", "when": "PDS.UsrName filled",
                    "actions": [{"type": "required", "items": ["UsrEmail"]}]})[0]
        rs.save()
        Workspace.forget(tmp)

        # Default (rules=False): no -rules.act written
        report_off = cases_from_package(pkg, out)
        assert not (out / "UsrPkg" / "e2e" / f"{page_name}-rules.act").exists()
        assert not any("-rules.act" in l for l in report_off)

        # rules=True: writes e2e/<Page>-rules.act only for pages that have a rules add-on
        report_on = cases_from_package(pkg, out, rules=True)
        assert f"wrote UsrPkg/e2e/{page_name}-rules.act" in report_on, report_on
        assert not (out / "UsrPkg" / "e2e" / "UsrPkg_FormPage-rules.act").exists()
        rules_act = (out / "UsrPkg" / "e2e" / f"{page_name}-rules.act").read_text(encoding="utf-8").splitlines()
        assert rules_act[0].startswith(HEADER_START)
        assert rules_act[1] == f"# schema: {page_name}BusinessRule"
        assert "open UsrOrderForm" in rules_act
        assert any(f"# rule {r['BR3']} ({r['UId']}, layer UsrPkg):" in l for l in rules_act)
        assert 'set UsrName "sample"' in rules_act and "clear UsrName" in rules_act
        assert "check UsrEmail is required" in rules_act and "check UsrEmail is not required" in rules_act

        # Removing the page case leaves only <Page>-rules.act: coverage_report still counts it for the add-on schema
        (out / "UsrPkg" / "e2e" / f"{page_name}.act").unlink()
        cov = coverage_report(pkg, out)
        assert f"{page_name}BusinessRule (Addon): unit 0 | integration 0 | e2e 1" in cov, cov
        assert f"not covered: {page_name}BusinessRule (Addon)" not in cov


if __name__ == "__main__":
    for name, fn in sorted(globals().items()):
        if name.startswith("test_"):
            fn()
            print("ok", name)
