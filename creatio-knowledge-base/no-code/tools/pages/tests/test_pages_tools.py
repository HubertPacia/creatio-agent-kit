"""
Checks for the page tools. Pure standard library:  python tests/test_pages_tools.py
(also collected by pytest). The fixtures are a Creatio 8.2.3 export of UsrPkg: UsrTests_FormPage
(saved by the designer: viewModelConfig form) and UsrOrder_FormPage (created by clio from a
template: viewModelConfigDiff form), with the objects they bind to.
"""

import contextlib
import io
import json
import re
import shutil
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent.parent))
sys.path.insert(0, str(HERE.parent))

from creatio_schemas.page import PageSchema  # noqa: E402
from pages import main  # noqa: E402

FIXTURES = HERE / "fixtures" / "UsrPkg"
FOLD = HERE / "fixtures" / "fold"
PAGES = ("UsrTests_FormPage", "UsrOrder_FormPage")


def read(path: Path) -> str:
    with open(path, encoding="utf-8", newline="") as fh:
        return fh.read()


def copy() -> Path:
    tmp = Path(tempfile.mkdtemp())
    shutil.copytree(FIXTURES, tmp / "UsrPkg")
    return tmp / "UsrPkg"


def test_validate_tolerates_an_attribute_that_is_a_list():
    page = PageSchema(FIXTURES, PAGES[0])
    page.attributes_w()["UsrListAttr"] = ["a", "b"]  # a designer may store a list under attributes (seen in a client page)
    page.validate()
    page.describe()


def test_round_trip_is_byte_identical():
    for name in PAGES:
        page = PageSchema(FIXTURES, name)
        page.describe()
        page.validate()
        for path, (text, bom) in page.files().items():
            assert read(path) == ("﻿" if bom else "") + text, f"{name}: {path.name} re-rendered differently"
        assert page.diff() == ""


def test_add_field_in_both_body_forms():
    for name, column, parent in (("UsrTests_FormPage", "UsrNumber", "SideAreaProfileContainer"),
                                 ("UsrOrder_FormPage", "UsrShipDate", "SideAreaProfileContainer")):
        pkg = copy()
        page = PageSchema(pkg, name)
        if page.has(column):
            page.remove(column)
        op = page.add_field(column, parent=parent)
        page.save()
        again = PageSchema(pkg, name)
        el = again.element(column)
        assert el["values"]["control"] == f"${column}"
        assert again.attributes[column] == {"modelConfig": {"path": f"PDS.{column}"}}
        assert el["values"]["layoutConfig"]["row"] == op["values"]["layoutConfig"]["row"]
        assert again.diff() == "", "a second render must be stable"
        assert again.validate() == []
    pkg = copy()
    page = PageSchema(pkg, "UsrOrder_FormPage")
    assert page.add_field("UsrShipDate")["values"]["pickerType"] == "date"
    assert page.add_field("UsrPickupTime")["values"]["pickerType"] == "time"
    assert page.add_field("UsrEmail")["values"]["type"] == "crt.EmailInput"
    assert page.add_field("UsrIsUrgent")["values"]["type"] == "crt.Checkbox"
    assert page.add_field("UsrStatus")["values"]["type"] == "crt.ComboBox"
    rows = [page.element(c)["values"]["layoutConfig"]["row"] for c in ("UsrShipDate", "UsrPickupTime", "UsrEmail")]
    assert rows == [1, 2, 3]
    body = page.render_body()
    assert '"UsrShipDate": {' in body and "viewModelConfigDiff" in body
    ops = json.loads(body.split("/**SCHEMA_VIEW_MODEL_CONFIG_DIFF*/")[1])
    assert ops[0]["path"] == ["attributes"] and "UsrEmail" in ops[0]["values"]


def test_add_grid_and_remove():
    pkg = copy()
    page = PageSchema(pkg, "UsrTests_FormPage")
    # the fixture's grid was written by hand (S11-T01); the tool must reproduce it
    hand = json.loads(json.dumps(page.element("UsrOrderList")))
    page.remove("UsrOrderList")
    op = page.add_grid("UsrOrderList", "UsrOrder", ["UsrName", "UsrQuantity"], literal_captions=True)
    for item in (hand, op):
        for c in item["values"]["columns"]:
            c.pop("id")
    hand["values"]["columns"][1]["width"] = 200  # the only hand-picked difference
    assert op == hand
    assert op["values"]["columns"][0]["caption"] == "Name"
    assert page.data_sources["UsrOrderListDS"]["config"]["entitySchemaName"] == "UsrOrder"
    assert page.attributes["UsrOrderList"]["isCollection"] is True
    page.save()
    again = PageSchema(pkg, "UsrTests_FormPage")
    assert again.has("UsrOrderList") and "UsrOrderListDS" in again.data_sources
    again.remove("UsrOrderList")
    assert not again.has("UsrOrderList") and "UsrOrderListDS" not in again.data_sources and "UsrOrderList" not in again.attributes
    again.save()
    assert PageSchema(pkg, "UsrTests_FormPage").diff() == ""


def test_unknown_column_and_duplicate_are_refused():
    page = PageSchema(copy(), "UsrTests_FormPage")
    for args in (("UsrNope",), ("UsrName",)):
        try:
            page.add_field(*args)
        except KeyError as e:
            assert args[0] in str(e)
        else:
            raise AssertionError(f"add_field{args} should fail")


def test_cli_dry_run_writes_nothing():
    import contextlib
    import io
    pkg = copy()
    before = read(pkg / "Schemas" / "UsrOrder_FormPage" / "UsrOrder_FormPage.js")
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        code = main(["add-field", str(pkg), "UsrOrder_FormPage", "UsrWeight", "--dry-run"])
    assert code == 0 and "crt.NumberInput" in out.getvalue() and "(dry run" in out.getvalue()
    assert read(pkg / "Schemas" / "UsrOrder_FormPage" / "UsrOrder_FormPage.js") == before
    with contextlib.redirect_stdout(out):
        assert main(["inspect", str(pkg), "UsrTests_FormPage"]) == 0
    assert "page of UsrPkg" in out.getvalue()


def test_handlers_survive_comments_with_apostrophes_and_braces():
    import re
    page = PageSchema(FIXTURES, "UsrOrder_FormPage")
    snippet = """[
            {
                request: "crt.HandleViewModelInitRequest",
                handler: async (request, next) => {
                    // the user's id isn't known yet { and this brace is text
                    /* a block comment with an apostrophe ' and a } brace */
                    await next?.handle(request);
                }
            },
            {
                request: "usr.SecondRequest",
                handler: async (request, next) => next?.handle(request)
            }
        ]"""
    page.body = re.sub(r"/\*\*SCHEMA_HANDLERS\*/.*?/\*\*SCHEMA_HANDLERS\*/", lambda m: f"/**SCHEMA_HANDLERS*/{snippet}/**SCHEMA_HANDLERS*/", page.body, flags=re.S)
    assert [name for name, _ in page.handlers()] == ["crt.HandleViewModelInitRequest", "usr.SecondRequest"]


def test_create_writes_what_clio_create_page_writes():
    import re
    pkg = copy()
    try:
        orig = PageSchema(pkg, "UsrOrder_FormPage")  # an empty form page made by clio from PageWithTabsFreedomTemplate
        new = PageSchema.create(pkg, "UsrOrderCopy_FormPage", "UsrOrder", "form", "Order form page")
        swap = lambda t: t.replace(orig.descriptor.data["UId"], new.descriptor.data["UId"]).replace("UsrOrder_FormPage", "UsrOrderCopy_FormPage")  # noqa: E731
        for a, b in (("UsrOrder_FormPage.js", "UsrOrderCopy_FormPage.js"), ("metadata.json", "metadata.json"), ("properties.json", "properties.json")):
            assert swap(read(pkg / "Schemas" / "UsrOrder_FormPage" / a)) == read(pkg / "Schemas" / "UsrOrderCopy_FormPage" / b), a
        undate = lambda t: re.sub(r"Date\(\d+\)", "Date(0)", t)  # noqa: E731
        assert undate(swap(orig.descriptor.text)) == undate(new.descriptor.text)
        for f in (pkg / "Resources" / "UsrOrder_FormPage.ClientUnit").glob("*.xml"):  # the caption in each of the package's 28 cultures
            assert read(f) == read(pkg / "Resources" / "UsrOrderCopy_FormPage.ClientUnit" / f.name), f.name
        listing = PageSchema.create(pkg, "UsrOrder_ListPage", "UsrOrder", "list", "Orders", ["en-US"])
        assert listing.entity == "UsrOrder" and listing.descriptor.data["Parent"]["Name"] == "ListPageV2Template" and listing.validate() == []
        assert listing.diff() == "" and list(listing.resources.cultures) == ["en-US"]
        for args, error in ((("UsrOrder_ListPage", "UsrOrder", "list"), FileExistsError), (("UsrX_Page", "UsrOrder", "card"), ValueError),
                            (("ia X", "UsrOrder", "form"), ValueError)):
            try:
                PageSchema.create(pkg, *args)
            except error:
                pass
            else:
                raise AssertionError(f"create{args} must raise {error.__name__}")
    finally:
        shutil.rmtree(pkg.parent, ignore_errors=True)


EXPECTED = HERE / "fixtures" / "expected"  # what the UI test utility's analyse wrote for the two pages after their push


def test_page_file_from_schema_equals_what_analyse_wrote():
    from creatio_schemas.page import compare_page_files
    data, notes = PageSchema(FIXTURES, "UsrTests_FormPage").page_file()
    assert json.dumps(data, indent=2, ensure_ascii=False) + "\n" == read(EXPECTED / "UsrTestsForm.json")  # byte for byte
    assert notes == ["not written (crt.Feed): Feed", "not written (crt.FileList): AttachmentList"]
    # the order page was analysed after the 17 fields and the grid were put on it with these tools
    pkg = copy()
    try:
        page = PageSchema(pkg, "UsrOrder_FormPage")
        expected = json.loads(read(EXPECTED / "UsrOrderForm.json"))
        assert all(line.startswith("only in the file: ") for line in compare_page_files(expected, page.page_file()[0]))
        for e in expected["elements"]:
            if e["code"] in page.workspace.columns("UsrOrder"):
                page.add_field(e["code"])
        page.add_grid("UsrOrdersGrid", "UsrOrder", ["UsrName", "UsrQuantity", "UsrAmount"])
        assert compare_page_files(expected, page.page_file()[0]) == []
    finally:
        shutil.rmtree(pkg.parent, ignore_errors=True)


def test_a_page_rule_marks_its_targets_conditional():
    from creatio_schemas import RuleSchema
    from creatio_schemas.page import compare_page_files
    plain = PageSchema(FIXTURES, "UsrTests_FormPage").page_file()[0]
    assert not any("conditional" in e for e in plain["elements"])  # no rule schema, no key
    pkg = copy()
    try:
        rules = RuleSchema.create(pkg, "UsrTests_FormPage")
        rules.add({"conditions": [{"left": "UsrIsActive", "op": "equal", "value": True}], "actions": [{"type": "hide", "items": ["UsrIsActive"]}]})
        rules.add({"conditions": [{"left": "UsrIsActive", "op": "empty"}], "actions": [{"type": "show", "items": ["UsrOrderList"]}, {"type": "required", "items": ["UsrIsActive"]}]})
        rules.save()
        page = PageSchema(pkg, "UsrTests_FormPage")
        assert page.rule_toggled() == {"UsrIsActive", "UsrOrderList"}  # `required` does not hide anything
        data = page.page_file()[0]
        assert sorted(e["code"] for e in data["elements"] if e.get("conditional")) == ["UsrIsActive", "UsrOrderList"]
        assert all(e.get("conditional") is True for e in data["elements"] if e["code"] in ("UsrIsActive", "UsrOrderList"))
        assert {k: v for k, v in data.items() if k != "elements"} == {k: v for k, v in plain.items() if k != "elements"}
        assert [e for e in data["elements"] if not e.get("conditional")] == [e for e in plain["elements"] if e["code"] not in ("UsrIsActive", "UsrOrderList")]
        assert compare_page_files(plain, data) == []  # --compare: `conditional` is not a difference
    finally:
        shutil.rmtree(pkg.parent, ignore_errors=True)


def test_page_file_labels_types_and_template_elements():
    page = PageSchema(FIXTURES, "UsrTests_FormPage")
    ops = page.view_config_diff
    by_name = {op.get("name"): op for op in ops}
    page.resources.set("LocalizableStrings.UsrName_caption.Value", "Order name", ["en-US"])
    by_name["UsrName"]["values"]["label"] = "#ResourceString(UsrName_caption)#"       # a page string
    by_name["UsrComment"]["values"]["label"] = "Plain text"                           # a literal
    by_name["UsrNumber"]["values"]["label"] = "$Resources.Strings.PDS_Nope_x1"         # nothing to resolve
    by_name["UsrDateTime"]["values"].pop("pickerType")                                # no picker type: the column's type
    by_name["UsrAccount"]["values"]["visible"] = False                                 # hidden by the page itself
    ops.append({"operation": "merge", "name": "GeneralInfoTab", "values": {"caption": "Main"}})
    ops.append({"operation": "remove", "name": "BackButton"})
    data, notes = page.page_file("Custom")
    got = {e["code"]: e for e in data["elements"]}
    assert data["name"] == "Custom" and got["UsrName"]["label"] == "Order name" and got["UsrComment"]["label"] == "Plain text"
    assert got["UsrNumber"]["label"] == "" and any("label unknown" in n and "UsrNumber" in n for n in notes)
    assert got["UsrDateTime"]["type"] == "DateTime" and "UsrAccount" not in got and any("hidden" in n and "UsrAccount" in n for n in notes)
    assert got["GeneralInfoTab"]["label"] == "Main" and "BackButton" not in got
    assert got["UsrNumber"]["type"] == "Integer" and got["UsrAmount"]["type"] == "Decimal" and got["UsrOrderList"]["columns"] == ["Name", "Quantity"]
    page.rule_toggled = lambda: {"UsrAccount"}  # a rule may show the control the page hides: the file lists what the page can show
    data, notes = page.page_file()
    shown = {e["code"]: e for e in data["elements"]}
    assert shown["UsrAccount"]["conditional"] is True and not any("UsrAccount" in n for n in notes)
    page.descriptor.set("Parent", {"UId": "00000000-0000-0000-0000-000000000001", "Name": "UsrUnknownTemplate"})
    data, notes = page.page_file()
    assert "CloseButton" not in {e["code"] for e in data["elements"]} and any("UsrUnknownTemplate" in n for n in notes)
    page.descriptor.set("Parent", {"UId": "ecdcc8ff-272c-4957-9381-7d74ce17e140", "Name": "BaseMiniPageTemplate"})  # S45-T09: a pre-configured page
    data, notes = page.page_file()
    assert {"SaveButton", "CancelButton"} <= {e["code"] for e in data["elements"]} and not any("not known" in n for n in notes)


def test_from_schema_lists_the_form_templates_save_and_cancel_buttons():
    from creatio_schemas.page import compare_page_files
    data, _ = PageSchema(FIXTURES, "UsrOrder_FormPage").page_file()
    got = {e["code"]: e for e in data["elements"]}
    assert got["SaveButton"] == {"code": "SaveButton", "label": "Save", "type": "Button", "pinned": True, "isSave": True}
    assert got["CancelButton"]["label"] == "Cancel" and got["CancelButton"]["pinned"] is True
    with_buttons = {"elements": [got["SaveButton"], got["CancelButton"]]}
    assert [l for l in compare_page_files(with_buttons, data) if "Button" in l and "only in the file" in l] == []
    assert any("only in the file: SaveButton" in l for l in compare_page_files(with_buttons, {"elements": []}))


def test_from_schema_command():
    import contextlib
    import io
    pkg = copy()
    try:
        out_file = pkg.parent / "UsrTestsForm.json"
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            assert main(["from-schema", str(pkg), "UsrTests_FormPage", "--out", str(out_file)]) == 0
            assert main(["from-schema", str(pkg), "UsrTests_FormPage", "--compare", str(EXPECTED / "UsrTestsForm.json")]) == 0
            assert main(["from-schema", str(pkg), "UsrOrder_FormPage", "--compare", str(EXPECTED / "UsrOrderForm.json")]) == 1
            assert main(["from-schema", str(pkg), "UsrTests_FormPage", "--name", "X"]) == 0
        text = out.getvalue()
        assert read(out_file) == read(EXPECTED / "UsrTestsForm.json") and "wrote " in text and "# not written (crt.Feed): Feed" in text
        assert "no difference from" in text and "only in the file: UsrAmount (Decimal)" in text and '"name": "X"' in text
    finally:
        shutil.rmtree(pkg.parent, ignore_errors=True)


def test_from_schema_reads_the_labels_in_the_primary_culture_of_the_package():
    import contextlib
    import io
    pkg = copy()
    try:
        page = PageSchema(pkg, "UsrTests_FormPage")
        by_name = {op.get("name"): op for op in page.view_config_diff}
        by_name["UsrName"]["values"]["label"] = "#ResourceString(UsrName_caption)#"
        page.resources.set("LocalizableStrings.UsrName_caption.Value", "Order name", ["en-US"])
        page.resources.set("LocalizableStrings.UsrName_caption.Value", "Nazva zamovlennia", ["uk-UA"])
        for i in range(80):  # uk-UA holds the most keys of the package: its primary culture
            page.resources.set(f"LocalizableStrings.Filler{i}.Value", "x", ["uk-UA"])
        page.save()
        out_file = pkg.parent / "form.json"
        with contextlib.redirect_stdout(io.StringIO()):
            assert main(["from-schema", str(pkg), "UsrTests_FormPage", "--out", str(out_file)]) == 0
        assert {e["code"]: e["label"] for e in json.loads(read(out_file))["elements"]}["UsrName"] == "Nazva zamovlennia"
        with contextlib.redirect_stdout(io.StringIO()):
            assert main(["from-schema", str(pkg), "UsrTests_FormPage", "--out", str(out_file), "--culture", "en-US"]) == 0
        assert {e["code"]: e["label"] for e in json.loads(read(out_file))["elements"]}["UsrName"] == "Order name"
    finally:
        shutil.rmtree(pkg.parent, ignore_errors=True)


def _audit(pkg, page, *extra):
    import contextlib
    import io

    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        rc = main(["audit", str(pkg), page, *extra])
    return rc, buf.getvalue().splitlines()


def test_audit_prints_the_findings_over_a_threshold_and_exits_1():
    pkg = copy()
    try:
        page = PageSchema(pkg, "UsrOrder_FormPage")
        page.view_config_diff.append({"operation": "insert", "name": "UsrBigTab", "parentName": "Tabs", "propertyName": "tabs",
                                      "values": {"type": "crt.TabContainer"}})
        for i in range(90):
            page.view_config_diff.append({"operation": "insert", "name": f"UsrF{i}", "parentName": "UsrBigTab", "propertyName": "items",
                                          "values": {"type": "crt.Input"}})
        page.view_config_diff.append({"operation": "insert", "name": "UsrLines", "parentName": "UsrBigTab", "propertyName": "items",
                                      "values": {"type": "crt.DataGrid", "items": "$UsrLines"}})
        page.attributes_w()["UsrLines"] = {"isCollection": True, "modelConfig": {"path": "UsrLinesDS"}}
        page.data_sources_w()["UsrLinesDS"] = {"type": "crt.EntityDataSource", "scope": "viewElement", "config": {"entitySchemaName": "UsrLine"}}
        page.attributes_w()["UsrDeep"] = {"modelConfig": {"path": "PDS.Account.Owner.Contact.Name"}}
        page.save()
        rc, lines = _audit(pkg, "UsrOrder_FormPage")
        assert rc == 1
        assert "elements 91 on tab UsrBigTab" in lines
        assert "grid UsrLines (UsrLine): no master filter" in " ".join(lines) and "dependencies" in " ".join(lines)
        assert "attribute UsrDeep: path PDS.Account.Owner.Contact.Name (3 joins)" in lines
        assert "attributes through 2+ joins: 1" in lines
        assert lines[-1] == "UsrOrder_FormPage: 4 finding(s)"
        page = PageSchema(pkg, "UsrOrder_FormPage")  # a filter on the collection attribute clears the grid line
        page.attributes_w()["UsrLines"]["modelConfig"]["filterAttributes"] = [{"loadOnChange": True, "name": "UsrLinesDS_Filter"}]
        page.save()
        assert "no master filter" not in " ".join(_audit(pkg, "UsrOrder_FormPage")[1])
    finally:
        shutil.rmtree(pkg.parent, ignore_errors=True)


def test_add_grid_master_filter_button_and_resource_captions():
    pkg = copy()
    try:
        page = PageSchema(pkg, "UsrOrder_FormPage")
        page.add_grid("UsrLines", "UsrOrder", ["UsrName", "UsrQuantity"], master="UsrManager", add_button=True)
        page.save()
        page = PageSchema(pkg, "UsrOrder_FormPage")
        assert page.dependencies == {"UsrLinesDS": [{"attributePath": "UsrManager", "relationPath": "PDS.Id"}]}
        assert "no master filter" not in " ".join(_audit(pkg, "UsrOrder_FormPage")[1])
        btn, grid = page.element("UsrLinesAddButton")["values"], page.element("UsrLines")
        assert btn["clicked"] == {"request": "crt.CreateRecordRequest", "params": {
            "entityName": "UsrOrder", "entityPageName": "UsrOrder_FormPage",
            "defaultValues": [{"attributeName": "UsrManager", "value": "$Id"}]}}
        assert btn["icon"] == "add-button-icon" and btn["clickMode"] == "default"
        assert btn["layoutConfig"]["row"] + 1 == grid["values"]["layoutConfig"]["row"]
        ops = page.view_config_diff
        assert ops.index(page.element("UsrLinesAddButton")) < ops.index(grid)
        cols = grid["values"]["columns"]
        assert cols[0]["caption"] == "#ResourceString(UsrLinesDS_UsrName)#"
        assert page.resources.get("LocalizableStrings.UsrLinesDS_UsrName.Value", "en-US") == "Name"
        assert "UsrLinesDS_UsrName" in page.own_string_keys() and "UsrLinesAddButton_Caption" in page.own_string_keys()
        assert not page.validate() or not [p for p in page.validate() if "ResourceString" in p]
        lit = PageSchema(pkg, "UsrTests_FormPage")
        lit.add_grid("UsrLit", "UsrOrder", ["UsrName"], literal_captions=True)
        assert lit.element("UsrLit")["values"]["columns"][0]["caption"] == "Name" and not lit.dependencies
        try:
            page.add_grid("UsrBad", "UsrOrder", ["UsrName"], master="UsrNope")
            raise AssertionError("an unknown master column must be refused")
        except KeyError as e:
            assert "UsrNope" in str(e)
    finally:
        shutil.rmtree(pkg.parent, ignore_errors=True)


def test_add_grid_command_warns_without_master_and_set_value_writes_json_types():
    import contextlib
    import io
    pkg = copy()
    try:
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            assert main(["add-grid", str(pkg), "UsrOrder_FormPage", "UsrLines", "--entity", "UsrOrder", "--columns", "UsrName"]) == 0
        assert "warning: no --master: the grid lists every row of UsrOrder" in out.getvalue()
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            assert main(["add-grid", str(pkg), "UsrOrder_FormPage", "UsrLines2", "--entity", "UsrOrder", "--columns", "UsrName",
                         "--master", "UsrManager", "--add-button", "--page", "UsrOther_FormPage"]) == 0
        assert "warning" not in out.getvalue()
        page = PageSchema(pkg, "UsrOrder_FormPage")
        assert page.element("UsrLines2AddButton")["values"]["clicked"]["params"]["entityPageName"] == "UsrOther_FormPage"
        for value, expected in (("true", True), ("false", False), ("42", 42), ("Caption", "Caption")):
            page.set_value("UsrLines", "probe", value)
            got = page.element("UsrLines")["values"]["probe"]
            assert got == expected and type(got) is type(expected), value
    finally:
        shutil.rmtree(pkg.parent, ignore_errors=True)


def test_audit_of_a_clean_page_prints_the_last_line_and_exits_0():
    rc, lines = _audit(FIXTURES, "UsrOrder_FormPage")
    assert rc == 0 and lines == ["UsrOrder_FormPage: 0 finding(s)"]
    rc, lines = _audit(FIXTURES, "UsrOrder_FormPage", "--all")
    assert rc == 0 and "comboboxes 0" in lines and lines[-1].endswith("count(s)")


def test_a_resource_string_value_gets_its_metadata_entry_and_its_string():
    from creatio_schemas.describe.queries import answer

    pkg = copy()
    try:
        page = PageSchema(pkg, "UsrOrder_FormPage")
        page.add_field("UsrName")
        page.set_value("UsrName", "label", "#ResourceString(UsrLinkCaption)#", "Open order")
        page.save()
        meta = read(pkg / "Schemas" / "UsrOrder_FormPage" / "metadata.json")
        nl = "\r\n" if "\r\n" in meta else "\n"
        entry = json.loads(meta.split("+ MetaData.Schema.B2 ", 1)[1].split(nl + "}", 1)[0] + nl + "}")
        schema_uid = meta.split('MetaData.Schema.UId "', 1)[1].split('"', 1)[0]
        assert entry["A2"] == "UsrLinkCaption" and entry["A3"] == entry["A4"] == schema_uid
        order = json.loads(meta.split("~ MetaData.Schema.B2 ", 1)[1].split(nl, 1)[0])
        assert order[0] == entry["UId"] and len(order) == len(set(order)) and len(order) > 1
        res = PageSchema(pkg, "UsrOrder_FormPage")
        assert res.resources.get("LocalizableStrings.UsrLinkCaption.Value", "en-US") == "Open order"
        assert not [p for p in res.validate() if "ResourceString" in p]
        assert "LocalizableStrings.UsrLinkCaption.Value" in answer(res, "resources", None, {"limit": "0"})
        # the same key again changes nothing; a new key without text is refused
        res.set_value("UsrName", "caption", "#ResourceString(UsrLinkCaption)#")
        assert res._metadata.count("UsrLinkCaption") == 1
        try:
            res.set_value("UsrName", "caption", "#ResourceString(UsrOther)#")
            raise AssertionError("a new string without text must be refused")
        except ValueError as e:
            assert "give one" in str(e)
        # a key named in the body with no B2 entry is an error of validate
        res = PageSchema(pkg, "UsrOrder_FormPage")
        res.body += "\n// label: #ResourceString(UsrDangling)#"
        assert not [p for p in res.validate() if "UsrDangling" in p]  # neither half: the platform's or the parent's string, not judged
        res.resources.set("LocalizableStrings.UsrDangling.Value", "x", ["en-US"])  # a string without its B2 entry
        assert any("UsrDangling" in p and "B2" in p for p in res.validate())
        res._metadata = res._metadata.replace("UsrLinkCaption", "UsrOnlyEntry")  # an entry without its string
        res.body += " #ResourceString(UsrOnlyEntry)#"
        assert any("UsrOnlyEntry" in p and "no LocalizableStrings" in p for p in res.validate())
    finally:
        shutil.rmtree(pkg.parent, ignore_errors=True)


def test_validate_exits_1_on_a_javascript_syntax_error():
    import contextlib
    import io
    if not shutil.which("node"):
        return
    pkg = copy()
    try:
        body = pkg / "Schemas" / "UsrTests_FormPage" / "UsrTests_FormPage.js"
        body.write_bytes(body.read_bytes() + b"\nvar = ;\n")
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            assert main(["validate", str(pkg), "UsrTests_FormPage"]) == 1
        assert "js syntax: ERROR" in out.getvalue(), out.getvalue()
    finally:
        shutil.rmtree(pkg.parent, ignore_errors=True)


def test_new_makes_a_page_for_an_existing_object_and_refuses_an_existing_one():
    import contextlib
    import io
    pkg = copy()
    try:
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out):
            assert main(["new", str(pkg), "UsrOrderNew_FormPage", "--entity", "UsrOrder", "--fields", "UsrName,UsrAmount", "--dry-run"]) == 0
        assert "(dry run" in out.getvalue() and not (pkg / "Schemas" / "UsrOrderNew_FormPage").exists()
        with contextlib.redirect_stdout(out):
            assert main(["new", str(pkg), "UsrOrderNew_FormPage", "--entity", "UsrOrder", "--fields", "UsrName,UsrAmount"]) == 0
            assert main(["validate", str(pkg), "UsrOrderNew_FormPage"]) == 0
        page = PageSchema(pkg, "UsrOrderNew_FormPage")
        assert page.validate() == [] and page.entity == "UsrOrder"
        assert [n for n in ("UsrName", "UsrAmount") if page.has(n)] == ["UsrName", "UsrAmount"]
        assert {"UsrName", "UsrAmount"} <= {a.get("modelConfig", {}).get("path", "").split(".")[-1] for a in page.attributes.values()}
        assert page.resources.get("Caption") == "Order form"  # the object's caption + " form"
        before = read(pkg / "Schemas" / "UsrOrderNew_FormPage" / "UsrOrderNew_FormPage.js")
        with contextlib.redirect_stderr(err):
            assert main(["new", str(pkg), "UsrOrderNew_FormPage", "--entity", "UsrOrder"]) == 2
        assert "error: UsrOrderNew_FormPage exists" in err.getvalue()
        assert read(pkg / "Schemas" / "UsrOrderNew_FormPage" / "UsrOrderNew_FormPage.js") == before
        with contextlib.redirect_stdout(out):  # no --fields: every own column
            assert main(["new", str(pkg), "UsrOrderAll_FormPage", "--entity", "UsrOrder"]) == 0
        assert PageSchema(pkg, "UsrOrderAll_FormPage").has("UsrWeight")
    finally:
        shutil.rmtree(pkg.parent, ignore_errors=True)


def test_new_mini_page_is_a_pre_configured_page_with_one_label():
    # S47-T02: what the bed's hand-written pre-configured page carries (parent BaseMiniPageTemplate, Group MiniPage, one label)
    import contextlib
    import io
    pkg = copy()
    try:
        with contextlib.redirect_stdout(io.StringIO()):
            assert main(["new", str(pkg), "UsrApprove_MiniPage", "--template", "mini", "--caption", 'Approve the "order"']) == 0
        sdir = pkg / "Schemas" / "UsrApprove_MiniPage"
        desc = json.loads(read(sdir / "descriptor.json").lstrip("﻿"))["Descriptor"]
        assert desc["Parent"] == {"UId": "ecdcc8ff-272c-4957-9381-7d74ce17e140", "Name": "BaseMiniPageTemplate"}
        assert json.loads(read(sdir / "properties.json").lstrip("﻿"))["Properties"]["Group"] == "MiniPage"
        assert '= MetaData.Schema.HD1 "ecdcc8ff-272c-4957-9381-7d74ce17e140"' in read(sdir / "metadata.json")
        page = PageSchema(pkg, "UsrApprove_MiniPage")
        assert page.validate() == [] and page.resources.get("Caption") == 'Approve the "order"'
        label = page.sections["SCHEMA_VIEW_CONFIG_DIFF"].value[0]
        assert (label["name"], label["values"]["type"], label["values"]["caption"], label["parentName"]) == \
            ("Label", "crt.Label", 'Approve the "order"', "MainContainer")
        codes = {e["code"] for e in page.page_file()[0]["elements"]}
        assert {"SaveButton", "CancelButton", "CloseButton"} <= codes  # the template's buttons a page task completes on
        with contextlib.redirect_stderr(io.StringIO()):
            assert main(["new", str(pkg), "UsrOther_MiniPage", "--template", "mini", "--entity", "UsrOrder"]) == 2
            assert main(["new", str(pkg), "UsrOther_FormPage"]) == 2  # a form page still needs its object
    finally:
        shutil.rmtree(pkg.parent, ignore_errors=True)


# -- S48-T07: replace, add-grid --panel / --before, grid-caption, dotted set-value ------------------------------------ #

def _two_packages() -> tuple[Path, Path]:
    """UsrPkg (the fixture) and an empty UsrRepl beside it in one workspace."""
    pkg = copy()
    repl = pkg.parent / "UsrRepl"
    repl.mkdir()
    desc = read(pkg / "descriptor.json").replace("90ae4ed1-55f1-40c8-b1c1-c22f5beea180", "11111111-2222-4333-8444-555555555555")
    (repl / "descriptor.json").write_text(desc.replace('"UsrPkg"', '"UsrRepl"'), encoding="utf-8")
    return pkg, repl


def test_t24_finding_9_add_field_inherits_the_replaced_page_model():
    pkg, repl = _two_packages()
    name = "UsrTests_FormPage"
    try:
        with contextlib.redirect_stdout(io.StringIO()):
            assert main(["replace", str(repl), name]) == 0
            page = PageSchema(repl, name)
            assert page.section("SCHEMA_MODEL_CONFIG_DIFF").value == []
            assert page.entity == PageSchema(pkg, name).entity
            assert main(["add-field", str(repl), name, "UsrNumber"]) == 0
        assert PageSchema(repl, name).attributes["UsrNumber"] == {"modelConfig": {"path": "PDS.UsrNumber"}}
    finally:
        shutil.rmtree(pkg.parent)


class FakeSite:
    """The SQL answers of a site holding `bodies` ({package: body}) of one page and its base row `uid`."""

    def __init__(self, uid: str, bodies: dict[str, str]):
        self.uid, self.bodies, self.calls = uid, bodies, []

    def sql(self, query: str) -> list[dict]:
        import base64
        import hashlib
        self.calls.append(query)
        if "generate_series" in query:
            body = self.bodies[re.search(r'"Id" = \'([^\']+)\'', query).group(1)].encode("utf-8")
            return [{"i": "0", "b64": base64.b64encode(body).decode(), "md5": hashlib.md5(body).hexdigest()}]
        if "octet_length" in query:
            return [{"id": pkg, "package": pkg, "manager": "ClientUnitSchemaManager", "modifiedOn": "", "size": "1", "md5": ""} for pkg in self.bodies]
        return [{"uid": self.uid}] if self.uid else []


def test_replace_writes_a_replacing_copy_with_the_base_uid_from_the_workspace_the_catalog_or_the_site():
    from creatio_schemas.page import catalog
    pkg, repl = _two_packages()
    try:
        base_uid = json.loads(read(pkg / "Schemas" / "UsrOrder_FormPage" / "descriptor.json").lstrip("﻿"))["Descriptor"]["UId"]
        with __import__("contextlib").redirect_stdout(__import__("io").StringIO()):
            assert main(["replace", str(repl), "UsrOrder_FormPage", "--cultures", "en-US,uk-UA"]) == 0
        sdir = repl / "Schemas" / "UsrOrder_FormPage"
        desc = json.loads(read(sdir / "descriptor.json").lstrip("﻿"))["Descriptor"]
        assert desc["Parent"] == {"UId": base_uid, "Name": "UsrOrder_FormPage"} and desc["ExtendParent"] is True
        meta = read(sdir / "metadata.json")
        assert f'= MetaData.Schema.HD1 "{base_uid}"' in meta and '= MetaData.Schema.B6 "11111111-2222-4333-8444-555555555555"' in meta
        assert "+ MetaData.Schema.B7 true" in meta
        props = json.loads(read(sdir / "properties.json").lstrip("﻿"))["Properties"]
        assert (props["Group"], props["SchemaType"]) == ("Page", "AngularSchema")
        assert sorted(p.name for p in (repl / "Resources" / "UsrOrder_FormPage.ClientUnit").iterdir()) == ["resource.en-US.xml", "resource.uk-UA.xml"]
        page = PageSchema(repl, "UsrOrder_FormPage")
        assert page.replacing == "UsrOrder_FormPage" and page.validate() == []
        assert set(page.sections) == {"SCHEMA_VIEW_CONFIG_DIFF", "SCHEMA_VIEW_MODEL_CONFIG_DIFF", "SCHEMA_MODEL_CONFIG_DIFF"}
        assert "a replacing copy of UsrOrder_FormPage" in page.describe()
        rc, lines = _audit(repl, "UsrOrder_FormPage")
        assert rc == 0 and "# a replacing copy of UsrOrder_FormPage: the counts cover this layer only" in lines
        # a string on the replacing copy: no `~ B2` order line, the entry goes in before B6 as the designer writes it
        page.add_grid("UsrLines", "UsrOrder", ["UsrName"], master="UsrManager")
        page.save()
        meta = read(sdir / "metadata.json")
        assert meta.index("+ MetaData.Schema.B2 ") < meta.index("= MetaData.Schema.B6") and "~ MetaData.Schema.B2" not in meta
        assert PageSchema(repl, "UsrOrder_FormPage").validate() == []
        # the catalog, then the site; neither: refused
        catalog.BASE_PAGES["UsrAbcBase_FormPage"] = "aaaaaaaa-0000-4000-8000-000000000001"
        try:
            assert PageSchema.create_replacing(repl, "UsrAbcBase_FormPage").descriptor.data["Parent"]["UId"] == "aaaaaaaa-0000-4000-8000-000000000001"
        finally:
            catalog.BASE_PAGES.pop("UsrAbcBase_FormPage")
        site = FakeSite("bbbbbbbb-0000-4000-8000-000000000002", {})
        assert PageSchema.create_replacing(repl, "UsrSite_FormPage", env=site).descriptor.data["Parent"]["UId"] == site.uid
        assert "'UsrSite_FormPage'" in site.calls[0] and '"ExtendParent" = false' in site.calls[0]
        for env, said in ((None, "--env"), (FakeSite("", {}), "not a client schema")):
            try:
                PageSchema.create_replacing(repl, "UsrNowhere_FormPage", env=env)
                raise AssertionError("an unknown page must be refused")
            except ValueError as e:
                assert said in str(e)
        try:
            PageSchema.create_replacing(repl, "UsrOrder_FormPage")
            raise AssertionError("an existing copy must be refused")
        except FileExistsError:
            pass
    finally:
        shutil.rmtree(pkg.parent, ignore_errors=True)


DESIGNER_OPS = """[
\t\t\t{
\t\t\t\t"operation": "insert",
\t\t\t\t"name": "UsrNotesPanel",
\t\t\t\t"values": { "type": "crt.ExpansionPanel", "items": [], "tools": [] },
\t\t\t\t"parentName": "GeneralInfoTab",
\t\t\t\t"propertyName": "items",
\t\t\t\t"index": 1
\t\t\t},
\t\t\t// a commented-out block the designer keeps
\t\t\t{ "operation": "merge", "name": "CloseButton", "values": { "size": "large" } }
\t\t]"""
DESIGNER_ATTRS = """[
\t\t\t{ "operation": "merge", "path": [ "attributes" ], "values": { "UsrName": { "modelConfig": { "path": "PDS.UsrName" } } } }
\t\t]"""


def _designer_page(pkg: Path) -> Path:
    """UsrOrder_FormPage with compact ops in its sections, the way an editor or the designer may leave them (not json.dumps' layout)."""
    path = pkg / "Schemas" / "UsrOrder_FormPage" / "UsrOrder_FormPage.js"
    body = read(path).replace("/**SCHEMA_VIEW_CONFIG_DIFF*/[]", f"/**SCHEMA_VIEW_CONFIG_DIFF*/{DESIGNER_OPS}")
    body = body.replace("/**SCHEMA_VIEW_MODEL_CONFIG_DIFF*/[]", f"/**SCHEMA_VIEW_MODEL_CONFIG_DIFF*/{DESIGNER_ATTRS}")
    with open(path, "w", encoding="utf-8", newline="") as fh:
        fh.write(body)
    return path


def test_add_grid_panel_is_the_designers_detail_and_keeps_every_other_byte():
    import difflib
    pkg = copy()
    try:
        path = _designer_page(pkg)
        before = read(path)
        page = PageSchema(pkg, "UsrOrder_FormPage")
        page.add_grid("UsrLinesList", "UsrOrder", ["UsrName", "UsrStatus"], master="UsrManager", panel="Lines", before="UsrNotesPanel", add_button=True,
                      editable=True)
        page.save()
        after = read(path)
        ops = difflib.SequenceMatcher(None, before, after, autojunk=False).get_opcodes()
        assert {op[0] for op in ops} == {"equal", "insert"}, [op for op in ops if op[0] not in ("equal", "insert")]
        page = PageSchema(pkg, "UsrOrder_FormPage")
        panel = page.element("UsrLinesExpansionPanel")
        assert (panel["parentName"], panel["index"], panel["values"]["type"]) == ("GeneralInfoTab", 1, "crt.ExpansionPanel")
        assert panel["values"]["title"] == "#ResourceString(UsrLinesExpansionPanel_title)#"
        assert page.resources.get("LocalizableStrings.UsrLinesExpansionPanel_title.Value", "en-US") == "Lines"
        assert page.element("UsrLinesToolsContainer")["propertyName"] == "tools"
        add, refresh = page.element("UsrLinesAddButton")["values"], page.element("UsrLinesRefreshButton")["values"]
        assert add["clicked"] == {"request": "crt.CreateRecordRequest", "params": {"entityName": "UsrOrder",
                                                                                    "defaultValues": [{"attributeName": "UsrManager", "value": "$Id"}]}}
        assert refresh["clicked"]["params"] == {"config": {"loadType": "reload"}, "dataSourceName": "UsrLinesListDS"}
        grid = page.element("UsrLinesList")
        assert (grid["parentName"], grid["index"]) == ("UsrLinesListContainer", 0)
        assert grid["values"]["features"] == {"editable": {"enable": True, "itemsCreation": False}}
        status = grid["values"]["columns"][1]
        assert status["path"] == "UsrStatus" and status["referenceSchemaName"] == "UsrOrderStatus"
        assert page.dependencies["UsrLinesListDS"] == [{"attributePath": "UsrManager", "relationPath": "PDS.Id"}]
        assert page.attributes["UsrName"] == {"modelConfig": {"path": "PDS.UsrName"}}  # the body's merge op untouched, still read
        assert not [p for p in page.validate() if "ResourceString" in p]
        # without the add button (the CLI: --no-add-button): the tools row has the refresh button only
        page.add_grid("UsrMoreList", "UsrOrder", ["UsrName"], panel="More")
        assert not page.has("UsrMoreAddButton") and page.element("UsrMoreRefreshButton")["index"] == 0
    finally:
        shutil.rmtree(pkg.parent, ignore_errors=True)


def test_add_grid_before_an_element_of_the_replaced_page_reads_the_workspace_or_the_site():
    pkg, repl = _two_packages()
    try:
        _designer_page(pkg)
        PageSchema.create_replacing(repl, "UsrOrder_FormPage")
        page = PageSchema(repl, "UsrOrder_FormPage")
        assert page._place_of("UsrNotesPanel") == ("GeneralInfoTab", 1)  # the base copy in the workspace
        shutil.rmtree(pkg / "Schemas" / "UsrOrder_FormPage")
        page = PageSchema(repl, "UsrOrder_FormPage")
        try:
            page._place_of("UsrNotesPanel")
            raise AssertionError("no copy and no env must be refused")
        except KeyError as e:
            assert "--env" in str(e)
        base = "define(...) /**SCHEMA_VIEW_CONFIG_DIFF*/" + DESIGNER_OPS + "/**SCHEMA_VIEW_CONFIG_DIFF*/"
        site = FakeSite("", {"CrtBase": base, "UsrRepl": "/**SCHEMA_VIEW_CONFIG_DIFF*/[]/**SCHEMA_VIEW_CONFIG_DIFF*/"})
        assert page._place_of("UsrNotesPanel", site) == ("GeneralInfoTab", 1)
        moved = base.replace('"index": 1', '"index": 4')
        try:
            page._place_of("UsrNotesPanel", FakeSite("", {"CrtBase": base, "CrtOther": moved}))
            raise AssertionError("two places must be refused")
        except KeyError as e:
            assert "several places" in str(e) and "CrtOther: GeneralInfoTab[4]" in str(e)
    finally:
        shutil.rmtree(pkg.parent, ignore_errors=True)


def test_grid_caption_writes_the_resource_string_in_each_culture():
    import contextlib
    import io
    pkg = copy()
    try:
        page = PageSchema(pkg, "UsrOrder_FormPage")
        page.add_grid("UsrLines", "UsrOrder", ["UsrName"], literal_captions=True)
        page.save()
        with contextlib.redirect_stdout(io.StringIO()) as out:
            assert main(["grid-caption", str(pkg), "UsrOrder_FormPage", "UsrLines", "UsrName", "en-US=Line name", "uk-UA=Line"]) == 0
        assert "#ResourceString(UsrLinesDS_UsrName)#" in out.getvalue()
        page = PageSchema(pkg, "UsrOrder_FormPage")
        assert page.element("UsrLines")["values"]["columns"][0]["caption"] == "#ResourceString(UsrLinesDS_UsrName)#"
        assert page.resources.get("LocalizableStrings.UsrLinesDS_UsrName.Value", "en-US") == "Line name"
        assert page.resources.get("LocalizableStrings.UsrLinesDS_UsrName.Value", "uk-UA") == "Line"
        assert "UsrLinesDS_UsrName" in page.own_string_keys() and page.validate() == []
        try:
            page.grid_caption("UsrLines", "UsrNope", {"en-US": "x"})
            raise AssertionError("an unknown column must be refused")
        except KeyError as e:
            assert "UsrLinesDS_UsrName" in str(e)
    finally:
        shutil.rmtree(pkg.parent, ignore_errors=True)


def test_set_value_walks_a_dotted_path_and_merges_into_an_element_of_the_replaced_page():
    pkg, repl = _two_packages()
    try:
        page = PageSchema(pkg, "UsrOrder_FormPage")
        page.add_field("UsrName")
        page.set_value("UsrName", "layoutConfig.colSpan", "2")
        page.set_value("UsrName", "a.b.c", "x")
        values = page.element("UsrName")["values"]
        assert values["layoutConfig"]["colSpan"] == 2 and values["a"] == {"b": {"c": "x"}} and "a.b.c" not in values
        try:
            page.set_value("UsrName", "label.x", "y")  # label is a string
            raise AssertionError("a path through a non-object must be refused")
        except ValueError as e:
            assert "label" in str(e)
        PageSchema.create_replacing(repl, "UsrOrder_FormPage")
        copy_ = PageSchema(repl, "UsrOrder_FormPage")
        copy_.set_value("CloseButton", "size", "large")
        assert copy_.view_config_diff == [{"operation": "merge", "name": "CloseButton", "values": {"size": "large"}}]
        try:
            page.set_value("CloseButton", "size", "large")  # an own page: the element must be its own
            raise AssertionError("an unknown element of an own page must be refused")
        except KeyError:
            pass
    finally:
        shutil.rmtree(pkg.parent, ignore_errors=True)


def test_layout_folds_insert_merge_and_move_of_every_layer_into_the_grid():
    pkg, repl = _two_packages()
    try:
        page = "UsrOrder_FormPage"

        def cell(name, row, col, span=1, op="insert", parent="UsrGrid"):
            return {"operation": op, "name": name, "parentName": parent, "propertyName": "items", "index": 0,
                    "values": {"type": "crt.Input", "layoutConfig": {"column": col, "row": row, "colSpan": span, "rowSpan": 1}}}

        base = [{"operation": "insert", "name": "UsrGrid", "parentName": "SideAreaProfileContainer", "propertyName": "items", "index": 0,
                 "values": {"type": "crt.GridContainer", "columns": ["minmax(32px, 1fr)", "minmax(32px, 1fr)"]}},
                cell("UsrName", 1, 1), cell("UsrAmount", 1, 2), cell("UsrDate", 2, 1)]
        upper = [{"operation": "merge", "name": "UsrDate", "values": {"layoutConfig": {"column": 2, "row": 3}}},
                 {"operation": "move", "name": "UsrAmount", "parentName": "SideAreaProfileContainer", "propertyName": "items", "index": 1},
                 cell("UsrNote", 2, 1, 2)]
        src = pkg / "Schemas" / page
        body = read(src / f"{page}.js")
        assert "/**SCHEMA_VIEW_CONFIG_DIFF*/[]" in body
        (src / f"{page}.js").write_text(body.replace("/**SCHEMA_VIEW_CONFIG_DIFF*/[]", "/**SCHEMA_VIEW_CONFIG_DIFF*/" + json.dumps(base)), encoding="utf-8")
        dst = repl / "Schemas" / page
        shutil.copytree(src, dst)
        desc = json.loads(read(dst / "descriptor.json").lstrip("﻿"))
        desc["Descriptor"].update(ExtendParent=True, UId="22222222-3333-4444-8555-666666666666")
        (dst / "descriptor.json").write_text(json.dumps(desc), encoding="utf-8")
        (dst / f"{page}.js").write_text(body.replace("/**SCHEMA_VIEW_CONFIG_DIFF*/[]", "/**SCHEMA_VIEW_CONFIG_DIFF*/" + json.dumps(upper)), encoding="utf-8")
        import contextlib
        import io
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            assert main(["layout", str(repl), page, "--container", "UsrGrid"]) == 0
        assert out.getvalue().splitlines() == [
            f"{page}.UsrGrid over 2 layers (UsrPkg > UsrRepl), 2 columns, the last layer wins",
            "  row 1: 1 UsrName | 2 free", "  row 2: 1-2 UsrNote", "  row 3: 1 free | 2 UsrDate",
            "  UsrName  row 1 col 1 span 1x1  (placed last in UsrPkg)", "  UsrNote  row 2 col 1 span 2x1  (placed last in UsrRepl)",
            "  UsrDate  row 3 col 2 span 1x1  (placed last in UsrRepl)"], out.getvalue()
    finally:
        shutil.rmtree(pkg.parent, ignore_errors=True)  # the mkdtemp folder; its parent is the temp root


def test_the_new_schema_is_stamped_with_the_projects_platform_version():
    """S52-T04: --project stamps environment.platformVersion (padded to four parts), none keeps the default."""
    import contextlib, io, json, shutil, tempfile
    pass
    tmp = Path(tempfile.mkdtemp())
    try:
        project = tmp / "project.json"
        project.write_text(json.dumps({"environment": {"platformVersion": "8.3.2"}}), encoding="utf-8")
        stamps = []
        for extra in ([], ["--project", str(project)]):
            pkg = tmp / f"p{len(stamps)}" / "UsrPkg"
            shutil.copytree(FIXTURES, pkg)
            with contextlib.redirect_stdout(io.StringIO()):
                assert main(["new", str(pkg), "UsrStamp_FormPage", "--entity", "UsrOrder"] + extra) == 0
            props = json.loads((pkg / "Schemas" / "UsrStamp_FormPage" / "properties.json").read_text(encoding="utf-8-sig"))["Properties"]
            stamps.append(props["CreatedInVersion"])
        assert stamps == ["8.2.3.1351", "8.3.2.0"], stamps
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


# -- S59-T01: page file from the fold of every layer (workspace + site) ---------------------------------------------- #

class ScriptedEnv:
    """`Environment.sql` scripted by longest matching needle (like test_env_data.py)."""

    def __init__(self, answers: dict):
        self.answers, self.statements, self.clio_name, self.url = answers, [], "dev", "https://dev.example.com"

    def sql(self, query: str) -> list[dict]:
        self.statements.append(query)
        for needle in sorted(self.answers, key=len, reverse=True):
            if needle in query:
                rows = self.answers[needle]
                return rows(query) if callable(rows) else rows
        raise RuntimeError(f"sql: nothing scripted for: {query[:120]}")


def test_from_schema_folds_workspace_layers_and_rules():
    import contextlib
    import io
    from creatio_schemas.page.fold import folded_page_file
    from creatio_schemas.rules import RuleSchema

    tmp = Path(tempfile.mkdtemp())
    try:
        out_file = tmp / "UsrFoldForm.json"
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            assert main(["from-schema", str(FOLD / "UsrFoldBeta"), "UsrFold_FormPage", "--workspace", str(FOLD), "--out", str(out_file)]) == 0
        text = buf.getvalue()
        assert "# layers: UsrFoldBase > UsrFoldAlpha > UsrFoldBeta" in text
        assert "# siblings ordered by name: UsrFoldAlpha, UsrFoldBeta" in text
        data = json.loads(read(out_file))
        assert data["name"] == "UsrFoldForm"
        assert data["layers"] == ["UsrFoldBase", "UsrFoldAlpha", "UsrFoldBeta"]
        got = {e["code"]: e for e in data["elements"]}
        assert "UsrDropField" not in got  # removed in UsrFoldBeta
        assert got["UsrAlphaField"] == {"code": "UsrAlphaField", "label": "Alpha merged", "type": "Text",
                                        "parent": "SideAreaProfileContainer", "conditional": True}
        assert got["UsrBetaField"] == {"code": "UsrBetaField", "label": "Beta flag", "type": "Boolean",
                                       "parent": "UsrExtraTab", "conditional": True}
        assert got["UsrExtraTab"] == {"code": "UsrExtraTab", "label": "Extra tab", "type": "Tab",
                                      "parent": "Tabs", "conditional": True}
        assert {"SaveButton", "CancelButton", "CloseButton", "GeneralInfoTab", "CardButtonToggleGroup"} <= set(got)
        assert got["CardButtonToggleGroup"]["tabs"] == ["Feed", "Attachments"]
        # disabling the base rule in the upper layer clears conditional on its targets while keeping UsrFoldAlpha's own rule
        ws_copy = tmp / "ws"
        shutil.copytree(FOLD, ws_copy)
        r3 = RuleSchema(ws_copy / "UsrFoldBeta", "UsrFold_FormPageBusinessRule")
        r3.set_enabled("5d2a1c3e-0000-4000-8000-000000000201", False)
        r3.save()
        got2 = {e["code"]: e for e in folded_page_file(ws_copy, "UsrFold_FormPage")[0]["elements"]}
        assert "conditional" not in got2["UsrAlphaField"] and "conditional" not in got2["UsrExtraTab"]
        assert got2["UsrBetaField"].get("conditional") is True
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_from_schema_folds_a_site_only_fourth_layer_and_project():
    import base64
    import contextlib
    import hashlib
    import io
    import pages as pages_mod
    from creatio_schemas.page.fold import folded_page_file

    site_ops = [
        {"operation": "insert", "name": "UsrSiteField", "parentName": "UsrExtraTab", "propertyName": "items", "index": 1,
         "values": {"type": "crt.Input", "label": "#ResourceString(UsrSiteLabel)#", "control": "$UsrSiteField"}},
        {"operation": "insert", "name": "UsrSiteToggle", "parentName": "MainHeader", "propertyName": "items", "index": 0,
         "values": {"type": "crt.ButtonToggleGroup", "tabs": ["One", "Two"], "panels": {"One": "UsrOnePanel"}}},
    ]
    site_body = ("define(\"UsrFold_FormPage\", [], function() { return { viewConfigDiff: /**SCHEMA_VIEW_CONFIG_DIFF*/"
                 + json.dumps(site_ops) + "/**SCHEMA_VIEW_CONFIG_DIFF*/ }; });").encode("utf-8")
    site_rule = "\r\n".join([
        '= MetaData.Schema.UId "5d2a1c3e-0000-4000-8000-000000000301"',
        '+ MetaData.Schema.AD4.BRS1 ' + json.dumps({
            "UId": "5d2a1c3e-0000-4000-8000-000000000302",
            "BR1": [{"UId": "5d2a1c3e-0000-4000-8000-000000000303", "BRC2": [
                {"JI0": "Terrasoft.Core.BusinessRules.Models.Actions.BusinessRuleActionShowElement",
                 "UId": "5d2a1c3e-0000-4000-8000-000000000304", "BRA4": "UsrSiteField"}]}],
        }),
    ]).encode("utf-8")

    def layer_row(lid, pkg, replacing, hl, mgr="ClientUnitSchemaManager"):
        return {"id": lid, "package": pkg, "extendParent": "true" if replacing else "false", "modifiedOn": "", "modifiedBy": "",
                "isChanged": "false", "manager": mgr, "size": "1", "md5": "", "sl": "0", "pl": str(hl), "hl": str(hl)}

    def chunks_for(raw: bytes):
        return [{"i": "0", "b64": base64.b64encode(raw).decode(), "md5": hashlib.md5(raw).hexdigest()}]

    site = ScriptedEnv({
        "where s.\"Name\" = 'UsrFold_FormPage'": lambda q: (
            [{"id": "site-layer-4", "package": "UsrFoldSite", "manager": "ClientUnitSchemaManager", "modifiedOn": "", "size": "1", "md5": ""}]
            if "cross join lateral" in q else
            [layer_row("l1", "UsrFoldBase", False, 0), layer_row("l2", "UsrFoldAlpha", True, 1),
             layer_row("l3", "UsrFoldBeta", True, 2), layer_row("site-layer-4", "UsrFoldSite", True, 3)]
        ),
        "where s.\"Name\" = 'UsrFold_FormPageBusinessRule'": lambda q: (
            [{"id": "site-rule-4", "package": "UsrFoldSite", "manager": "AddonSchemaManager", "modifiedOn": "", "size": "1", "md5": ""}]
            if "cross join lateral" in q else
            [layer_row("r1", "UsrFoldBase", False, 0, "AddonSchemaManager"),
             layer_row("r2", "UsrFoldAlpha", True, 1, "AddonSchemaManager"),
             layer_row("r3", "UsrFoldBeta", True, 2, "AddonSchemaManager"),
             layer_row("site-rule-4", "UsrFoldSite", True, 3, "AddonSchemaManager")]
        ),
        'from "SysPackage" where "Name" in': [
            {"package": "UsrFoldAlpha", "level": "1"}, {"package": "UsrFoldBeta", "level": "2"}, {"package": "UsrFoldSite", "level": "3"}],
        "where s.\"Id\" = 'site-layer-4'": chunks_for(site_body),
        "where s.\"Id\" = 'site-rule-4'": chunks_for(site_rule),
        "LocalizableStrings.%.Value": [{"id": "site-layer-4", "key": "LocalizableStrings.UsrSiteLabel.Value", "value": "Site label"}],
    })
    data, notes = folded_page_file(FOLD, "UsrFold_FormPage", env=site)
    assert data["layers"] == ["UsrFoldBase", "UsrFoldAlpha", "UsrFoldBeta", "UsrFoldSite"]
    assert notes[0] == "layers: UsrFoldBase > UsrFoldAlpha > UsrFoldBeta > UsrFoldSite (site)"
    got = {e["code"]: e for e in data["elements"]}
    assert got["UsrSiteField"] == {"code": "UsrSiteField", "label": "Site label", "type": "Text",
                                   "parent": "UsrExtraTab", "conditional": True}
    assert got["UsrSiteToggle"] == {"code": "UsrSiteToggle", "label": "", "type": "ToggleTab", "parent": "MainHeader",
                                    "tabs": ["One", "Two"], "panels": {"One": "UsrOnePanel"}}
    assert "UsrDropField" not in got and got["UsrBetaField"]["parent"] == "UsrExtraTab"

    # purely site-only page (no workspace copy at all): base parent from SysSchema.ParentId, entity caption from SysLocalizableValue,
    # grid datasource with underscore in its name, and a toggle-group tab inserted into CardToggleTabPanel
    only_body = (
        'define("UsrSiteOnly_FormPage", [], function() { return { '
        'viewConfigDiff: /**SCHEMA_VIEW_CONFIG_DIFF*/['
        '{"operation":"insert","name":"UsrSiteName","parentName":"SideAreaProfileContainer",'
        '"propertyName":"items","values":{"type":"crt.Input","label":"$Resources.Strings.PDS_Name_a1","control":"$PDS_Name_a1"}},'
        '{"operation":"insert","name":"DataGrid_1","parentName":"GeneralInfoTab","propertyName":"items","values":{'
        '"type":"crt.DataGrid","columns":[{"caption":"#ResourceString(DataGrid_1DS_Name)#"}]}},'
        '{"operation":"insert","name":"UsrConnTab","parentName":"CardToggleTabPanel","propertyName":"items","index":0,'
        '"values":{"type":"crt.TabContainer","caption":"Connections"}}'
        ']/**SCHEMA_VIEW_CONFIG_DIFF*/, '
        'viewModelConfigDiff: /**SCHEMA_VIEW_MODEL_CONFIG_DIFF*/[{"operation":"merge","path":["attributes"],'
        '"values":{"PDS_Name_a1":{"modelConfig":{"path":"PDS.Name"}}}}]/**SCHEMA_VIEW_MODEL_CONFIG_DIFF*/, '
        'modelConfigDiff: /**SCHEMA_MODEL_CONFIG_DIFF*/[{"operation":"merge","path":["dataSources"],'
        '"values":{"PDS":{"type":"crt.EntityDataSource","scope":"page","config":{"entitySchemaName":"Account"}},'
        '"DataGrid_1DS":{"type":"crt.EntityDataSource","scope":"viewElement","config":{"entitySchemaName":"Contact"}}}}]'
        '/**SCHEMA_MODEL_CONFIG_DIFF*/ }; });'
    ).encode("utf-8")
    only_env = ScriptedEnv({
        "where s.\"Name\" = 'UsrSiteOnly_FormPage' and not s.\"ExtendParent\"": [{"parent": "PageWithTabsFreedomTemplate"}],
        "where s.\"Name\" = 'UsrSiteOnly_FormPage'": lambda q: (
            [{"id": "only-1", "package": "UsrSitePkg", "manager": "ClientUnitSchemaManager", "modifiedOn": "", "size": "1", "md5": ""}]
            if "cross join lateral" in q else
            [layer_row("only-1", "UsrSitePkg", False, 0)]
        ),
        "'UsrSiteOnly_FormPageBusinessRule'": lambda q: [{"n": "0"}] if "count(*)" in q else [],
        "where s.\"Id\" = 'only-1'": chunks_for(only_body),
        "LocalizableStrings.%.Value": [],
        "Columns.%.Caption": [
            {"entity": "Account", "key": "Columns.Name.Caption", "value": "Account name"},
            {"entity": "Contact", "key": "Columns.Name.Caption", "value": "Full name"},
        ],
    })
    only_data, _ = folded_page_file(FOLD, "UsrSiteOnly_FormPage", env=only_env)
    only_got = {e["code"]: e for e in only_data["elements"]}
    assert only_data["layers"] == ["UsrSitePkg"] and only_got["UsrSiteName"]["label"] == "Account name"
    assert only_got["DataGrid_1"]["columns"] == ["Full name"], only_got["DataGrid_1"]
    assert "UsrConnTab" not in only_got and only_got["CardButtonToggleGroup"]["tabs"] == ["Connections", "Feed", "Attachments"]
    assert "SaveButton" in only_got and "GeneralInfoTab" in only_got

    # --project gives both env and workspace to the CLI
    tmp = Path(tempfile.mkdtemp())
    orig_open = pages_mod.open_environment
    try:
        proj = tmp / "project.json"
        proj.write_text(json.dumps({"environment": {"clioName": "dev"}, "package": {"workspace": str(FOLD)}}), encoding="utf-8")
        out_file = tmp / "from_proj.json"
        pages_mod.open_environment = lambda env_name=None, project=None, **kw: site
        with contextlib.redirect_stdout(io.StringIO()):
            assert main(["from-schema", str(FOLD / "UsrFoldBase"), "UsrFold_FormPage", "--project", str(proj), "--out", str(out_file)]) == 0
        assert "UsrSiteField" in {e["code"] for e in json.loads(read(out_file))["elements"]}
    finally:
        pages_mod.open_environment = orig_open
        shutil.rmtree(tmp, ignore_errors=True)


def test_from_schema_compare_reports_same_and_parent_or_label_differences():
    import contextlib
    import io

    tmp = Path(tempfile.mkdtemp())
    try:
        expected_file = tmp / "expected.json"
        with contextlib.redirect_stdout(io.StringIO()):
            assert main(["from-schema", str(FOLD / "UsrFoldBeta"), "UsrFold_FormPage", "--workspace", str(FOLD), "--out", str(expected_file)]) == 0
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            assert main(["from-schema", str(FOLD / "UsrFoldBeta"), "UsrFold_FormPage", "--workspace", str(FOLD), "--compare", str(expected_file)]) == 0
        assert "same" in buf.getvalue()
        # an analyse-written page file has no `parent` keys: comparing against it must not report bogus parent diffs
        no_parents = json.loads(read(expected_file))
        for e in no_parents["elements"]:
            e.pop("parent", None)
        analyse_file = tmp / "analyse.json"
        analyse_file.write_text(json.dumps(no_parents, indent=2) + "\n", encoding="utf-8")
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            assert main(["from-schema", str(FOLD / "UsrFoldBeta"), "UsrFold_FormPage", "--workspace", str(FOLD), "--compare", str(analyse_file)]) == 0
        assert "same" in buf.getvalue()
        # differences in parent, label, type, missing and extra element -> exit 1 with one line per difference
        changed = json.loads(read(expected_file))
        for e in changed["elements"]:
            if e["code"] == "UsrBetaField":
                e["parent"] = "SideAreaProfileContainer"
            elif e["code"] == "UsrAlphaField":
                e["label"] = "Alpha base"
            elif e["code"] == "UsrExtraTab":
                e["type"] = "Text"
        changed["elements"].append({"code": "UsrGhost", "label": "Ghost", "type": "Text", "parent": "Tabs"})
        changed["elements"] = [e for e in changed["elements"] if e["code"] != "CloseButton"]
        diff_file = tmp / "diff.json"
        diff_file.write_text(json.dumps(changed, indent=2) + "\n", encoding="utf-8")
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            assert main(["from-schema", str(FOLD / "UsrFoldBeta"), "UsrFold_FormPage", "--workspace", str(FOLD), "--compare", str(diff_file)]) == 1
        out = buf.getvalue()
        assert "parent of UsrBetaField: schema 'UsrExtraTab', file 'SideAreaProfileContainer'" in out
        assert "label of UsrAlphaField: schema 'Alpha merged', file 'Alpha base'" in out
        assert "type of UsrExtraTab: schema 'Tab', file 'Text'" in out
        assert "only in the file: UsrGhost (Text)" in out
        assert "only in the schema: CloseButton (Button)" in out
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


# -- S59-T02: the Classic page file from the fold of every layer ------------------------------------------------------- #

CLASSIC = HERE.parent.parent / "classicui" / "tests" / "fixtures"


def test_classic_from_schema_of_the_replacing_page_fixture():
    import contextlib
    import io

    tmp = Path(tempfile.mkdtemp())
    try:
        out_file = tmp / "UsrContactForm.json"
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            assert main(["from-schema", str(CLASSIC / "UsrClassicPage"), "ContactPageV2", "--name", "UsrContactForm", "--out", str(out_file)]) == 0
        assert "# layers: UsrClassicPage" in buf.getvalue()
        data = json.loads(read(out_file))
        assert (data["type"], data["schema"], data["url"]) == ("ClassicUI", "ContactPageV2", "/0/Shell/#CardModuleV2/ContactPageV2")
        # the merge of TabsContainer and the container insert write nothing; the tab carries its page string and its rule
        assert data["elements"] == [
            {"code": "RelationshipTabContainer", "label": "Connected to", "type": "Tab", "parent": "Tabs", "conditional": True},
            {"code": "Tabs", "label": "", "type": "TabPanel", "tabs": ["Connected to"]},
        ]
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_classic_fold_of_site_layers_around_the_fixture_layer():
    import base64
    import hashlib
    from creatio_schemas.files import DVT_OF
    from creatio_schemas.page.fold import folded_page_file

    base = """define("ContactPageV2", ["BusinessRuleModule"], function(BusinessRuleModule) {
	return {
		entitySchemaName: "Contact",
		details: { Orders: { schemaName: "UsrOrderDetail" } },
		businessRules: { UsrNote: { UsrNoteVisible: { ruleType: BusinessRuleModule.enums.RuleType.BINDPARAMETER,
			property: BusinessRuleModule.enums.Property.VISIBLE } } },
		diff: /**SCHEMA_DIFF*/[
			{"operation": "insert", "name": "GeneralInfoTab", "parentName": "Tabs", "propertyName": "tabs", "index": 0,
				"values": {"caption": {"bindTo": "Resources.Strings.GeneralInfoTabCaption"}, "items": []}},
			{"operation": "insert", "name": "UsrBlock", "parentName": "GeneralInfoTab", "propertyName": "items",
				"values": {"itemType": Terrasoft.ViewItemType.GRID_LAYOUT, "items": []}},
			{"operation": "insert", "name": "UsrName", "parentName": "UsrBlock", "propertyName": "items", "values": {"layout": {"row": 0}}},
			{"operation": "insert", "name": "UsrAmount", "parentName": "UsrBlock", "propertyName": "items", "values": {"caption": "Amount"}},
			{"operation": "insert", "name": "UsrDrop", "parentName": "UsrBlock", "propertyName": "items", "values": {}},
			{"operation": "insert", "name": "UsrNote", "parentName": "UsrBlock", "propertyName": "items",
				"values": {"contentType": Terrasoft.ContentType.LONG_TEXT}},
			{"operation": "insert", "name": "UsrHidden", "parentName": "UsrBlock", "propertyName": "items", "values": {"visible": false}},
			{"operation": "insert", "name": "UsrNameCopy", "parentName": "ProfileContainer", "propertyName": "items", "values": {"bindTo": "UsrName"}},
			{"operation": "insert", "name": "UsrPhone", "parentName": "ProfileContainer", "propertyName": "items",
				"values": {"bindTo": "UsrName", "className": "Terrasoft.PhoneEdit"}},
			{"operation": "insert", "name": "SaveButton", "parentName": "LeftContainer", "propertyName": "items",
				"values": {"itemType": Terrasoft.ViewItemType.BUTTON, "caption": "Save"}},
			{"operation": "insert", "name": "Orders", "parentName": "GeneralInfoTab", "propertyName": "items",
				"values": {"itemType": this.Terrasoft.ViewItemType.DETAIL}}
		]/**SCHEMA_DIFF*/
	};
});"""
    top = """define("ContactPageV2", [], function() {
	return {
		diff: /**SCHEMA_DIFF*/[
			{"operation": "remove", "name": "UsrDrop"},
			{"operation": "move", "name": "UsrAmount", "parentName": "RelationshipTabContainer", "propertyName": "items"},
			{"operation": "merge", "name": "UsrName", "values": {"caption": {"bindTo": "Resources.Strings.UsrNameCaption"}}},
			{"operation": "insert", "name": "UsrLaterTab", "parentName": "Tabs", "propertyName": "tabs", "values": {"caption": "Later", "order": 0}}
		]/**SCHEMA_DIFF*/
	};
});"""
    entity = "\r\n".join(f'+ MetaData.Schema.D2 {json.dumps({"A2": n, "S2": DVT_OF[t]})}' for n, t in
                         (("UsrName", "ShortText"), ("UsrAmount", "Money"), ("UsrDrop", "ShortText"), ("UsrNote", "MaxSizeText")))

    def chunks(text):
        raw = text.encode("utf-8")
        return [{"i": "0", "b64": base64.b64encode(raw).decode(), "md5": hashlib.md5(raw).hexdigest()}]

    def layer(lid, pkg, replacing, hl):
        return {"id": lid, "package": pkg, "extendParent": "true" if replacing else "false", "modifiedOn": "", "modifiedBy": "",
                "isChanged": "false", "manager": "ClientUnitSchemaManager", "size": "1", "md5": "", "sl": "0", "pl": str(hl), "hl": str(hl)}

    def copy_row(lid, pkg, manager="ClientUnitSchemaManager"):
        return {"id": lid, "package": pkg, "manager": manager, "modifiedOn": "", "size": "1", "md5": ""}

    def strings(q):
        if "'UsrOrderDetail'" in q:
            return []  # the detail's own copy has no Caption: its parent's is read
        if "'UsrBaseDetail'" in q:
            return [{"schema": "UsrBaseDetail", "package": "UsrClassicBase", "key": "LocalizableStrings.Caption.Value", "value": "Orders"}]
        return [{"schema": "ContactPageV2", "package": "UsrClassicBase", "key": "LocalizableStrings.GeneralInfoTabCaption.Value", "value": "General"},
                {"schema": "ContactPageV2", "package": "UsrClassicTop", "key": "LocalizableStrings.UsrNameCaption.Value", "value": "Name (top)"}]

    site = ScriptedEnv({
        "where s.\"Name\" = 'ContactPageV2'": lambda q: (
            [copy_row("c1", "UsrClassicBase"), copy_row("c2", "UsrClassicPage"), copy_row("c3", "UsrClassicTop")] if "cross join lateral" in q
            else [layer("c1", "UsrClassicBase", False, 0), layer("c2", "UsrClassicPage", True, 1), layer("c3", "UsrClassicTop", True, 2)]),
        "where s.\"Name\" = 'ContactPageV2' and not s.\"ExtendParent\"": [],  # no parent page: the chain is the page's own layers
        "where s.\"Name\" = 'UsrOrderDetail' and not s.\"ExtendParent\"": [{"parent": "UsrBaseDetail"}],
        'from "SysPackage" where "Name" in': [{"package": "UsrClassicPage", "level": "1"}, {"package": "UsrClassicTop", "level": "2"}],
        "where s.\"Id\" = 'c1'": chunks(base),
        "where s.\"Id\" = 'c3'": chunks(top),
        "where s.\"Name\" = 'Contact'": [copy_row("e1", "UsrClassicBase", "EntitySchemaManager")],
        "where s.\"Id\" = 'e1'": chunks(entity),
        "LocalizableStrings.%.Value": strings,
        "Columns.%.Caption": [{"entity": "Contact", "key": "Columns.UsrName.Caption", "value": "Name"},
                              {"entity": "Contact", "key": "Columns.UsrNote.Caption", "value": "Note"}],
    })
    data, notes = folded_page_file(CLASSIC, "ContactPageV2", "UsrContactForm", "en-US", site)
    assert data["layers"] == ["UsrClassicBase", "UsrClassicPage", "UsrClassicTop"] and data["type"] == "ClassicUI"
    assert notes[0] == "layers: UsrClassicBase (site) > UsrClassicPage > UsrClassicTop (site)"
    got = {e["code"]: e for e in data["elements"]}
    assert "UsrDrop" not in got and "UsrHidden" not in got and "UsrBlock" not in got  # removed, visible: false, a container
    assert got["UsrName"] == {"code": "UsrName", "label": "Name (top)", "type": "Text", "parent": "UsrBlock", "tab": "GeneralInfoTab"}
    assert got["UsrAmount"] == {"code": "UsrAmount", "label": "Amount", "type": "Decimal", "parent": "RelationshipTabContainer",
                                "tab": "RelationshipTabContainer"}  # moved by the top layer
    assert got["UsrNote"] == {"code": "UsrNote", "label": "Note", "type": "RichText", "parent": "UsrBlock", "tab": "GeneralInfoTab",
                              "conditional": True}
    assert got["UsrNameCopy"] == {"code": "UsrNameCopy", "label": "Name", "type": "Text", "parent": "ProfileContainer"}  # the column is taken
    assert got["UsrPhone"]["type"] == "Phone"
    assert got["SaveButton"] == {"code": "SaveButton", "label": "", "type": "Button", "isSave": True, "parent": "LeftContainer"}
    assert got["UsrOrderDetail"] == {"code": "UsrOrderDetail", "label": "Orders", "type": "Detail", "name": "Orders",
                                     "parent": "GeneralInfoTab", "tab": "GeneralInfoTab"}
    assert got["Tabs"]["tabs"] == ["Later", "Connected to", "General"]  # `order` places a tab once every insert is applied
    assert got["RelationshipTabContainer"]["conditional"] is True and got["UsrLaterTab"]["label"] == "Later"


def test_run_handler_cases_and_errors():
    with tempfile.TemporaryDirectory() as tmp:
        pkg = Path(tmp) / "UsrPkg"
        shutil.copytree(FIXTURES, pkg)
        page = PageSchema(pkg, "UsrOrder_FormPage")
        marker = b"/**SCHEMA_HANDLERS*/[]/**SCHEMA_HANDLERS*/"
        handlers = b"""[
            {request: "UsrCalculateTotal", handler: async () => { throw new Error("UsrTotal unavailable"); }},
            {request: "UsrCalculateTotal", handler: async (request, next) => {
                const context = request.$context;
                context.UsrTotal = (await context.UsrAmount) * context.attributes.UsrRate;
                const response = await context.executeRequest({
                    type: "crt.UpdateRecordRequest", value: context.UsrTotal, $context: context
                });
                context.UsrUpdated = response?.success === true;
                context.UsrResponse = response;
                Ext.create("UsrOrder", {});
                return next.handle(request);
            }}
        ]"""
        source = page.body_path.read_bytes()
        assert marker in source
        page.body_path.write_bytes(source.replace(marker, b"/**SCHEMA_HANDLERS*/" + handlers + b"/**SCHEMA_HANDLERS*/"))
        fixture = HERE / "fixtures" / "UsrOrder_FormPage.case.json"
        command = ["run-handler", str(pkg), page.name, "UsrCalculateTotal", "--case", str(fixture)]

        def run(*args):
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                code = main([*command, *args])
            return code, out.getvalue()

        assert run("--position", "2") == (0, "ok calculate total\nok use default response\n")
        code, out = run("--position", "2", "--json")
        first, second = json.loads(out)
        assert code == 0 and first["attributes"]["UsrUpdated"] is True
        assert first["creates"] == [{"name": "UsrOrder", "args": [{}]}]
        assert second["attributes"]["UsrUpdated"] is False
        assert first["requests"] == [{"type": "crt.UpdateRecordRequest", "value": 150}]
        code, out = run("--json")
        assert code == 1 and "Error: UsrTotal unavailable" in json.loads(out)[0]["error"]
        assert "UsrOrder_FormPage.js:" in json.loads(out)[0]["error"]
        code, out = run("--position", "3")
        assert code == 1 and "no handler UsrCalculateTotal at position 3" in out

        case = Path(tmp) / "UsrOrder.case.json"
        cases = json.loads(fixture.read_text(encoding="utf-8"))
        cases[0]["expect"]["attributes"] = {"UsrTotal": 100, "UsrMissing": None}
        cases[0]["expect"]["requests"] = [{"type": "UsrUpdate"}]
        case.write_text(json.dumps(cases), encoding="utf-8")
        code, out = run("--case", str(case), "--position", "2")
        assert code == 1 and "UsrTotal expected 100, got 150" in out and out.endswith("ok use default response\n")
        assert "UsrMissing expected null, got <missing>" in out
        assert 'requests[0].type expected "UsrUpdate", got "crt.UpdateRecordRequest"' in out
        case.write_text(json.dumps({
            "attributes": {"UsrAmount": 10, "UsrRate": 2},
            "responses": {"crt.UpdateRecordRequest": None},
            "expect": {"attributes": {"UsrResponse": None, "UsrUpdated": 0}, "requests": []},
        }), encoding="utf-8")
        code, out = run("--case", str(case), "--position", "2")
        assert code == 1 and "UsrUpdated expected 0, got false" in out
        assert 'requests expected [], got [{"type": "crt.UpdateRecordRequest", "value": 20}]' in out


def test_served_body_and_site_layers():
    import base64
    import hashlib
    from unittest.mock import patch

    import pages
    from creatio_schemas.describe.body import CHUNK
    from creatio_schemas.environment import Environment, Response

    name = "UsrOrder_FormPage"
    lower_id = "5d2a1c3e-0000-4000-8000-000000000001"
    upper_id = "5d2a1c3e-0000-4000-8000-000000000002"
    insert = {"operation": "insert", "name": "UsrField", "parentName": "UsrPanel", "propertyName": "items"}
    move = {"operation": "move", "name": "UsrField", "parentName": "UsrTab", "propertyName": "items", "index": 0}
    handler = '{request: "UsrOpen", handler: function() { return "UsrUpper"; }}'

    def module(operations, handlers, marked=True):
        ops = json.dumps(operations)
        if marked:
            ops = f"/**SCHEMA_VIEW_CONFIG_DIFF*/{ops}/**SCHEMA_VIEW_CONFIG_DIFF*/"
            handlers = f"/**SCHEMA_HANDLERS*/[{handlers}]/**SCHEMA_HANDLERS*/"
        else:
            handlers = f"[{handlers}]"
        return f'define("{name}", [], function() {{return {{viewConfigDiff: {ops}, handlers: {handlers}}};}});\r\n'

    lower = (module([insert], "") + "// " + "x" * CHUNK).encode("utf-8")
    upper = module([move], handler).encode("utf-8")
    actual = "\ufeff" + module([{**insert, **move, "operation": "insert"}], handler, marked=False)
    layers = {lower_id: lower, upper_id: upper}
    queries = []

    def clio(args):
        assert args[:3] == ["execute-sql-script", "-e", "dev"] and args[5:8] == ["-v", "json", "-d"]
        query = Path(args[4]).read_text(encoding="utf-8")
        queries.append(query)
        if 'generate_series' in query:
            data = next(data for uid, data in layers.items() if uid in query)
            md5 = hashlib.md5(data).hexdigest()
            rows = [{"b64": base64.b64encode(data[i:i + CHUNK]).decode("ascii"), "md5": md5}
                    for i in range(0, len(data), CHUNK)]
        else:
            assert f"'{name}'" in query and 'order by s."ExtendParent", p."HierarchyLevel"' in query
            rows = [
                {"id": lower_id, "package": "UsrPkg", "level": 2, "modifiedOn": "2026-12-05 01:00:00"},
                {"id": upper_id, "package": "UsrShipment", "level": 10, "modifiedOn": "2026-12-05 02:00:00"},
            ]
        Path(args[8]).write_text(json.dumps(rows), encoding="utf-8")
        return 0, ""

    env = Environment("https://dev.example.com", "Supervisor", "", clio_name="dev", clio_run=clio)

    def fetch(path):
        assert path == f"conf/content/{name}.js"
        return Response(200, actual.removeprefix("\ufeff"), actual.encode("utf-8"))

    def run(*args):
        out = io.StringIO()
        with (patch.object(pages, "open_environment", return_value=env),
              patch.object(env, "login"), patch.object(env, "fetch", side_effect=fetch),
              contextlib.redirect_stdout(out)):
            code = main(["served", str(FIXTURES), name, "-e", "dev", *args])
        return code, out.getvalue()

    with tempfile.TemporaryDirectory() as tmp:
        evidence = Path(tmp) / "evidence"
        saved = evidence / f"{name}.js"
        code, output = run("--task", tmp, "--find", "UsrUpper", "--layers")
        data = actual.encode("utf-8")
        assert code == 0 and saved.read_bytes() == data
        assert output.splitlines()[0] == f"served {name}: {len(data)} bytes, md5 {hashlib.md5(data).hexdigest()}, 1 handlers / 1 diff ops"
        assert "found 'UsrUpper' at line 1" in output
        assert output.index("UsrPkg level 2 modified") < output.index("UsrShipment level 10 modified")
        assert output.endswith("composed == served (1 elements, 1 handlers)\n")
        assert (evidence / f"{name}.UsrPkg.js").read_bytes() == lower
        assert (evidence / f"{name}.UsrShipment.js").read_bytes() == upper
        assert len(queries) == 3
        code, output = run("--find", "UsrUpper", "--find", "UsrMissing")
        assert code == 1 and "found 'UsrUpper' at line 1" in output and "not found 'UsrMissing'" in output
        assert len(queries) == 3
        actual = module([insert], handler)
        assert "UsrField: composed insert at UsrTab.items[0], served insert at UsrPanel.items" in run("--layers")[1]
        actual = module([{**insert, **move, "operation": "insert"}], "")
        assert "UsrOpen: composed 1 handlers, served 0 handlers" in run("--layers")[1]
        actual = module([], "")
        assert "UsrField: composed insert at UsrTab.items[0], served <missing>" in run("--layers")[1]
        actual = module([{"operation": "remove", "name": "UsrField"}], handler)
        assert "UsrField: composed insert at UsrTab.items[0], served remove at <removed>" in run("--layers")[1]
        with contextlib.redirect_stderr(io.StringIO()) as errors:
            assert run("--layers", "--out", str(evidence / f"{name}.UsrPkg.js"))[0] == 2
        assert "--out must differ from the layer filenames" in errors.getvalue()
        assert (evidence / f"{name}.UsrPkg.js").read_bytes() == lower
        with patch.object(pages, "open_environment", return_value=env), patch.object(env, "login"), \
                patch.object(env, "fetch", return_value=Response(404, "")), contextlib.redirect_stdout(io.StringIO()) as output:
            assert main(["served", str(FIXTURES), name, "-e", "dev"]) == 1
        assert output.getvalue() == f"served {name}: no body\n"


# -- S62-T05: add-detail (designer export), non-PDS main DS, extend-grid ---------------------------------------------- #

DETAIL_PROBE = HERE / "fixtures" / "UsrDetailProbe"


def _copy_detail_probe() -> Path:
    tmp = Path(tempfile.mkdtemp())
    shutil.copytree(DETAIL_PROBE, tmp / "UsrDetailProbe")
    return tmp / "UsrDetailProbe"


def test_add_detail_matches_designer_export_panel():
    # Byte-identical round trip on the real 8.2.3 designer export and its S/M/L mini pages
    for schema_name in ("UsrOrderDesigner_FormPage", "UsrMiniS_MiniPage", "UsrMiniM_MiniPage", "UsrMiniL_MiniPage"):
        pg = PageSchema(DETAIL_PROBE, schema_name)
        for path, (text, bom) in pg.files().items():
            assert read(path) == ("﻿" if bom else "") + text, f"{schema_name}: {path.name} changed on round trip"
        assert pg.diff() == ""
    # The exported S, M, L AppearanceSettings addons carry modalSettings.size = 1, 2, 3
    for schema_name, expected_size in (("UsrMiniS_MiniPage", 1), ("UsrMiniM_MiniPage", 2), ("UsrMiniL_MiniPage", 3)):
        meta = json.loads(read(DETAIL_PROBE / "Schemas" / f"{schema_name}AppearanceSettings" / "metadata.json").lstrip("﻿"))
        assert meta["MetaData"]["Schema"]["AD4"]["modalSettings"]["size"] == expected_size

    pkg = _copy_detail_probe()
    try:
        # Build a clean pre-detail copy of UsrOrderDesigner_FormPage (only UsrName and UsrAmount)
        exported = PageSchema(pkg, "UsrOrderDesigner_FormPage")
        clean = PageSchema.create(pkg, "UsrOrderClean_FormPage", "UsrOrder", "form", "Order designer form", ["en-US"])
        for op in exported.view_config_diff[:2]:
            clean.view_config_diff.append(json.loads(json.dumps(op)))
        for col in ("UsrName", "UsrAmount"):
            clean.attributes_w()[col] = {"modelConfig": {"path": f"PDS.{col}"}}
        clean.save()

        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = main([
                "add-detail", str(pkg), "UsrOrderClean_FormPage", "UsrItemsList",
                "--entity", "UsrOrderItem", "--master", "UsrOrder", "--columns", "UsrName,UsrQuantity",
                "--tab", "GeneralInfoTabContainer", "--editable", "--add-button",
                "--caption", "en-US=Order items", "uk-UA=Order items uk",
            ])
        assert code == 0 and "master UsrOrder -> PDS.Id" in out.getvalue()
        built = PageSchema(pkg, "UsrOrderClean_FormPage")
        assert built.errors() == []
        assert built.resources.get("LocalizableStrings.UsrItemsExpansionPanel_title.Value", "en-US") == "Order items"
        assert built.resources.get("LocalizableStrings.UsrItemsExpansionPanel_title.Value", "uk-UA") == "Order items uk"

        # Normalize random designer suffixes, column UUIDs, and compare the 7 core panel ops + model against the real export
        def normalize(ops, name_map):
            text = json.dumps(ops, sort_keys=True)
            for old, new in sorted(name_map.items(), key=lambda kv: -len(kv[0])):
                text = text.replace(old, new)
            data = json.loads(text)
            for op in data:
                vals = op.get("values") or {}
                for c in vals.get("columns") or []:
                    if isinstance(c, dict):
                        c.pop("id", None)
                if vals.get("type") == "crt.Button" and (vals.get("clicked") or {}).get("request") == "crt.CreateRecordRequest":
                    vals["clicked"]["params"].pop("defaultValues", None)
            return json.dumps(data, sort_keys=True)

        export_core_names = {
            "ExpansionPanel_dmeu1hb": "DETAIL_PANEL",
            "GridContainer_mth5xxl": "DETAIL_TOOLS",
            "FlexContainer_fc0n06f": "DETAIL_FLEX",
            "GridDetailAddBtn_vhshy93": "DETAIL_ADD",
            "GridDetailRefreshBtn_2kl3iut": "DETAIL_REFRESH",
            "GridContainer_cav6yi9": "DETAIL_LIST_BOX",
            "GridDetail_w79bzhv": "DETAIL_GRID",
        }
        built_core_names = {
            "UsrItemsExpansionPanel": "DETAIL_PANEL",
            "UsrItemsToolsContainer": "DETAIL_TOOLS",
            "UsrItemsToolsFlexContainer": "DETAIL_FLEX",
            "UsrItemsAddButton": "DETAIL_ADD",
            "UsrItemsRefreshButton": "DETAIL_REFRESH",
            "UsrItemsListContainer": "DETAIL_LIST_BOX",
            "UsrItemsList": "DETAIL_GRID",
        }
        export_ops = [op for op in exported.view_config_diff if op["name"] in export_core_names]
        built_ops = [op for op in built.view_config_diff if op["name"] in built_core_names]
        assert normalize(built_ops, built_core_names) == normalize(export_ops, export_core_names)

        # Also compare collection attribute (minus optional SearchFilter), data source, and dependencies
        exp_attr = json.loads(json.dumps(exported.attributes["GridDetail_w79bzhv"]))
        exp_attr["modelConfig"].pop("filterAttributes", None)
        assert normalize([built.attributes["UsrItemsList"]], built_core_names) == normalize([exp_attr], export_core_names)
        assert normalize([built.data_sources["UsrItemsListDS"]], built_core_names) == normalize([exported.data_sources["GridDetail_w79bzhvDS"]], export_core_names)
        assert built.dependencies["UsrItemsListDS"] == [{"attributePath": "UsrOrder", "relationPath": "PDS.Id"}]

        # Default parent (no --tab): resolves GeneralInfoTab from the folded page, toolbar has Refresh only without --add-button
        built.add_detail("UsrMoreItems", "UsrOrderItem", ["UsrName"], master="UsrOrder")
        assert built.element("UsrMoreItemsExpansionPanel")["parentName"] == "GeneralInfoTab"
        assert built.element("UsrMoreItemsExpansionPanel")["values"]["layoutConfig"] == {}
        assert not built.has("UsrMoreItemsAddButton") and built.element("UsrMoreItemsRefreshButton")["index"] == 0
        assert built.element("UsrMoreItems")["values"]["features"]["editable"] == {"enable": False, "itemsCreation": False}
    finally:
        shutil.rmtree(pkg.parent, ignore_errors=True)


def test_add_detail_stops_without_tab_container_naming_containers():
    pkg = _copy_detail_probe()
    try:
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            code = main([
                "add-detail", str(pkg), "UsrMiniS_MiniPage", "UsrItemsList",
                "--entity", "UsrOrderItem", "--master", "UsrOrder", "--columns", "UsrName",
            ])
        assert code == 2
        msg = err.getvalue()
        assert "no tab container" in msg and "MainContainer" in msg

        # Also test a page with explicit non-tab containers in its own viewConfigDiff
        mini = PageSchema(pkg, "UsrMiniM_MiniPage")
        mini.view_config_diff.append({
            "operation": "insert", "name": "UsrBodyGrid", "parentName": "MainContainer",
            "propertyName": "items", "index": 1, "values": {"type": "crt.GridContainer", "items": []},
        })
        mini.save()
        try:
            PageSchema(pkg, "UsrMiniM_MiniPage").add_detail("UsrItems", "UsrOrderItem", ["UsrName"], master="UsrOrder")
            raise AssertionError("page without a tab container must stop")
        except KeyError as exc:
            assert "no tab container" in str(exc) and "UsrBodyGrid" in str(exc) and "MainContainer" in str(exc)
    finally:
        shutil.rmtree(pkg.parent, ignore_errors=True)


def test_add_detail_and_add_grid_use_non_pds_main_data_source():
    pkg = _copy_detail_probe()
    try:
        # Case 1: explicit primaryDataSourceName = UsrOrderMainDS (not PDS)
        page = PageSchema.create(pkg, "UsrCustomDS_FormPage", "UsrOrder", "form", "Custom DS", ["en-US"])
        for op in page.section("SCHEMA_MODEL_CONFIG_DIFF").value:
            if op.get("path") == []:
                op["values"]["primaryDataSourceName"] = "UsrOrderMainDS"
            elif op.get("path") == ["dataSources"] and "PDS" in op["values"]:
                op["values"]["UsrOrderMainDS"] = op["values"].pop("PDS")
        page.save()

        p1 = PageSchema(pkg, "UsrCustomDS_FormPage")
        assert p1.main_data_source() == "UsrOrderMainDS"
        p1.add_detail("UsrItemsList", "UsrOrderItem", ["UsrName"], master="UsrOrder", editable=True)
        p1.add_grid("UsrBareGrid", "UsrOrderItem", ["UsrName"], master="UsrOrder")
        assert p1.dependencies["UsrItemsListDS"] == [{"attributePath": "UsrOrder", "relationPath": "UsrOrderMainDS.Id"}]
        assert p1.dependencies["UsrBareGridDS"] == [{"attributePath": "UsrOrder", "relationPath": "UsrOrderMainDS.Id"}]
        p1.save()

        # Case 2: replacing copy in upper package inherits UsrOrderMainDS from lower layer
        upper = pkg.parent / "UsrDetailUp"
        upper.mkdir()
        desc = read(pkg / "descriptor.json").replace('"UsrDetailProbe"', '"UsrDetailUp"')
        desc = desc.replace(json.loads(read(pkg / "descriptor.json").lstrip("﻿"))["Descriptor"]["UId"], "5d2a1c3e-0000-4000-8000-000000000099")
        (upper / "descriptor.json").write_text(desc, encoding="utf-8")
        PageSchema.create_replacing(upper, "UsrCustomDS_FormPage", cultures=["en-US"])
        repl = PageSchema(upper, "UsrCustomDS_FormPage")
        assert repl.main_data_source() == "UsrOrderMainDS"
        repl.add_detail("UsrReplItems", "UsrOrderItem", ["UsrQuantity"], master="UsrOrder")
        assert repl.dependencies["UsrReplItemsDS"] == [{"attributePath": "UsrOrder", "relationPath": "UsrOrderMainDS.Id"}]

        # Case 3: no primaryDataSourceName, main DS inferred from Id attribute binding (UsrAltDS.Id)
        alt = PageSchema.create(pkg, "UsrAltDS_FormPage", "UsrOrder", "form", "Alt DS", ["en-US"])
        alt.section("SCHEMA_MODEL_CONFIG_DIFF").value[:] = [
            {"operation": "merge", "path": ["dataSources"], "values": {
                "UsrAltDS": {"type": "crt.EntityDataSource", "scope": "page", "config": {"entitySchemaName": "UsrOrder"}},
            }},
        ]
        alt.attributes_w()["Id"] = {"modelConfig": {"path": "UsrAltDS.Id"}}
        alt.save()
        p3 = PageSchema(pkg, "UsrAltDS_FormPage")
        assert p3.main_data_source() == "UsrAltDS"
        p3.add_detail("UsrAltItems", "UsrOrderItem", ["UsrName"], master="UsrOrder")
        assert p3.dependencies["UsrAltItemsDS"] == [{"attributePath": "UsrOrder", "relationPath": "UsrAltDS.Id"}]
    finally:
        shutil.rmtree(pkg.parent, ignore_errors=True)


def test_extend_grid_writes_merge_entries_from_lower_layer():
    from unittest.mock import patch
    import pages as pages_mod

    pkg = _copy_detail_probe()
    try:
        upper = pkg.parent / "UsrDetailUp"
        upper.mkdir()
        base_desc = json.loads(read(pkg / "descriptor.json").lstrip("﻿"))
        up_desc = {
            "Descriptor": {
                "UId": "5d2a1c3e-0000-4000-8000-000000000088",
                "Name": "UsrDetailUp",
                "PackageVersion": "7.8.0",
                "ModifiedOnUtc": "/Date(1796530000000)/",
                "Maintainer": "Customer",
                "DependsOn": [{"UId": base_desc["Descriptor"]["UId"], "PackageVersion": "7.8.0", "Name": "UsrDetailProbe"}],
            }
        }
        (upper / "descriptor.json").write_text(json.dumps(up_desc, indent=2), encoding="utf-8")
        PageSchema.create_replacing(upper, "UsrOrderDesigner_FormPage", cultures=["en-US"])

        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = main([
                "extend-grid", str(upper), "UsrOrderDesigner_FormPage", "GridDetail_w79bzhv",
                "--columns", "UsrPrice", "--from-layer", "UsrDetailProbe",
            ])
        assert code == 0 and "+1 column(s) (UsrPrice), 3 total" in out.getvalue()

        repl = PageSchema(upper, "UsrOrderDesigner_FormPage")
        assert repl.validate() == []
        merge_op = repl.element("GridDetail_w79bzhv")
        assert merge_op["operation"] == "merge"
        cols = merge_op["values"]["columns"]
        assert [c["code"] for c in cols] == [
            "GridDetail_w79bzhvDS_UsrName",
            "GridDetail_w79bzhvDS_UsrQuantity",
            "GridDetail_w79bzhvDS_UsrPrice",
        ]
        assert cols[2]["caption"] == "#ResourceString(GridDetail_w79bzhvDS_UsrPrice)#"
        assert cols[2]["dataValueType"] == 5

        vm_ops = repl.section("SCHEMA_VIEW_MODEL_CONFIG_DIFF").value
        assert any(
            op.get("operation") == "merge"
            and op.get("path") == ["attributes", "GridDetail_w79bzhv", "viewModelConfig", "attributes"]
            and op.get("values", {}).get("GridDetail_w79bzhvDS_UsrPrice") == {"modelConfig": {"path": "GridDetail_w79bzhvDS.UsrPrice"}}
            for op in vm_ops
        ), vm_ops

        mc_ops = repl.section("SCHEMA_MODEL_CONFIG_DIFF").value
        assert any(
            op.get("operation") == "merge"
            and op.get("path") == ["dataSources", "GridDetail_w79bzhvDS", "config", "attributes"]
            and op.get("values", {}).get("UsrPrice") == {"path": "UsrPrice"}
            for op in mc_ops
        ), mc_ops

        # Duplicate column and unknown column are refused
        try:
            repl.extend_grid("GridDetail_w79bzhv", ["UsrName"])
            raise AssertionError("duplicate column must be refused")
        except ValueError as exc:
            assert "UsrName" in str(exc)
        try:
            repl.extend_grid("GridDetail_w79bzhv", ["UsrNope"])
            raise AssertionError("unknown column must be refused")
        except KeyError as exc:
            assert "UsrNope" in str(exc)

        # Lower layer read from site (-e) when not in workspace
        site_body = read(pkg / "Schemas" / "UsrOrderDesigner_FormPage" / "UsrOrderDesigner_FormPage.js")
        shutil.rmtree(pkg / "Schemas" / "UsrOrderDesigner_FormPage")
        upper2 = pkg.parent / "UsrDetailUp2"
        upper2.mkdir()
        (upper2 / "descriptor.json").write_text(json.dumps({
            "Descriptor": {
                "UId": "5d2a1c3e-0000-4000-8000-000000000089",
                "Name": "UsrDetailUp2", "PackageVersion": "7.8.0",
                "ModifiedOnUtc": "/Date(1796530000000)/", "Maintainer": "Customer", "DependsOn": [],
            }
        }), encoding="utf-8")
        PageSchema.create_replacing(upper2, "UsrOrderDesigner_FormPage",
                                    parent_uid="54670e7a-8413-4418-936a-4612e3d4628a", cultures=["en-US"])
        site = ScriptedEnv({
            "where s.\"Name\" = 'UsrOrderDesigner_FormPage' and not s.\"ExtendParent\"": [{"parent": "PageWithTabsFreedomTemplate"}],
            "where s.\"Name\" = 'UsrOrderDesigner_FormPage'": lambda q: (
                [{"id": "s1", "package": "UsrDetailProbe", "manager": "ClientUnitSchemaManager", "modifiedOn": "", "size": "1", "md5": ""}]
                if "cross join lateral" in q else
                [{"id": "s1", "package": "UsrDetailProbe", "extendParent": "false", "modifiedOn": "", "modifiedBy": "",
                  "isChanged": "false", "manager": "ClientUnitSchemaManager", "size": "1", "md5": "", "sl": "0", "pl": "0", "hl": "0"}]
            ),
            "where s.\"Id\" = 's1'": [{"i": "0", "b64": __import__("base64").b64encode(site_body.encode("utf-8")).decode(),
                                       "md5": __import__("hashlib").md5(site_body.encode("utf-8")).hexdigest()}],
        })
        with patch.object(pages_mod, "env_of", return_value=site), contextlib.redirect_stdout(io.StringIO()):
            assert main([
                "extend-grid", str(upper2), "UsrOrderDesigner_FormPage", "GridDetail_w79bzhv",
                "--columns", "CreatedBy", "--from-layer", "UsrDetailProbe", "-e", "dev",
            ]) == 0
        repl2 = PageSchema(upper2, "UsrOrderDesigner_FormPage")
        added_col = repl2.element("GridDetail_w79bzhv")["values"]["columns"][-1]
        assert added_col["code"] == "GridDetail_w79bzhvDS_CreatedBy" and added_col["dataValueType"] == 10
        assert added_col["referenceSchemaName"] == "Contact"
    finally:
        shutil.rmtree(pkg.parent, ignore_errors=True)


def test_add_detail_and_extend_grid_dry_run_write_nothing():
    pkg = _copy_detail_probe()
    try:
        clean = PageSchema.create(pkg, "UsrOrderDry_FormPage", "UsrOrder", "form", "Dry order", ["en-US"])
        clean.save()
        dry_dir = pkg / "Schemas" / "UsrOrderDry_FormPage"
        dry_res = pkg / "Resources" / "UsrOrderDry_FormPage.ClientUnit" / "resource.en-US.xml"
        before_dry = {p: read(p) for p in (dry_dir / "UsrOrderDry_FormPage.js", dry_dir / "metadata.json", dry_res)}

        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = main([
                "add-detail", str(pkg), "UsrOrderDry_FormPage", "UsrItemsList",
                "--entity", "UsrOrderItem", "--master", "UsrOrder", "--columns", "UsrName,UsrQuantity",
                "--editable", "--add-button", "--caption", "en-US=Items", "--dry-run",
            ])
        assert code == 0 and "(dry run" in out.getvalue()
        for p, text in before_dry.items():
            assert read(p) == text, f"add-detail --dry-run modified {p.name}"

        upper = pkg.parent / "UsrDetailDryUp"
        upper.mkdir()
        (upper / "descriptor.json").write_text(json.dumps({
            "Descriptor": {
                "UId": "5d2a1c3e-0000-4000-8000-000000000077",
                "Name": "UsrDetailDryUp", "PackageVersion": "7.8.0",
                "ModifiedOnUtc": "/Date(1796530000000)/", "Maintainer": "Customer", "DependsOn": [],
            }
        }), encoding="utf-8")
        PageSchema.create_replacing(upper, "UsrOrderDesigner_FormPage", cultures=["en-US"])
        up_dir = upper / "Schemas" / "UsrOrderDesigner_FormPage"
        before_up = {p: read(p) for p in (up_dir / "UsrOrderDesigner_FormPage.js", up_dir / "metadata.json")}

        out2 = io.StringIO()
        with contextlib.redirect_stdout(out2):
            code2 = main([
                "extend-grid", str(upper), "UsrOrderDesigner_FormPage", "GridDetail_w79bzhv",
                "--columns", "UsrPrice", "--from-layer", "UsrDetailProbe", "--dry-run",
            ])
        assert code2 == 0 and "(dry run" in out2.getvalue()
        for p, text in before_up.items():
            assert read(p) == text, f"extend-grid --dry-run modified {p.name}"
    finally:
        shutil.rmtree(pkg.parent, ignore_errors=True)


if __name__ == "__main__":
    for fn in [v for k, v in list(globals().items()) if k.startswith("test_")]:
        fn()
        print("ok", fn.__name__)
