"""
Checks for the business-rule tools. Pure standard library:  python tests/test_rules_tools.py
(also collected by pytest). The fixtures are a Creatio 8.2.3 export of the UsrPkg package after
rules built by these tools were pushed and pulled back: an own entity addon, an own page addon
and a replacing addon of a base entity (ContactAddress, base rules in CrtBase).
"""

import json
import shutil
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent.parent))

from creatio_schemas import RuleSchema  # noqa: E402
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


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            print("ok", name)
