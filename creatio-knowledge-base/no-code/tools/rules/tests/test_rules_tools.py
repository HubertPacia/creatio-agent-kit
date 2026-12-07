"""
Checks for the business-rule tools. Pure standard library:  python tests/test_rules_tools.py
(also collected by pytest). The fixtures are a Creatio 8.2.3 export of the UsrPkg package after
rules built by these tools were pushed and pulled back: an own entity addon, an own page addon
and a replacing addon of a base entity (ContactAddress, base rules in CrtBase).
"""

import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent.parent))

from creatio_schemas import EntitySchema, RuleSchema  # noqa: E402
from creatio_schemas.rules.model import OPS, T_FILTER_LOOKUP, T_GROUP  # noqa: E402

FIXTURES = HERE / "fixtures" / "UsrPkg"
SCHEMAS = ("UsrPkgBusinessRule", "UsrTests_FormPageBusinessRule", "ContactAddressBusinessRule")


def read(path: Path) -> str:
    with open(path, encoding="utf-8", newline="") as fh:
        return fh.read()


def copy() -> Path:
    tmp = Path(tempfile.mkdtemp())
    shutil.copytree(FIXTURES, tmp / "UsrPkg")
    return tmp


def test_round_trip_is_byte_identical():
    for name in SCHEMAS:
        rs = RuleSchema(FIXTURES, name)
        files = rs.files()
        for path, (text, bom) in files.items():
            assert read(path) == ("﻿" if bom else "") + text, path
        rs.describe()
        assert rs.files() == files and rs.diff() == ""  # reading never changes the metadata


def test_inspect_decodes_all_three_forms():
    entity = RuleSchema(FIXTURES, "UsrPkgBusinessRule")
    assert entity.kind == "entity" and not entity.replacing and entity.target == "UsrPkg"
    text = entity.describe()
    assert "then filter UsrContactLookup by UsrContactLookup.Account = UsrAccount" in text
    assert "when UsrNumber is null or UsrAmount is null" in text
    assert "UsrContactLookup = sys:CurrentUserContact" in text
    page = RuleSchema(FIXTURES, "UsrTests_FormPageBusinessRule")
    assert page.kind == "page" and "then hide: UsrDate,UsrDateTime" in page.describe()
    repl = RuleSchema(FIXTURES, "ContactAddressBusinessRule")
    assert repl.replacing and repl.target == "ContactAddress"  # base target: named after the addon
    assert repl.base_edits() == ['+ MetaData.Schema.AD4.BRS1.["34a9fedf-e4d8-f6e1-cb04-2e74816d4502"].BR4 false']
    for name in SCHEMAS:
        assert [p for p in RuleSchema(FIXTURES, name).validate() if not p.startswith("warning:")] == [], name


def test_a_spec_may_state_its_conditions_in_the_shared_grammar():
    tmp = copy()
    try:
        rs = RuleSchema(tmp / "UsrPkg", "UsrPkgBusinessRule")
        actions = [{"type": "required", "items": ["UsrAmount"]}]
        by_json = rs.add({"conditions": [{"left": "UsrNumber", "op": "greater", "value": 100}, {"left": "UsrIsActive", "op": "empty"}], "actions": actions})[0]
        by_text = rs.add({"when": "UsrNumber > 100; UsrIsActive is null", "actions": actions})[0]
        both = rs.add({"conditions": [{"left": "UsrNumber", "op": ">", "value": 100}], "when": "UsrIsActive filled", "actions": actions})[0]

        def shape(rule):  # the conditions without their UIds
            return [(c["BCO1"]["BRX1"], c["BCO3"], c.get("BCO2", {}).get("BVE1")) for c in rule["BR1"][0]["BRC1"]["BGC2"]]
        assert shape(by_json) == shape(by_text) == [("UsrNumber", OPS["greater"], 100), ("UsrIsActive", OPS["empty"], None)]
        assert shape(both) == [("UsrNumber", OPS["greater"], 100), ("UsrIsActive", OPS["filled"], None)]  # "conditions" first, then "when"
        text = rs.describe()
        assert "when UsrNumber > 100 and UsrIsActive is null" in text
    finally:
        shutil.rmtree(tmp, ignore_errors=True)  # the mkdtemp folder; its parent is the temp root


def test_an_empty_conditions_list_writes_the_designers_empty_group():
    tmp = copy()
    try:
        rs = RuleSchema(tmp / "UsrPkg", "UsrPkgBusinessRule")
        actions = [{"type": "required", "items": ["UsrAmount"]}]
        always = rs.add({"actions": actions})[0]["BR1"][0]
        empty = rs.add({"conditions": [], "actions": actions})[0]["BR1"][0]
        assert "BRC1" not in always  # no key at all: no group, as before
        # the designer's export of "always": a group condition, logic 1, no conditions
        group = empty["BRC1"]
        assert group["JI0"] == T_GROUP and group["BGC1"] == 1 and group["BGC2"] == [] and set(group) == {"JI0", "UId", "BGC1", "BGC2"}
        assert [p for p in rs.validate() if not p.startswith("warning:")] == []
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_build_entity_rules_and_edit_them():
    tmp = copy()
    try:
        rs = RuleSchema(tmp / "UsrPkg", "UsrPkgBusinessRule")
        before = len(rs.rules)
        rule = rs.add({"caption": "Amount required for big numbers", "logic": "or",
                       "conditions": [{"left": "UsrNumber", "op": "equal", "value": 100}, {"left": "UsrIsActive", "op": "equal", "value": True}],
                       "actions": [{"type": "required", "items": ["UsrAmount"]}]})[0]
        cond = rule["BR1"][0]["BRC1"]
        assert cond["JI0"] == T_GROUP and cond["BGC1"] == 2
        assert cond["BGC2"][0]["BCO1"]["BRE1"] == "Integer" and cond["BGC2"][0]["BCO2"]["BVE1"] == 100  # types come from the entity
        assert [t.get("BRT1", t.get("BRT2")) for t in rule["BR2"]] == ["UsrNumber", "UsrIsActive", 2]
        kids = rs.add({"caption": "Filter", "actions": [{"type": "filter-lookup", "column": "UsrContactLookup", "by": "Account", "source": "UsrAccount",
                                                          "column_ref": "Contact", "source_ref": "Account", "populate": False}]})
        parent, clear, populate = kids
        assert parent["BR1"][0]["BRC2"][0]["JI0"] == T_FILTER_LOOKUP and "BRC1" not in parent["BR1"][0]
        assert clear["BR5"] == parent["UId"] and clear["BR6"] == parent["BR1"][0]["BRC2"][0]["UId"]
        assert clear["BR1"][0]["BRC1"]["BCO3"] == OPS["not-equal"] and populate["BR4"] is False
        assert rs.resources.get(f"AddonConfig.Rules.{clear['UId']}.Caption") == f"ChildRule-{parent['UId']}-ClearValue"
        rs.save()

        rs = RuleSchema(tmp / "UsrPkg", "UsrPkgBusinessRule")
        assert len(rs.rules) == before + 4 and [p for p in rs.validate() if " disabled: " not in p] == []
        position = [r["UId"] for r in rs.rules].index(parent["UId"])
        rs.replace(parent["BR3"], {"actions": [{"type": "filter-lookup", "column": "UsrContactLookup", "by": "Account", "source": "UsrAccount",
                                                  "column_ref": "Contact", "source_ref": "Account"}]})
        assert [r["UId"] for r in rs.rules].index(parent["UId"]) == position  # edited in place, same UId
        assert rs.caption(rs.rule(parent["UId"])) == "Filter"
        assert len([r for r in rs.rules if r.get("BR5") == parent["UId"]]) == 2
        removed = rs.remove(parent["BR3"])
        assert len(removed) == 3 and not any(k.startswith(f"AddonConfig.Rules.{u}") for u in removed for k in rs.resources.cultures["en-US"])
        rs.set_enabled(rule["BR3"], False)
        assert rs.rule(rule["UId"])["BR4"] is False
        rs.save()
        assert len(RuleSchema(tmp / "UsrPkg", "UsrPkgBusinessRule").rules) == before + 1
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_validate_reports_duplicates_orphans_and_disabled_rules():
    import copy as cp
    tmp = copy()
    try:
        rs = RuleSchema(tmp / "UsrPkg", "UsrPkgBusinessRule")
        assert not any(p for p in rs.validate() if "times" in p or "no parent" in p)
        base = rs.rules[0]
        # the same UId twice: an error (no warning prefix)
        rs.rules.append(cp.deepcopy(base))
        twice = [p for p in rs.validate() if "times" in p]
        assert len(twice) == 1 and twice[0].startswith("rule " + base["UId"]) and base["BR3"] in twice[0], twice
        rs.rules.pop()
        # a generated pair saved again under one parent: three rules, one name, different UIds - a warning naming the count
        for n in range(3):
            gen = cp.deepcopy(base)
            gen.update({"UId": f"00000000-0000-4000-8000-00000000000{n}", "BR3": "Autogenerated_" + base["UId"] + "_ClearValue", "BR5": base["UId"]})
            rs.rules.append(gen)
        triple = [p for p in rs.validate() if "exists 3 times" in p]
        assert len(triple) == 1 and triple[0].startswith("warning: ") and "00000000, 00000000" in triple[0], triple
        # a generated rule whose parent is not here: an own addon already says so as an error, no second line
        assert not any("no parent" in p for p in rs.validate())
        # disabled rules: one line, the count and the names
        base["BR4"] = False
        line = [p for p in rs.validate() if " disabled: " in p]
        assert len(line) == 1 and line[0].startswith("warning: 1 of ") and base["BR3"] in line[0], line
        # a replacing addon: a generated rule with no parent in it is a warning that names the base
        repl = RuleSchema(tmp / "UsrPkg", "UsrPkgBusinessRule")
        repl.storage.replacing = True  # read as a replacing addon; its rules stay a plain list to append to
        lone = cp.deepcopy(base)
        lone.update({"UId": "11111111-1111-4111-8111-111111111111", "BR3": "Autogenerated_x_PopulateValue", "BR5": "22222222-2222-4222-8222-222222222222", "BR4": True})
        repl.rules.append(lone)
        orphan = [p for p in repl.validate() if "no parent" in p]
        assert len(orphan) == 1 and orphan[0].startswith("warning: ") and "base addon" in orphan[0], orphan
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_page_rules_map_paths_and_check_elements():
    tmp = copy()
    try:
        rs = RuleSchema(tmp / "UsrPkg", "UsrTests_FormPageBusinessRule")
        rule = rs.add({"conditions": [{"left": "PDS.UsrIsActive", "op": "equal", "value": True}],
                       "actions": [{"type": "show", "items": ["UsrDate"]}, {"type": "editable", "items": ["UsrName"]}]})[0]
        left = rule["BR1"][0]["BRC1"]["BGC2"][0]["BCO1"]
        assert left["BRX1"] == "UsrIsActive" and left["BRE1"] == "Boolean"  # PDS.Column resolves to the page attribute bound to it
        assert rs.caption(rule) == "Show elements: UsrDate"
        rs.add({"caption": "bad", "actions": [{"type": "hide", "items": ["NoSuchElement"]}]})
        assert any("NoSuchElement" in p and p.startswith("warning:") for p in rs.validate())
        try:
            rs.add({"caption": "x", "actions": [{"type": "set", "values": {"UsrName": "a"}}]})
            raise AssertionError("set values must be refused on a page")
        except ValueError:
            pass
        rs.add({"caption": "8.3 only", "conditions": [{"left": "UsrNumber", "op": "greater", "value": 5}], "actions": [{"type": "hide", "items": ["UsrDate"]}]})
        assert any("needs Creatio 8.3+" in p for p in rs.validate())
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_replacing_and_new_addons():
    tmp = copy()
    try:
        pkg = tmp / "UsrPkg"
        rs = RuleSchema(pkg, "ContactAddressBusinessRule")
        new = rs.add({"caption": "Zip required", "conditions": [{"left": "Country", "op": "filled"}], "actions": [{"type": "required", "items": ["Zip"]}]})[0]
        rs.set_enabled("34a9fedf-e4d8-f6e1-cb04-2e74816d4502", True)  # re-enable the base rule: the override line goes away
        rs.remove_base("ac27cf9c-1a50-3db2-30b9-b6479422cc25")
        rs.save()
        text = read(pkg / "Schemas" / "ContactAddressBusinessRule" / "metadata.json")
        assert "BR4 false" not in text and '- MetaData.Schema.AD4.BRS1.["ac27cf9c-1a50-3db2-30b9-b6479422cc25"]' in text
        assert text.count("+ MetaData.Schema.AD4.BRS1 {") == 2 and not text.startswith("﻿")
        assert new["UId"] in [r["UId"] for r in RuleSchema(pkg, "ContactAddressBusinessRule").rules]

        own = RuleSchema.create(pkg, "Contact", target_uid="16be3651-8fe2-4159-8dd0-a803d4683dd3", kind="entity")
        own.add({"caption": "Notes read-only for the marker", "conditions": [{"left": "JobTitle", "op": "equal", "value": "x", "type": "ShortText"}],
                 "actions": [{"type": "readonly", "items": ["Notes"]}]})
        own.save()
        again = RuleSchema(pkg, "ContactBusinessRule")
        meta = json.loads(read(pkg / "Schemas" / "ContactBusinessRule" / "metadata.json").lstrip("﻿"))["MetaData"]["Schema"]
        assert meta["AD1"] == "16be3651-8fe2-4159-8dd0-a803d4683dd3" and meta["AD3"] == "BusinessRule" and len(again.rules) == 1
        assert '"ModifiedOnUtc": "\\/Date(' in read(pkg / "Schemas" / "ContactBusinessRule" / "descriptor.json")
        repl = RuleSchema.create(pkg, "Account", parent_uid="11111111-1111-1111-1111-111111111111", target_uid="25d7c1ab-1de0-4501-b402-02e0e5a72d6e", kind="entity")
        assert repl.replacing and repl.rules == []
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_command_line():
    import contextlib
    import io
    sys.path.insert(0, str(HERE.parent))
    import rules
    tmp = copy()
    try:
        pkg, spec = tmp / "UsrPkg", tmp / "rule.json"
        spec.write_text(json.dumps({"caption": "Comment required when active", "conditions": [{"left": "UsrIsActive", "op": "equal", "value": True}],
                                    "actions": [{"type": "required", "items": ["UsrComment"]}]}), encoding="utf-8")
        meta = pkg / "Schemas" / "UsrPkgBusinessRule" / "metadata.json"
        before = read(meta)
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            assert rules.main(["add", str(pkg), "UsrPkg", "--spec", str(spec), "--dry-run"]) == 0
        assert "Comment required when active" in out.getvalue() and read(meta) == before
        with contextlib.redirect_stdout(io.StringIO()):
            assert rules.main(["add", str(pkg), "UsrPkgBusinessRule", "--spec", str(spec)]) == 0  # the addon name works too
            assert rules.main(["disable", str(pkg), "UsrPkg", "Comment required when active"]) == 0
        with contextlib.redirect_stderr(io.StringIO()):
            assert rules.main(["remove-base", str(pkg), "UsrPkg", "34a9fedf-e4d8-f6e1-cb04-2e74816d4502"]) == 2  # own addon: refused
        assert RuleSchema(pkg, "UsrPkgBusinessRule").rule("Comment required when active")["BR4"] is False
        # the first rule of a target creates its addon, as the designer does - except under --dry-run
        shutil.rmtree(pkg / "Schemas" / "UsrPkgBusinessRule")
        shutil.rmtree(pkg / "Resources" / "UsrPkgBusinessRule.Addon")
        with contextlib.redirect_stderr(io.StringIO()):
            assert rules.main(["add", str(pkg), "UsrPkg", "--spec", str(spec), "--dry-run"]) == 2
        assert not (pkg / "Schemas" / "UsrPkgBusinessRule").exists()
        with contextlib.redirect_stdout(io.StringIO()):
            assert rules.main(["add", str(pkg), "UsrPkg", "--spec", str(spec)]) == 0
        assert RuleSchema(pkg, "UsrPkgBusinessRule").rule("Comment required when active").get("BR4", True) is True
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_the_new_schema_is_stamped_with_the_projects_platform_version():
    """S52-T04: --project stamps environment.platformVersion (padded to four parts), --version beats it, none keeps the default."""
    import contextlib, io, json, shutil, tempfile
    import rules
    tmp = Path(tempfile.mkdtemp())
    try:
        project = tmp / "project.json"
        project.write_text(json.dumps({"environment": {"platformVersion": "8.3.2"}}), encoding="utf-8")
        stamps = []
        for extra in (["--project", str(project)], ["--project", str(project), "--version", "8.3.4.2753"]):
            pkg = tmp / f"p{len(stamps)}" / "UsrPkg"
            shutil.copytree(FIXTURES, pkg)
            with contextlib.redirect_stdout(io.StringIO()):
                assert rules.main(["new", str(pkg), "Contact", "--target-uid", "16be3651-8fe2-4159-8dd0-a803d4683dd3", "--kind", "entity"] + extra) == 0
            props = json.loads((pkg / "Schemas" / "ContactBusinessRule" / "properties.json").read_text(encoding="utf-8-sig"))["Properties"]
            stamps.append(props["CreatedInVersion"])
        assert stamps == ["8.3.2.0", "8.3.4.2753"], stamps
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_new_discovers_project_version_or_warns_about_the_default():
    import contextlib
    import io
    import rules

    warning = "warning: CreatedInVersion 8.2.3.1351 - pass --project <project.json> for the site's version\n"
    for location, version, expected_warning in (
        (None, "8.2.3.1351", ""),
        ("workspace", "8.3.2.0", ""),
        ("parent", "8.3.2.0", ""),
    ):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            workspace = root / "workspace"
            pkg = workspace / "packages" / "UsrPkg"
            shutil.copytree(FIXTURES, pkg)
            if location:
                folder = workspace if location == "workspace" else root
                (folder / "project.json").write_text('{"environment": {"platformVersion": "8.3.2"}}', encoding="utf-8")
            err = io.StringIO()
            with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(err):
                assert rules.main(["new", str(pkg), "UsrShipment", "--target-uid",
                                   "5d2a1c3e-0000-4000-8000-000000000001", "--kind", "entity"]) == 0
            addon = pkg / "Schemas" / "UsrShipmentBusinessRule"
            props = json.loads((addon / "properties.json").read_text(encoding="utf-8-sig"))["Properties"]
            assert props["CreatedInVersion"] == version
            assert err.getvalue() == (expected_warning if location else warning)


def test_lookup_value_resolved_from_package_binding():
    """S58-T05: a lookup value written as a quoted Name resolves from the package's data binding and renders as Name (Id)."""
    import contextlib
    import io
    sys.path.insert(0, str(HERE.parent))
    import rules
    from creatio_schemas import DataBinding, EntitySchema, Workspace

    id_new = "5d2a1c3e-0000-4000-8000-000000000001"
    id_cancelled = "5d2a1c3e-0000-4000-8000-000000000002"
    id_dup = "5d2a1c3e-0000-4000-8000-000000000003"
    id_other = "5d2a1c3e-0000-4000-8000-000000000009"

    tmp = copy()
    try:
        pkg = tmp / "UsrPkg"
        EntitySchema.create(pkg, "UsrOrderStatus", "Order status", parent="BaseLookup", cultures=["en-US"])
        Workspace.forget(tmp)
        ent = EntitySchema(pkg, "UsrPkg")
        ent.add_column("UsrStatus", "Lookup", "Status", ref="UsrOrderStatus")
        ent.save()
        # bind UsrOrderStatus under a different folder name (UsrStatus), matching the objects fixture's shape (Id + localized Name/Description)
        binding = DataBinding.create(
            pkg, "UsrStatus", "UsrOrderStatus", ["Id"],
            [{"Id": id_new, "Name": "New", "Description": ""},
             {"Id": id_cancelled, "Name": "Cancelled", "Description": ""}],
            cultures=["en-US"],
        )
        # expose UsrStatus on the page too so page rules resolve through PDS -> UsrPkg.UsrStatus -> UsrOrderStatus
        page_js = pkg / "Schemas" / "UsrTests_FormPage" / "UsrTests_FormPage.js"
        page_text = read(page_js)
        page_js.write_text(
            page_text.replace(
                '"UsrAccount": {\r\n\t\t\t\t\t"modelConfig": {\r\n\t\t\t\t\t\t"path": "PDS.UsrAccount"\r\n\t\t\t\t\t}\r\n\t\t\t\t},',
                '"UsrAccount": {\r\n\t\t\t\t\t"modelConfig": {\r\n\t\t\t\t\t\t"path": "PDS.UsrAccount"\r\n\t\t\t\t\t}\r\n\t\t\t\t},\r\n\t\t\t\t"UsrStatus": {\r\n\t\t\t\t\t"modelConfig": {\r\n\t\t\t\t\t\t"path": "PDS.UsrStatus"\r\n\t\t\t\t\t}\r\n\t\t\t\t},',
            ),
            encoding="utf-8",
            newline="",
        )
        Workspace.forget(tmp)

        # 1. Entity rule: quoted Name in `when`, JSON condition, and `set` action compile to the row's Id
        rs = RuleSchema(pkg, "UsrPkgBusinessRule")
        by_name = rs.add({"caption": "Lock cancelled", "when": 'UsrStatus = "Cancelled"',
                          "actions": [{"type": "readonly", "items": ["UsrAmount"]}]})[0]
        bco2 = by_name["BR1"][0]["BRC1"]["BGC2"][0]["BCO2"]
        assert bco2["BRE1"] == "Lookup" and bco2["BRE3"] == "UsrOrderStatus" and bco2["BVE1"] == id_cancelled

        by_set = rs.add({"caption": "Reset to new", "conditions": [{"left": "UsrStatus", "op": "equal", "value": "Cancelled"}],
                         "actions": [{"type": "set", "values": {"UsrStatus": "New"}}]})[0]
        assert by_set["BR1"][0]["BRC1"]["BGC2"][0]["BCO2"]["BVE1"] == id_cancelled
        assert by_set["BR1"][0]["BRC2"][0]["BSVS1"][0]["BRA3"]["BVE1"] == id_new

        # 2. A GUID still compiles as today (both bound and unbound lookups)
        by_guid = rs.add({"caption": "By guid", "when": f"UsrStatus = {id_new}; UsrContactLookup = {id_other}",
                          "actions": [{"type": "required", "items": ["UsrComment"]}]})[0]
        assert [c["BCO2"]["BVE1"] for c in by_guid["BR1"][0]["BRC1"]["BGC2"]] == [id_new, id_other]

        # 3. inspect / describe prints resolved lookup values as <Name> (<Id>) and leaves unbound GUIDs as before
        described = rs.describe()
        assert f"when UsrStatus = Cancelled ({id_cancelled})" in described, described
        assert f"then set UsrStatus = New ({id_new})" in described, described
        assert f'UsrContactLookup = "{id_other}" (Contact)' in described, described
        rs.save()

        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            assert rules.main(["inspect", str(pkg), "UsrPkg"]) == 0
        assert f"when UsrStatus = Cancelled ({id_cancelled})" in out.getvalue()

        # 4. Page rule: PDS.UsrStatus -> UsrPkg column S4 -> UsrOrderStatus binding
        prs = RuleSchema(pkg, "UsrTests_FormPageBusinessRule")
        page_rule = prs.add({"caption": "Hide on cancelled", "when": 'PDS.UsrStatus = "Cancelled"',
                             "actions": [{"type": "hide", "items": ["UsrDate"]}]})[0]
        assert page_rule["BR1"][0]["BRC1"]["BGC2"][0]["BCO2"]["BVE1"] == id_cancelled
        assert f"when UsrStatus = Cancelled ({id_cancelled})" in prs.describe()

        # 5. Unknown name fails with the exact error message and exit code 1
        spec_bad = tmp / "bad.json"
        spec_bad.write_text(json.dumps({"when": 'UsrStatus = "Unknown"',
                                        "actions": [{"type": "readonly", "items": ["UsrAmount"]}]}), encoding="utf-8")
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            assert rules.main(["add", str(pkg), "UsrPkg", "--spec", str(spec_bad)]) == 1
        expected = "lookup value \"Unknown\" not found in the package's binding of UsrOrderStatus (rows: New, Cancelled)"
        assert expected in err.getvalue(), err.getvalue()

        # 6. Lookup with no binding in the package fails with (rows: none) and exit code 1
        spec_nobind = tmp / "nobind.json"
        spec_nobind.write_text(json.dumps({"when": 'UsrContactLookup = "Alice"',
                                           "actions": [{"type": "readonly", "items": ["UsrAmount"]}]}), encoding="utf-8")
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            assert rules.main(["add", str(pkg), "UsrPkg", "--spec", str(spec_nobind)]) == 1
        assert "lookup value \"Alice\" not found in the package's binding of Contact (rows: none)" in err.getvalue(), err.getvalue()

        # 7. Non-localized binding (Name directly in data.json) resolves too
        EntitySchema.create(pkg, "UsrPriority", "Priority", parent="BaseLookup", cultures=["en-US"])
        Workspace.forget(tmp)
        ent = EntitySchema(pkg, "UsrPkg")
        ent.add_column("UsrPriority", "Lookup", "Priority", ref="UsrPriority")
        ent.save()
        plain = DataBinding.create(pkg, "UsrPriority", "UsrPriority", ["Id"], [], columns=["Name"], cultures=["en-US"])
        shutil.rmtree(plain.dir / "Localization")
        plain = DataBinding(pkg, "UsrPriority")
        plain.add_row({"Id": id_other, "Name": "High"})
        plain.save()
        Workspace.forget(tmp)
        rs_plain = RuleSchema(pkg, "UsrPkgBusinessRule")
        r_plain = rs_plain.add({"caption": "High priority", "when": 'UsrPriority = "High"',
                                "actions": [{"type": "required", "items": ["UsrComment"]}]})[0]
        assert r_plain["BR1"][0]["BRC1"]["BGC2"][0]["BCO2"]["BVE1"] == id_other
        assert f"when UsrPriority = High ({id_other})" in rs_plain.describe()

        # 8. Two rows with the same name fail with an error naming both Ids and exit code 1
        binding.add_row({"Id": id_dup, "Name": "Cancelled", "Description": ""})
        binding.save()
        spec_dup = tmp / "dup.json"
        spec_dup.write_text(json.dumps({"when": 'UsrStatus = "Cancelled"',
                                        "actions": [{"type": "readonly", "items": ["UsrAmount"]}]}), encoding="utf-8")
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            assert rules.main(["add", str(pkg), "UsrPkg", "--spec", str(spec_dup)]) == 1
        assert id_cancelled in err.getvalue() and id_dup in err.getvalue(), err.getvalue()
    finally:
        Workspace.forget(tmp)
        shutil.rmtree(tmp, ignore_errors=True)


def test_to_case_emits_blocks_both_halves_stops_and_skipped():
    """S59-T04: required on status, hide on boolean, set on amount -> both halves; filter / sys / missing element -> stop; disabled -> skipped."""
    from creatio_schemas import DataBinding, EntitySchema, PageSchema, Workspace
    from creatio_schemas.rules.cases import rules_case

    id_new = "5d2a1c3e-0000-4000-8000-000000000001"
    id_cancelled = "5d2a1c3e-0000-4000-8000-000000000002"

    tmp = copy()
    try:
        pkg = tmp / "UsrPkg"
        EntitySchema.create(pkg, "UsrOrderStatus", "Order status", parent="BaseLookup", cultures=["en-US"])
        Workspace.forget(tmp)
        ent = EntitySchema(pkg, "UsrPkg")
        ent.add_column("UsrStatus", "Lookup", "Status", ref="UsrOrderStatus")
        ent.save()
        DataBinding.create(
            pkg, "UsrStatus", "UsrOrderStatus", ["Id"],
            [{"Id": id_new, "Name": "New", "Description": ""},
             {"Id": id_cancelled, "Name": "Cancelled", "Description": ""}],
            cultures=["en-US"],
        )
        Workspace.forget(tmp)
        page = PageSchema(pkg, "UsrTests_FormPage")
        page.add_field("UsrStatus")
        page.save()
        Workspace.forget(tmp)

        # Page rules: required on status lookup, hide on boolean, readonly on or-condition, and one disabled rule
        prs = RuleSchema(pkg, "UsrTests_FormPageBusinessRule")
        for existing in list(prs.rules):
            prs.remove(existing["UId"])
        r_req = prs.add({"caption": "Comment required on cancelled", "when": 'PDS.UsrStatus = "Cancelled"',
                         "actions": [{"type": "required", "items": ["UsrComment"]}]})[0]
        r_hide = prs.add({"caption": "Hide date when inactive", "when": "PDS.UsrIsActive = false",
                          "actions": [{"type": "hide", "items": ["UsrDate"]}]})[0]
        r_dis = prs.add({"caption": "Disabled page rule", "enabled": False, "when": "PDS.UsrIsActive = true",
                         "actions": [{"type": "readonly", "items": ["UsrName"]}]})[0]
        prs.save()

        page_text, page_stops, page_schema = rules_case(pkg, "UsrTests_FormPage")
        assert page_schema == "UsrTests_FormPage" and page_stops == [], page_stops
        lines = page_text.splitlines()
        assert lines[0] == "use Supervisor" and lines[1] == "open UsrTestsForm"
        assert f"# rule {r_req['BR3']} ({r_req['UId']}, layer UsrPkg): when UsrStatus = Cancelled ({id_cancelled}) then required: UsrComment" in lines
        assert 'set UsrStatus "Cancelled"' in lines and "check UsrComment is required" in lines
        assert 'set UsrStatus "New"' in lines and "check UsrComment is not required" in lines
        assert f"# rule {r_hide['BR3']} ({r_hide['UId']}, layer UsrPkg): when UsrIsActive = false then hide: UsrDate" in lines
        assert 'set UsrIsActive "false"' in lines and "check UsrDate is not shown" in lines
        assert 'set UsrIsActive "true"' in lines and "check UsrDate is shown" in lines
        assert f"# skipped {r_dis['BR3']} ({r_dis['UId']}, layer UsrPkg): disabled" in lines
        assert lines[-2:] == ["click BackButton no-answer", 'answer "Don\'t save"']

        # Entity rules: required on status, set on amount (> 100), filter-lookup, static-filter, sys: condition, disabled rule
        ers = RuleSchema(pkg, "UsrPkgBusinessRule")
        for existing in list(ers.rules):
            if not existing.get("BR5"):
                ers.remove(existing["UId"])
        er_req = ers.add({"caption": "Comment required on cancelled", "when": 'UsrStatus = "Cancelled"',
                          "actions": [{"type": "required", "items": ["UsrComment"]}]})[0]
        er_set = ers.add({"caption": "Note when amount > 100", "when": "UsrAmount > 100",
                          "actions": [{"type": "set", "values": {"UsrComment": "big"}}]})[0]
        er_flt = ers.add({"caption": "Filter contact", "actions": [{"type": "filter-lookup", "column": "UsrContactLookup",
                          "by": "Account", "source": "UsrAccount", "column_ref": "Contact", "source_ref": "Account"}]})[0]
        er_sflt = ers.add({"caption": "Static filter", "actions": [{"type": "static-filter", "column": "UsrAccount", "filter": {"items": {}}}]})[0]
        er_sys = ers.add({"caption": "Owner is current user", "when": "UsrContactLookup = sys:CurrentUserContact",
                          "actions": [{"type": "readonly", "items": ["UsrComment"]}]})[0]
        er_dis = ers.add({"caption": "Disabled entity rule", "enabled": False, "when": "UsrNumber <= 5",
                          "actions": [{"type": "readonly", "items": ["UsrDate"]}]})[0]
        ers.save()

        ent_text, ent_stops, ent_page = rules_case(pkg, "UsrPkg")
        assert ent_page == "UsrTests_FormPage"
        elines = ent_text.splitlines()
        assert f"# rule {er_req['BR3']} ({er_req['UId']}, layer UsrPkg):" in "\n".join(elines)
        assert 'set UsrStatus "Cancelled"' in elines and "check UsrComment is required" in elines
        assert 'set UsrStatus "New"' in elines and "check UsrComment is not required" in elines
        assert f"# rule {er_set['BR3']} ({er_set['UId']}, layer UsrPkg): when UsrAmount > 100 then set UsrComment = \"big\"" in elines
        assert 'set UsrAmount "101"' in elines and 'check-value UsrComment eq "big"' in elines
        assert 'set UsrAmount "100"' in elines and "clear UsrComment" in elines and 'check-value UsrComment ne "big"' in elines
        assert elines.count("# stop: filter rules need a lookup window step - edit") == 2
        assert "# stop: condition on UsrContactLookup uses sys:CurrentUserContact - edit" in elines
        assert f"# skipped {er_dis['BR3']} ({er_dis['UId']}, layer UsrPkg): disabled" in elines
        assert not any("Autogenerated_" in l for l in elines)
        assert len(ent_stops) == 3 and any(er_flt["BR3"] in s for s in ent_stops) and any(er_sflt["BR3"] in s for s in ent_stops) and any(er_sys["BR3"] in s for s in ent_stops)

        # Missing condition element in a custom --page-file -> # stop line naming the column
        minimal_page = {"name": "MiniForm", "elements": [{"code": "UsrComment", "type": "Text", "label": "Comment"}]}
        min_text, min_stops, _ = rules_case(pkg, "UsrTests_FormPage", page_file=minimal_page)
        assert "open MiniForm" in min_text.splitlines()
        assert "# stop: condition column UsrStatus has no element on MiniForm - edit" in min_text.splitlines()
        assert any("UsrStatus" in s for s in min_stops)
    finally:
        Workspace.forget(tmp)
        shutil.rmtree(tmp, ignore_errors=True)


def test_to_case_folds_layers_resolves_site_lookup_and_runs_cli():
    """S59-T04: replacing addon edits (disable/remove/add) fold in order, site lookup resolves with --env, and CLI writes --out."""
    import base64
    import contextlib
    import hashlib
    import io
    sys.path.insert(0, str(HERE.parent))
    import rules as rules_cli
    from creatio_schemas import EntitySchema, Workspace
    from creatio_schemas.files import dump_json, write_text
    from creatio_schemas.rules.cases import folded_rules, rules_case

    id_open = "5d2a1c3e-0000-4000-8000-000000000011"
    id_closed = "5d2a1c3e-0000-4000-8000-000000000012"

    tmp = copy()
    try:
        base_pkg = tmp / "UsrPkg"
        ext_pkg = tmp / "UsrExt"
        base_desc = json.loads((base_pkg / "descriptor.json").read_text(encoding="utf-8-sig"))["Descriptor"]
        write_text(ext_pkg / "descriptor.json", dump_json({"Descriptor": {
            "UId": "5d2a1c3e-0000-4000-8000-000000000099", "Name": "UsrExt",
            "DependsOn": [{"UId": base_desc["UId"], "Name": "UsrPkg"}],
        }}), True)
        base_addon = RuleSchema(base_pkg, "UsrTests_FormPageBusinessRule")
        base_uid = base_addon.descriptor.data["UId"]
        r_hide, r_req = base_addon.rules[0], base_addon.rules[1]

        repl = RuleSchema.create(ext_pkg, "UsrTests_FormPage", parent_uid=base_uid, target_uid=base_addon.target_uid, kind="page")
        repl.set_enabled(r_hide["UId"], False)  # disable base rule 1
        repl.remove_base(r_req["UId"])          # remove base rule 2
        r_new = repl.add({"caption": "Readonly comment when number < 10", "when": "PDS.UsrNumber < 10",
                          "actions": [{"type": "readonly", "items": ["UsrComment"]}]})[0]
        repl.save()
        Workspace.forget(tmp)

        folded, kind, target_name = folded_rules(tmp, "UsrTests_FormPage")
        assert kind == "page" and target_name == "UsrTests_FormPage"
        assert [(f.uid, f.layer, f.enabled) for f in folded] == [
            (r_hide["UId"], "UsrPkg", False),
            (r_new["UId"], "UsrExt", True),
        ]

        # CLI stdout and --out folder
        out_buf = io.StringIO()
        with contextlib.redirect_stdout(out_buf):
            assert rules_cli.main(["to-case", str(ext_pkg), "UsrTests_FormPage"]) == 0
        stdout_text = out_buf.getvalue()
        assert f"# skipped {r_hide['BR3']} ({r_hide['UId']}, layer UsrPkg): disabled" in stdout_text
        assert r_req["UId"] not in stdout_text
        assert f"# rule {r_new['BR3']} ({r_new['UId']}, layer UsrExt):" in stdout_text
        assert 'set UsrNumber "9"' in stdout_text and "check UsrComment is readonly" in stdout_text
        assert 'set UsrNumber "10"' in stdout_text and "check UsrComment is not readonly" in stdout_text

        out_dir = tmp / "cases_out"
        with contextlib.redirect_stdout(io.StringIO()):
            assert rules_cli.main(["to-case", str(ext_pkg), "UsrTests_FormPage", "--out", str(out_dir)]) == 0
        written = out_dir / "UsrTests_FormPage-rules.act"
        assert written.is_file() and written.read_text(encoding="utf-8") == stdout_text

        # Site-only base rule layer + lookup value resolved through env.odata
        base_meta_bytes = (base_pkg / "Schemas" / "UsrTests_FormPageBusinessRule" / "metadata.json").read_bytes()
        shutil.rmtree(base_pkg / "Schemas" / "UsrTests_FormPageBusinessRule")
        shutil.rmtree(base_pkg / "Resources" / "UsrTests_FormPageBusinessRule.Addon")
        EntitySchema.create(base_pkg, "UsrOrderStatus", "Order status", parent="BaseLookup", cultures=["en-US"])
        Workspace.forget(tmp)
        ent = EntitySchema(base_pkg, "UsrPkg")
        ent.add_column("UsrStatus", "Lookup", "Status", ref="UsrOrderStatus")
        ent.save()
        Workspace.forget(tmp)
        ext_rs = RuleSchema(ext_pkg, "UsrTests_FormPageBusinessRule")
        ext_rs.add({"caption": "Comment required on closed",
                    "conditions": [{"left": "UsrStatus", "op": "equal", "value": id_closed, "type": "Lookup", "ref": "UsrOrderStatus"}],
                    "actions": [{"type": "required", "items": ["UsrComment"]}]})
        ext_rs.save()
        page_file = tmp / "UsrTestsForm.json"
        page_file.write_text(json.dumps({
            "name": "UsrTestsForm",
            "elements": [
                {"code": "UsrNumber", "type": "Integer", "label": "Number"},
                {"code": "UsrStatus", "type": "Lookup", "label": "Status"},
                {"code": "UsrComment", "type": "Text", "label": "Comment"},
                {"code": "UsrIsActive", "type": "Boolean", "label": "Active"},
                {"code": "UsrDate", "type": "Date", "label": "Date"},
                {"code": "BackButton", "type": "Button", "label": ""},
            ],
        }), encoding="utf-8")

        class FakeSiteEnv:
            def sql(self, query):
                if "generate_series" in query:
                    return [{"i": "0", "b64": base64.b64encode(base_meta_bytes).decode("ascii"), "md5": hashlib.md5(base_meta_bytes).hexdigest()}]
                if "octet_length" in query and "md5" in query:
                    return [{"id": "site-row-1", "package": "UsrSiteBase", "manager": "AddonSchemaManager", "modifiedOn": "2026-01-01",
                             "size": str(len(base_meta_bytes)), "md5": hashlib.md5(base_meta_bytes).hexdigest()}]
                if 'from "SysSchema" s join "SysPackage" p' in query and "ExtendParent" in query:
                    return [
                        {"package": "UsrSiteBase", "manager": "AddonSchemaManager", "extendParent": "false", "uid": base_uid, "modifiedOn": "2026-01-01"},
                        {"package": "UsrExt", "manager": "AddonSchemaManager", "extendParent": "true", "uid": ext_rs.descriptor.data["UId"], "modifiedOn": "2026-01-02"},
                    ]
                return []

            def odata(self, entity, select=None, filter=None, top=None):
                assert entity == "UsrOrderStatus"
                rows = [{"Id": id_open, "Name": "Open"}, {"Id": id_closed, "Name": "Closed"}]
                if filter and f"Id eq {id_closed}" in filter:
                    return [rows[1]]
                if filter and f"Id ne {id_closed}" in filter:
                    return [rows[0]]
                return rows

        site_text, site_stops, _ = rules_case(ext_pkg, "UsrTests_FormPage", env=FakeSiteEnv(), page_file=page_file)
        assert site_stops == [], site_stops
        assert f"# skipped {r_hide['BR3']} ({r_hide['UId']}, layer UsrSiteBase): disabled" in site_text
        assert 'set UsrStatus "Closed"' in site_text and 'set UsrStatus "Open"' in site_text
        assert "check UsrComment is required" in site_text and "check UsrComment is not required" in site_text
    finally:
        Workspace.forget(tmp)
        shutil.rmtree(tmp, ignore_errors=True)


def test_analyze_rule_layers_folds_repeated_edits_with_one_definition():
    from creatio_schemas.rules import DiffStorage, analyze_rule_layers

    uid = "5d2a1c3e-0000-4000-8000-000000000001"
    path = f'MetaData.Schema.AD4.BRS1.["{uid}"]'
    definition = DiffStorage('+ MetaData.Schema.AD4.BRS1 ' + json.dumps({"UId": uid, "BR3": "UsrRule"}))
    patch_b = DiffStorage(f'= {path}.BR3 "UsrFirst"')
    patch_c = DiffStorage(f'= {path}.BR3 "UsrSecond"\r\n- {path}.BR2')
    patch_d = DiffStorage(f'= {path}.BR3 "UsrThird"')
    patches = [("UsrB", patch_b), ("UsrC", patch_c), ("UsrD", patch_d)]
    analysis = analyze_rule_layers([("UsrA", definition), *patches])
    assert analysis["conflicts"] == []
    assert analysis["patch_folds"] == {uid: ("UsrA", ["UsrB", "UsrC", "UsrD"])}
    analysis = analyze_rule_layers(patches)
    assert analysis["patch_folds"] == {}
    assert analysis["conflicts"] == [f"conflict rule {uid} line {path}.BR3: UsrB, UsrC and UsrD"]
    analysis = analyze_rule_layers([("UsrA", definition), ("UsrB", definition), *patches[1:]])
    assert analysis["patch_folds"] == {}
    assert analysis["conflicts"] == [f"conflict rule {uid}: UsrA and UsrB"]


def test_analyze_rule_layers_distinguishes_a_definition_from_an_edit_before_removal():
    from creatio_schemas.rules import DiffStorage, analyze_rule_layers

    uid = "5d2a1c3e-0000-4000-8000-000000000001"
    path = f'MetaData.Schema.AD4.BRS1.["{uid}"]'
    definition = DiffStorage('+ MetaData.Schema.AD4.BRS1 ' + json.dumps({"UId": uid, "BR3": "UsrRule"}))
    edit = DiffStorage(f'= {path}.BR3 "UsrFirst"')
    removal = DiffStorage(f"- {path}")
    assert analyze_rule_layers([("UsrA", definition), ("UsrC", removal)])["conflicts"] == []
    assert analyze_rule_layers([("UsrA", definition), ("UsrB", edit), ("UsrC", removal)])["conflicts"] == [
        f"conflict rule {uid} (removed in UsrC, edited in UsrB): UsrC and UsrB"
    ]
    assert analyze_rule_layers([("UsrC", removal), ("UsrA", definition)])["conflicts"] == [
        f"conflict rule {uid} (removed in UsrC, edited in UsrA): UsrC and UsrA"
    ]


def test_merge_rule_layers_folds_diffs_resolves_br4_and_stops_on_conflicts():
    from creatio_schemas.files import CRLF, dump_json
    from creatio_schemas.rules import DiffStorage, OwnStorage, analyze_rule_layers, merge_rule_layers

    base_r1 = "5d2a1c3e-0000-4000-8000-000000000301"
    base_r2 = "5d2a1c3e-0000-4000-8000-000000000302"
    base_r3 = "5d2a1c3e-0000-4000-8000-000000000303"
    base_r4 = "5d2a1c3e-0000-4000-8000-000000000304"
    own_a = "5d2a1c3e-0000-4000-8000-000000000311"
    own_b = "5d2a1c3e-0000-4000-8000-000000000312"
    pkg_a = "5d2a1c3e-0000-4000-8000-000000000011"
    pkg_b = "5d2a1c3e-0000-4000-8000-000000000012"
    case_id = "5d2a1c3e-0000-4000-8000-000000000320"
    act_1 = "5d2a1c3e-0000-4000-8000-000000000321"
    act_2 = "5d2a1c3e-0000-4000-8000-000000000322"

    def head(uid, pkg, version="8.2.3.1351"):
        return [
            f'= MetaData.Schema.UId "{uid}"',
            f'= MetaData.Schema.A5 "{pkg}"',
            f'= MetaData.Schema.B6 "{pkg}"',
            "+ MetaData.Schema.B7 true",
            f'= MetaData.Schema.B8 "{version}"',
            '= MetaData.Schema.AD5 "5d2a1c3e-0000-4000-8000-000000000300"',
        ]

    rule_a = {"JI0": "Terrasoft.Core.BusinessRules.BusinessRule", "UId": own_a, "BR1": [], "BR2": [], "BR3": "BusinessRule_a000311"}
    rule_b = {"JI0": "Terrasoft.Core.BusinessRules.BusinessRule", "UId": own_b, "BR1": [], "BR2": [], "BR3": "BusinessRule_b000312"}

    s_a = DiffStorage(CRLF.join(head("5d2a1c3e-0000-4000-8000-00000000030a", pkg_a, "8.2.3.1351") + [
        "+ MetaData.Schema.AD4.BRS1 " + dump_json(rule_a),
        f'+ MetaData.Schema.AD4.BRS1.["{base_r1}"].BR4 false',
        f'+ MetaData.Schema.AD4.BRS1.["{base_r4}"].BR4 false',
        f'+ MetaData.Schema.AD4.BRS1.["{base_r2}"].BR1.["{case_id}"].BRC2 ' + dump_json({"UId": act_1, "BRA4": "UsrA"}),
        f'~ MetaData.Schema.AD4.BRS1 ["{base_r1}","{base_r2}","{base_r3}","{own_a}"]',
    ]))
    s_b = DiffStorage(CRLF.join(head("5d2a1c3e-0000-4000-8000-00000000030b", pkg_b, "8.3.2.4199") + [
        "+ MetaData.Schema.AD4.BRS1 " + dump_json(rule_b),
        f'+ MetaData.Schema.AD4.BRS1.["{own_a}"].BR4 false',
        f'= MetaData.Schema.AD4.BRS1.["{base_r1}"].BR4 true',
        f'- MetaData.Schema.AD4.BRS1.["{base_r4}"].BR4',
        f'+ MetaData.Schema.AD4.BRS1.["{base_r2}"].BR1.["{case_id}"].BRC2 ' + dump_json({"UId": act_2, "BRA4": "UsrB"}),
        f'- MetaData.Schema.AD4.BRS1.["{base_r3}"]',
    ]))

    merged_text, notes, stops = merge_rule_layers([("UsrA", s_a), ("UsrB", s_b)], 0, pkg_a)
    assert not stops, stops
    assert any(f"rule {base_r1} enabled: UsrB's state (enabled) wins over UsrA (disabled)" == n for n in notes), notes
    assert any(f"rule {base_r4} enabled: UsrB's state (enabled) wins over UsrA (disabled)" == n for n in notes), notes
    assert any(f"rule {own_a} enabled: UsrB's state (disabled) wins over UsrA (enabled)" == n for n in notes), notes
    st = DiffStorage(merged_text)
    assert st.render() == merged_text  # byte-identical round-trip
    assert st.version == "8.3.2.4199"  # max version kept
    assert [r["UId"] for r in st.rules] == [own_a, own_b]
    assert st.rules[0].get("BR4") is False  # upper layer's BR4 applied to lower layer's own rule
    assert f'+ MetaData.Schema.AD4.BRS1.["{base_r1}"].BR4 true' in merged_text
    assert f'["{base_r4}"].BR4' not in merged_text  # + false followed by - cancels cleanly
    assert f'- MetaData.Schema.AD4.BRS1.["{base_r3}"]' in merged_text
    assert act_1 in merged_text and act_2 in merged_text
    order_op = next(o for o in st.ops if o[0] == "~" and o[1] == "MetaData.Schema.AD4.BRS1")
    order_uids = json.loads(order_op[2])
    assert own_a in order_uids and own_b in order_uids and base_r3 not in order_uids, order_uids

    # A whole add-on can be the target, but it cannot supply a missing rule or move into a diff.
    own_st = OwnStorage(dump_json({"MetaData": {"Schema": {"AD4": {"BRS1": []}}}}))
    whole_layers = [("UsrA", own_st), ("UsrB", s_b)]
    _, _, missing_stops = merge_rule_layers(whole_layers, 0, pkg_a)
    assert missing_stops and all("own add-on does not hold it" in stop for stop in missing_stops), missing_stops
    _, _, whole_stops = merge_rule_layers(whole_layers, 1, pkg_b)
    assert whole_stops and "whole schema" in whole_stops[0], whole_stops

    # Same-line base-rule edit conflict: scalar edit, duplicate add item UId, and sub-item remove vs edit
    e1 = DiffStorage(CRLF.join(head("5d2a1c3e-0000-4000-8000-00000000030c", pkg_a) + [
        f'= MetaData.Schema.AD4.BRS1.["{base_r2}"].BR1.["{case_id}"].BRC2.["{act_1}"].BRA4 "UsrOne"',
        f'+ MetaData.Schema.AD4.BRS1.["{base_r2}"].BR1.["{case_id}"].BRC2 ' + dump_json({"UId": act_2, "BRA4": "UsrX"}),
        f'- MetaData.Schema.AD4.BRS1.["{base_r1}"].BR1.["{case_id}"].BRC2.["{act_1}"]',
    ]))
    e2 = DiffStorage(CRLF.join(head("5d2a1c3e-0000-4000-8000-00000000030d", pkg_b) + [
        f'= MetaData.Schema.AD4.BRS1.["{base_r2}"].BR1.["{case_id}"].BRC2.["{act_1}"].BRA4 "UsrTwo"',
        f'+ MetaData.Schema.AD4.BRS1.["{base_r2}"].BR1.["{case_id}"].BRC2 ' + dump_json({"UId": act_2, "BRA4": "UsrY"}),
        f'= MetaData.Schema.AD4.BRS1.["{base_r1}"].BR1.["{case_id}"].BRC2.["{act_1}"].BRA4 "UsrZ"',
    ]))
    res = analyze_rule_layers([("UsrA", e1), ("UsrB", e2)])
    assert len(res["conflicts"]) == 3, res["conflicts"]
    assert any(f'conflict rule {base_r2} line MetaData.Schema.AD4.BRS1.["{base_r2}"].BR1.["{case_id}"].BRC2.["{act_1}"].BRA4: UsrA and UsrB' == c for c in res["conflicts"])
    assert any(f'conflict rule {base_r2} line MetaData.Schema.AD4.BRS1.["{base_r2}"].BR1.["{case_id}"].BRC2 (UId {act_2}): UsrA and UsrB' == c for c in res["conflicts"])
    assert any(f'conflict rule {base_r1} line MetaData.Schema.AD4.BRS1.["{base_r1}"].BR1.["{case_id}"].BRC2.["{act_1}"]: UsrA and UsrB' == c for c in res["conflicts"])


def contract_package(root: Path, version="8.3.2.4199") -> Path:
    package = root / "packages" / "UsrPkg"
    shutil.copytree(FIXTURES, package)
    (root / "project.json").write_text(json.dumps({"environment": {"platformVersion": version}}), encoding="utf-8")
    entity = EntitySchema.create(package, "UsrContract", "Contract")
    for column, kind in (("UsrAmount", "Integer"), ("UsrOwner", "Lookup"),
                         ("UsrActive", "Boolean"), ("UsrStartDate", "Date"), ("UsrNumber", "ShortText")):
        entity.add_column(column, kind, ref="Contact" if kind == "Lookup" else None)
    entity.add_column("UsrCountry", "Lookup", ref="Country")
    entity.add_column("UsrCity", "Lookup", ref="City")
    entity.save()
    return package


def rules_cli(*args):
    return subprocess.run([sys.executable, str(HERE.parent / "rules.py"), *map(str, args)],
                          capture_output=True, encoding="utf-8")


def package_bytes(package: Path) -> dict:
    return {p.relative_to(package): p.read_bytes() for p in package.rglob("*") if p.is_file()}


CONTRACT_DSL = HERE / "fixtures" / "UsrContract.rules.toon"


def test_apply_builds_and_inspects_the_example():
    with tempfile.TemporaryDirectory() as tmp:
        package = contract_package(Path(tmp))
        result = rules_cli("apply", package, CONTRACT_DSL)
        assert result.returncode == 0, result.stderr
        assert result.stdout.count("+ rule ") == 4, result.stdout
        output = rules_cli("inspect", package, "UsrContract").stdout
        for line in ("when UsrAmount > 1000", "then required: UsrOwner,UsrStartDate", "when UsrOwner is null",
                     "then set UsrOwner = sys:CurrentUserContact", "when UsrActive = false",
                     "then readonly: UsrAmount,UsrStartDate", "then required: UsrNumber"):
            assert line in output, output


def test_apply_uses_the_explicit_project_version():
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        package = contract_package(root, version="8.2.3.1351")
        project = root / "UsrProject.json"
        project.write_text('{"environment": {"platformVersion": "8.3.2.4199"}}', encoding="utf-8")
        result = rules_cli("apply", package, CONTRACT_DSL, "--project", project, "-e", "dev")
        assert result.returncode == 0, result.stderr
        schema = RuleSchema(package, "UsrContractBusinessRule")
        assert schema.version == "8.3.2.4199"
        assert "when UsrAmount > 1000" in schema.describe()


def test_apply_reads_the_site_version_without_a_project():
    from creatio_schemas.rules.apply import apply_file

    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        package = contract_package(root)
        (root / "project.json").unlink()
        before = package_bytes(package)
        for reply, message in (
            ((1, "error"), "could not read the site version"),
            ((0, "info"), "could not read the site version"),
            ((0, "{}"), "did not return the site version"),
        ):
            with patch("creatio_schemas.rules.apply._run_clio", return_value=reply):
                try:
                    apply_file(package, CONTRACT_DSL, workspace=root, dry_run=False, env="dev")
                except ValueError as exc:
                    assert message in str(exc), exc
                else:
                    raise AssertionError("expected a version lookup error")
            assert package_bytes(package) == before

        with patch("creatio_schemas.rules.apply._run_clio",
                   return_value=(0, 'info\n{"coreVersion": "8.3.2.4199"}')) as run:
            lines = apply_file(package, CONTRACT_DSL, workspace=root, dry_run=False, env="dev")
        run.assert_called_once_with(["get-info", "-e", "dev"])
        assert len(lines) == 4
        schema = RuleSchema(package, "UsrContractBusinessRule")
        assert schema.version == "8.3.2.4199"
        assert "when UsrAmount > 1000" in schema.describe()


def test_apply_rerun_keeps_every_byte_and_dry_run_matches():
    with tempfile.TemporaryDirectory() as tmp:
        package = contract_package(Path(tmp))
        before = package_bytes(package)
        preview = rules_cli("apply", package, CONTRACT_DSL, "--dry-run", "-e", "dev")
        assert preview.returncode == 0, preview.stderr
        assert package_bytes(package) == before
        actual = rules_cli("apply", package, CONTRACT_DSL)
        assert actual.returncode == 0 and preview.stdout == actual.stdout, actual.stderr
        after = package_bytes(package)
        rerun = rules_cli("apply", package, CONTRACT_DSL)
        assert rerun.returncode == 0, rerun.stderr
        assert rerun.stdout.count("= rule ") == 4 and "= rule Filter the city" in rerun.stdout, rerun
        assert "note rule " not in rerun.stdout, rerun.stdout
        assert package_bytes(package) == after


def test_apply_filter_matches_add_spec():
    from creatio_schemas.rules.apply import _content, _generated_content

    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        package = contract_package(root)
        equivalent = root / "UsrEquivalent" / package.name
        shutil.copytree(package, equivalent)
        applied = rules_cli("apply", package, CONTRACT_DSL)
        assert applied.returncode == 0, applied.stderr
        created = rules_cli("new", equivalent, "UsrContract", "--project", root / "project.json")
        assert created.returncode == 0, created.stderr
        spec = root / "UsrFilter.json"
        spec.write_text(json.dumps({"caption": "Filter the city", "actions": [
            {"type": "filter-lookup", "column": "UsrCity", "source": "UsrCountry", "by": "Country"}
        ]}), encoding="utf-8")
        added = rules_cli("add", equivalent, "UsrContract", "--spec", spec)
        assert added.returncode == 0, added.stderr

        actual, expected = (RuleSchema(p, "UsrContractBusinessRule") for p in (package, equivalent))
        parent = actual.rule("Filter the city")
        other = expected.rule("Filter the city")
        assert _content(parent["BR1"]) == _content(other["BR1"])
        actual_children = [r for r in actual.rules if r.get("BR5") == parent["UId"]]
        expected_children = [r for r in expected.rules if r.get("BR5") == other["UId"]]
        assert len(actual_children) == len(expected_children) == 2
        action, = parent["BR1"][0]["BRC2"]
        assert all(r["BR6"] == action["UId"] for r in actual_children)
        assert _generated_content(parent, actual_children) == _generated_content(other, expected_children)

        actual.remove(actual_children[0]["UId"])
        actual.save()
        repaired = rules_cli("apply", package, CONTRACT_DSL)
        assert repaired.returncode == 0 and "~ rule Filter the city" in repaired.stdout, repaired
        rerun = rules_cli("apply", package, CONTRACT_DSL)
        assert rerun.returncode == 0 and "= rule Filter the city" in rerun.stdout, rerun


def test_apply_derives_filter_column_from_the_base_cache():
    from creatio_schemas.entity.hierarchy import cache_path

    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        package = contract_package(root)
        target = EntitySchema(package, "UsrContract")
        target.add_column("UsrAccount", "Lookup", ref="Account")
        target.save()
        source = HERE.parent.parent / "objects/tests/fixtures/.creatio-bases/UsrPkg/Account.json"
        cache = cache_path(package, "Account")
        cache.parent.mkdir(parents=True)
        shutil.copyfile(source, cache)
        file = root / CONTRACT_DSL.name
        file.write_text("UsrContract,[PROJ-1]\nUsrFilter,,filter UsrAccount by UsrCountry\n", encoding="utf-8")
        result = rules_cli("apply", package, file)
        assert result.returncode == 0, result.stderr
        schema = RuleSchema(package, "UsrContractBusinessRule")
        assert "filter UsrAccount by UsrAccount.Country = UsrCountry" in schema.describe()


def test_apply_derives_filter_column_from_the_workspace():
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        package = contract_package(root)
        region = EntitySchema.create(package, "UsrRegion", "Region")
        target = EntitySchema(package, "UsrContract")
        target.add_column("UsrRegion", "Lookup", ref="UsrRegion")
        target.save()
        file = root / CONTRACT_DSL.name
        file.write_text("UsrContract,[PROJ-1]\nUsrFilter,,filter UsrRegion by UsrCountry\n", encoding="utf-8")

        result = rules_cli("apply", package, file)
        assert result.returncode == 1 and "UsrRegion has no column that references Country" in result.stderr, result
        region.add_column("UsrCountry", "Lookup", ref="Country")
        region.save()
        result = rules_cli("apply", package, file)
        assert result.returncode == 0, result.stderr
        schema = RuleSchema(package, "UsrContractBusinessRule")
        assert "filter UsrRegion by UsrRegion.UsrCountry = UsrCountry" in schema.describe()

        region.add_column("UsrOtherCountry", "Lookup", ref="Country")
        region.save()
        result = rules_cli("apply", package, file)
        assert result.returncode == 1 and "UsrCountry, UsrOtherCountry" in result.stderr, result
        assert "filter UsrRegion by UsrCountry via <Column>" in result.stderr, result.stderr


def test_apply_updates_one_rule_in_place_and_keeps_rules_absent_from_the_file():
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        package = contract_package(root)
        assert rules_cli("apply", package, CONTRACT_DSL).returncode == 0
        schema = RuleSchema(package, "UsrContractBusinessRule")
        ids = {schema.caption(rule): rule["UId"] for rule in schema.rules}
        file = root / CONTRACT_DSL.name
        file.write_text(CONTRACT_DSL.read_text(encoding="utf-8").replace("> 1000", ">= 1100").rsplit("\n", 3)[0],
                        encoding="utf-8")
        result = rules_cli("apply", package, file)
        assert result.returncode == 0, result.stderr
        assert result.stdout.splitlines() == ["~ rule Amount required for big contracts", "= rule Owner defaults to me",
                                               "note rule Closed contracts are read-only not in the file",
                                               "note rule Filter the city not in the file"]
        schema = RuleSchema(package, "UsrContractBusinessRule")
        assert {schema.caption(rule): rule["UId"] for rule in schema.rules} == ids
        assert "when UsrAmount >= 1100" in schema.describe()


def test_apply_stops_before_writing_on_bad_rows_or_validation_errors():
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        package = contract_package(root, version="8.2.3.1351")
        file = root / CONTRACT_DSL.name
        before = package_bytes(package)
        source = CONTRACT_DSL.read_text(encoding="utf-8")
        for content, message in (
            (source.replace("[PROJ-1]", ""), "row 1: target comment"),
            (source.replace("readonly UsrAmount", "show UsrAmount"), "row 4: action 'show'"),
            (source.replace("readonly UsrAmount", "unknown UsrAmount"), "row 4: unknown action verb"),
            (source.replace("readonly UsrAmount", "filter UsrAmount"), "row 4: use filter <Column> by <Column>"),
            (source.replace(",,filter UsrCity", ",UsrCountry is null,filter UsrCity"), "filter rows have no condition"),
            (source.replace("by UsrCountry via Country", "where UsrCountry is null"),
             "City has no column UsrCountry"),
            (source.replace(" via Country", ""), "City's columns are unknown here - write filter UsrCity by "
             "UsrCountry via <Column> or run objects.py base <package> City --env <env> first"),
            (source.replace("UsrCity by UsrCountry via Country", "UsrAmount by UsrCountry"),
             "both columns must be lookups with known reference schemas"),
            (source.replace("UsrContract,", "UsrShipment,"), "row 1: expected one target kind"),
            (source, "needs Creatio 8.3+"),
        ):
            file.write_text(content, encoding="utf-8")
            result = rules_cli("apply", package, file)
            assert result.returncode == 1 and "stop: " in result.stderr and message in result.stderr, result
            assert package_bytes(package) == before


def test_apply_page_actions_and_set_value_spellings():
    from creatio_schemas.rules.apply import _actions
    from creatio_schemas.rules.builder import RuleBuilder
    from creatio_schemas.rules.model import RuleContext

    builder = RuleBuilder("entity", RuleContext({}), None)
    assert _actions("set UsrA=attr:UsrB UsrB=setting:UsrValue UsrC=12.5 UsrD=true UsrE=false UsrF=null "
                    "UsrG='Usr Row' UsrH=UsrText", builder) == [
        {"type": "set", "values": {"UsrA": {"attr": "UsrB"}, "UsrB": {"setting": "UsrValue"},
                                   "UsrC": 12.5, "UsrD": True, "UsrE": False, "UsrF": None,
                                   "UsrG": "Usr Row", "UsrH": "UsrText"}}
    ]
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        package = contract_package(root)
        file = root / "UsrTests_FormPage.rules.toon"
        file.write_text("UsrTests_FormPage,[PROJ-1]\nUsrRule,,show UsrElement | hide UsrOtherElement\n", encoding="utf-8")
        result = rules_cli("apply", package, file)
        assert result.returncode == 0 and "+ rule UsrRule" in result.stdout, result
        before = package_bytes(package)
        for verb, action in (("set", "set UsrElement=true"), ("filter", "filter UsrCity by UsrCountry via Country")):
            file.write_text(f"UsrTests_FormPage,[PROJ-1]\nUsrRule,,{action}\n", encoding="utf-8")
            result = rules_cli("apply", package, file)
            assert result.returncode == 1 and f"row 2: action '{verb}'" in result.stderr, result
            assert package_bytes(package) == before


def test_apply_stops_on_every_misspelt_column_and_no_resolve_skips_the_check():
    with tempfile.TemporaryDirectory() as tmp:
        package = contract_package(Path(tmp))
        file = Path(tmp) / "UsrContract.rules.toon"
        before = package_bytes(package)
        file.write_text("UsrContract,[S65-T04] columns\nBig,UsrAmuont > 1,required UsrOwner\n"
                        "Owner,UsrActive = true,readonly UsrNumbr | set UsrOwner=attr:UsrStartDat\n", encoding="utf-8")
        result = rules_cli("apply", package, file, "--dry-run")
        assert result.returncode == 1 and package_bytes(package) == before
        assert "stop: row 2: UsrContract has no column UsrAmuont: did you mean UsrAmount" in result.stderr, result.stderr
        assert "stop: row 3: UsrContract has no column UsrNumbr: did you mean UsrNumber" in result.stderr, result.stderr
        skipped = rules_cli("apply", package, file, "--dry-run", "--no-resolve")
        assert skipped.returncode == 0 and "note columns not checked" in skipped.stdout, skipped
        file.write_text("UsrContract,[S65-T04] columns\nBig,UsrAmount > 1,required UsrOwner\n", encoding="utf-8")
        assert rules_cli("apply", package, file, "--dry-run").returncode == 0


def test_apply_stops_on_an_indented_row_in_a_rules_file():
    with tempfile.TemporaryDirectory() as tmp:
        package = contract_package(Path(tmp))
        file = Path(tmp) / "UsrContract.rules.toon"
        file.write_text("UsrContract,[S65-T04] rules\nBig,UsrAmount > 1,required UsrOwner\n  extra,,hide UsrOwner\n", encoding="utf-8")
        result = rules_cli("apply", package, file, "--dry-run")
        assert result.returncode == 1 and "row 2: indented rows have no meaning in a rules file" in result.stderr, result


def test_apply_static_filter_matches_add_spec_bytes():
    from creatio_schemas import filters
    from creatio_schemas.data.binding import DataBinding
    from creatio_schemas.rules.apply import apply_file
    sys.path.insert(0, str(HERE.parent))
    import rules as cli

    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        package = contract_package(root)
        EntitySchema.create(package, "UsrRegion", "Region", parent="BaseLookup", cultures=["en-US"])
        city = EntitySchema.create(package, "UsrCity", "City")
        city.add_column("IsActive", "Boolean")
        city.add_column("UsrRegion", "Lookup", ref="UsrRegion")
        city.save()
        order = EntitySchema(package, "UsrContract")
        order.add_column("UsrLookup", "Lookup", ref="UsrCity")
        order.save()
        north = "5d2a1c3e-0000-4000-8000-000000000001"
        DataBinding.create(package, "UsrRegion", "UsrRegion", ["Id"],
                           [{"Id": north, "Name": "North"}], cultures=["en-US"])
        assert rules_cli("new", package, "UsrContract", "--project", root / "project.json").returncode == 0
        equivalent = root / "UsrEquivalent" / package.name
        shutil.copytree(package, equivalent)
        condition = "IsActive = true; UsrRegion = North"
        file = root / "UsrContract.rules.toon"
        file.write_text(f"UsrContract,[S65-T05]\nUsrRule,,filter UsrLookup where {condition}\n", encoding="utf-8")
        columns = {"IsActive": ("Boolean", None), "UsrRegion": ("Lookup", "UsrRegion")}
        filter_keys = [f"5d2a1c3e-0000-4000-8000-00000000000{i}" for i in (2, 3)]
        rule_keys = [f"5d2a1c3e-0000-4000-8000-00000000000{i}" for i in (4, 5, 6, 7, 8, 9)]
        with patch.object(filters, "uuid") as filter_uuid:
            filter_uuid.uuid4.side_effect = filter_keys
            expected_filter = filters.load(filters.build("UsrCity", condition, columns, lookup=lambda ref, name: (north, name)))
        spec = root / "UsrFilter.json"
        spec.write_text(json.dumps({"caption": "UsrRule", "actions": [
            {"type": "static-filter", "column": "UsrLookup", "filter": expected_filter}
        ]}), encoding="utf-8")
        with patch.object(filters, "uuid") as filter_uuid, patch("creatio_schemas.files.uuid.uuid4", side_effect=rule_keys):
            filter_uuid.uuid4.side_effect = filter_keys
            assert apply_file(package, file, workspace=root, dry_run=False, env=None) == ["+ rule UsrRule"]
        with patch("creatio_schemas.files.uuid.uuid4", side_effect=rule_keys):
            assert cli.main(["add", str(equivalent), "UsrContract", "--spec", str(spec)]) == 0
        metadata = Path("Schemas/UsrContractBusinessRule/metadata.json")
        assert (package / metadata).read_bytes() == (equivalent / metadata).read_bytes()
        actual = RuleSchema(package, "UsrContractBusinessRule")
        assert "static filter on UsrLookup: IsActive = True and UsrRegion = North" in actual.describe()
        before = package_bytes(package)
        assert apply_file(package, file, workspace=root, dry_run=False, env=None) == ["= rule UsrRule"]
        assert package_bytes(package) == before


def test_apply_static_filter_stops_on_unsupported_operands_and_targets():
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        package = contract_package(root)
        file = root / "UsrContract.rules.toon"
        before = package_bytes(package)
        for target, rule, message in (
            ("UsrContract", "UsrCity where Country = sys:CurrentUserCountry",
             "static filter: a system value (sys:...) is not a filter operand; use a constant or a lookup row name"),
            ("UsrContract", "UsrCity where Country = attr:UsrCountry", "use a constant or a lookup row name"),
            ("UsrContract", "UsrCity where ;", "where needs a condition"),
            ("UsrContract", "UsrAmount where IsActive = true", "UsrAmount needs a lookup"),
            ("UsrTests_FormPage", "UsrCity where IsActive = true", "action 'filter' is not available on a page rule"),
        ):
            file.write_text(f"{target},[S65-T05]\nUsrRule,,filter {rule}\n", encoding="utf-8")
            result = rules_cli("apply", package, file)
            assert result.returncode == 1 and message in result.stderr, result
            assert package_bytes(package) == before


def test_unknown_when_operators_name_the_designer_comparisons():
    from creatio_schemas.rules.builder import spec_op, when_conditions

    for op, right in (("between", "1 and 2"), ("in", "(1, 2)"), ("starts with", "UsrValue"), ("like", "UsrValue")):
        for read in (lambda: when_conditions(f'UsrNumber = "UsrValue; like"; UsrAmount {op} {right}'),
                     lambda: spec_op(op)):
            try:
                read()
            except ValueError as exc:
                assert str(exc) == (f"rules have no {op}: the designer offers equal, not-equal, less, less-or-equal, "
                                    "greater, greater-or-equal, contain, not-contain, empty, filled")
            else:
                raise AssertionError(f"expected a stop for {op}")


def test_apply_page_rules_keep_file_order_and_ids():
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        package = contract_package(root)
        file = root / "UsrTests_FormPage.rules.toon"
        head = "UsrTests_FormPage,[S65-T05]\n"
        rows = ["UsrFirst,,show UsrElement\n", "UsrSecond,,hide UsrElement\n"]
        file.write_text(head + "".join(rows), encoding="utf-8")
        result = rules_cli("apply", package, file)
        assert result.returncode == 0, result
        name = "UsrTests_FormPageBusinessRule"
        before = RuleSchema(package, name)
        ids = [before.rule(caption)["UId"] for caption in ("UsrFirst", "UsrSecond")]
        assert [r["UId"] for r in before.rules if r["UId"] in ids] == ids
        file.write_text(head + "".join(reversed(rows)), encoding="utf-8")
        snapshot = package_bytes(package)
        preview = rules_cli("apply", package, file, "--dry-run")
        assert preview.returncode == 0 and "~ rule order: UsrSecond, UsrFirst" in preview.stdout, preview
        assert package_bytes(package) == snapshot
        result = rules_cli("apply", package, file)
        assert result.returncode == 0 and result.stdout == preview.stdout, result
        after = RuleSchema(package, name)
        assert [r["UId"] for r in after.rules if r["UId"] in ids] == ids[::-1]
        snapshot = package_bytes(package)
        rerun = rules_cli("apply", package, file)
        assert rerun.returncode == 0 and "~ rule order" not in rerun.stdout, rerun
        assert package_bytes(package) == snapshot


def test_page_reorder_preserves_replacing_addon_slots():
    from types import SimpleNamespace
    from creatio_schemas.rules.apply import _page_order
    from creatio_schemas.rules.model import RULES_PATH
    from creatio_schemas.rules.storage import DiffStorage

    first, second, base = [f"5d2a1c3e-0000-4000-8000-00000000000{i}" for i in (1, 2, 3)]
    rules = {name: {"UId": uid, "BR3": name} for name, uid in (("UsrFirst", first), ("UsrSecond", second))}
    definitions = "\r\n".join(f"+ {RULES_PATH} {json.dumps(rule)}" for rule in rules.values())
    for order in ("", f"\r\n~ {RULES_PATH} {json.dumps([first, base, second])}"):
        storage = DiffStorage(definitions + order)
        schema = SimpleNamespace(replacing=True, storage=storage, rule=rules.__getitem__)
        captions = ["UsrSecond", "UsrFirst"]
        assert _page_order(schema, captions)
        if order:
            assert json.loads(storage._order()[2]) == [second, base, first]
        else:
            assert [rule["UId"] for rule in storage.rules] == [second, first]
        assert not _page_order(schema, captions)


def test_apply_classic_page_names_the_rules_command():
    from creatio_schemas.files import dump_json, write_text

    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        package = contract_package(root)
        props = package / "Schemas" / "UsrTests_FormPage" / "properties.json"
        write_text(props, dump_json({"Properties": {"SchemaType": "EditViewModelSchema"}}), False)
        file = root / "UsrTests_FormPage.rules.toon"
        file.write_text("UsrTests_FormPage,[S65-T05]\nUsrRule,,show UsrElement\n", encoding="utf-8")
        before = package_bytes(package)
        result = rules_cli("apply", package, file)
        assert result.returncode == 1, result
        assert "Classic business rules are BusinessRules in the page schema: pages.py rules (S28)" in result.stderr
        assert package_bytes(package) == before


def test_apply_static_filter_resolves_columns_inherited_from_a_stock_parent():
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        package = contract_package(root)
        EntitySchema.create(package, "UsrRegion", "Region", parent="BaseLookup", cultures=["en-US"])
        order = EntitySchema(package, "UsrContract")
        order.add_column("UsrLookup", "Lookup", ref="UsrRegion")
        order.save()
        assert rules_cli("new", package, "UsrContract", "--project", root / "project.json").returncode == 0
        file = root / "UsrContract.rules.toon"
        file.write_text("UsrContract,[S65-T10]\nUsrRule,,filter UsrLookup where Name = North\n", encoding="utf-8")
        result = rules_cli("apply", package, file)
        assert result.returncode == 0 and "+ rule UsrRule" in result.stdout, result
        file.write_text("UsrContract,[S65-T10]\nUsrRule,,filter UsrLookup where Nmae = North\n", encoding="utf-8")
        result = rules_cli("apply", package, file)
        assert result.returncode == 1 and "UsrRegion has no column Nmae: did you mean Name" in result.stderr, result


def test_probe_takes_the_environment_from_the_project():
    from creatio_schemas import Clio
    sys.path.insert(0, str(HERE.parent))
    import rules as cli

    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        package = contract_package(root)
        assert rules_cli("new", package, "UsrContract", "--project", root / "project.json").returncode == 0
        project = root / "probe-project.json"
        project.write_text(json.dumps({"environment": {"clioName": "dev"}}), encoding="utf-8")
        seen = []
        with patch.object(cli, "Clio", side_effect=lambda env: seen.append(env) or Clio(env)), \
                patch.object(cli.RuleEngine, "execute", side_effect=RuntimeError("stop")):
            for args in (["--project", str(project)], ["--env", "other"]):
                try:
                    cli.main(["probe", str(package), "UsrContract", *args])
                except RuntimeError:
                    pass
        assert seen == ["dev", "other"], seen


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            print("ok", name)
