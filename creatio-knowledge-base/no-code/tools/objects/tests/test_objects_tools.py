"""
Checks for the object tools. Pure standard library:  python tests/test_objects_tools.py
(also collected by pytest). The fixtures are a Creatio 8.2.3 export of UsrPkg: UsrOrder (made by
clio, then changed in the designer: virtual, rights, change log, column flags), the lookup
UsrOrderStatus and UsrPkg.
"""

import contextlib
import io
import json
import shutil
import sys
import tempfile
from pathlib import Path
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent.parent))
sys.path.insert(0, str(HERE.parent))

from creatio_schemas import EntitySchema  # noqa: E402
from creatio_schemas.describe.architecture import arch_check  # noqa: E402
from creatio_schemas.diff import SchemaDiff, path_of  # noqa: E402
from creatio_schemas.entity.hierarchy import base_from_workspace, load_base, merge_order, save_base  # noqa: E402
from creatio_schemas.workspace import Workspace  # noqa: E402

FIXTURES = HERE / "fixtures" / "UsrPkg"
SCHEMAS = ("UsrOrder", "UsrOrderStatus", "UsrPkg", "Account")


def read(path: Path) -> str:
    with open(path, encoding="utf-8", newline="") as fh:
        return fh.read()


def copy() -> Path:
    tmp = Path(tempfile.mkdtemp())
    shutil.copytree(FIXTURES, tmp / "UsrPkg")
    return tmp


def test_round_trip_is_byte_identical_and_reading_is_pure():
    for name in SCHEMAS:
        e = EntitySchema(FIXTURES, name)
        files = e.files()
        for path, (text, bom) in files.items():
            assert read(path) == ("﻿" if bom else "") + text, path
        e.describe()
        e.validate()
        assert e.files() == files and e.diff() == "", name


def test_diff_picks_the_operation_from_the_parent():
    parent = {"D1": True, "D2": [{"UId": "c1", "A2": "Id", "E6": True}]}
    d = SchemaDiff("= MetaData.Schema.A2 \"X\"")
    d.set(parent, path_of("D10"), True)                    # parent lacks it
    d.set(parent, path_of("D2", ("c1",), "E6"), False)     # parent has another value
    d.delete(parent, path_of("D1"))                        # parent has it
    d.set(parent, path_of("D2", ("c1",), "A2"), "Id")      # equal to the parent: no line
    assert [ln[0] + " " + ln[1] for ln in d.lines[1:]] == ["+ MetaData.Schema.D10", '= MetaData.Schema.D2.["c1"].E6', "- MetaData.Schema.D1"]
    eff = d.apply(parent)
    assert eff["D10"] is True and "D1" not in eff and eff["D2"][0]["E6"] is False and eff["A2"] == "X"


def test_inspect_decodes_the_designer_changes():
    e = EntitySchema(FIXTURES, "UsrOrder")
    assert e.parent_name == "BaseEntity" and e.effective is not None
    assert e.flag("virtual") and e.flag("admin-records") and e.flag("deactivation")
    assert [c["A2"] for c in e.own_columns()] == ["UsrName", "UsrStatus", "UsrAmount", "UsrDueDate", "UsrContact"]
    assert len(e.columns()) == 11
    text = e.describe()
    assert "UsrContact                   Lookup -> Contact  [indexed, simple-lookup, weak-reference, cascade]" in text
    problems = e.validate()
    assert any("weak reference" in p for p in problems) and any("virtual" in p for p in problems)
    assert e.errors() == []  # properties.json agrees with the metadata
    assert EntitySchema(FIXTURES, "UsrOrderStatus").column("Name")  # BaseLookup columns come with the parent


def test_edit_an_object():
    tmp = copy()
    try:
        pkg = tmp / "UsrPkg"
        e = EntitySchema(pkg, "UsrOrder")
        e.set_flag("virtual", False)
        e.set_flag("db-view", False)
        col = e.add_column("UsrManager", "Lookup", "Manager", ref="Contact")
        assert col["S4"] == "16be3651-8fe2-4159-8dd0-a803d4683dd3" and col["E17"] == "UsrManagerId" and col["E6"] is True  # stock object by name
        e.add_column("UsrQuantity", "Integer", "Quantity", default=1, required=True)
        e.set_column("UsrContact", weak_reference=False)
        e.set_column("CreatedBy", indexed=False)  # inherited: a diff line against BaseEntity
        e.set_caption("UsrQuantity", "Кількість", ["uk-UA"])
        e.save()

        e = EntitySchema(pkg, "UsrOrder")
        meta = read(pkg / "Schemas" / "UsrOrder" / "metadata.json")
        assert "- MetaData.Schema.D1" in meta and "+ MetaData.Schema.D10" not in meta
        assert '- MetaData.Schema.D2.["ebf6bb93-8aa6-4a01-900d-c6ea67affe21"].E6' in meta
        assert json.loads(read(pkg / "Schemas" / "UsrOrder" / "properties.json").lstrip("﻿"))["Properties"]["IsVirtual"] == "False"
        assert not e.flag("virtual") and e.column("UsrQuantity")["E2"] == 1 and e.column("UsrQuantity")["E12"] == {"FB1": 1, "FB2": "1"}
        assert "E8" not in e.column("UsrContact") and "E6" not in e.column("CreatedBy")
        order = e.delta.find("MetaData.Schema.D2", "~")[3]
        assert order[-2:] == [e.column("UsrManager")["UId"], e.column("UsrQuantity")["UId"]]
        assert e.resources.get("Columns.UsrQuantity.Caption", "uk-UA") == "Кількість"
        assert e.errors() == [] and not any("virtual" in p for p in e.validate())

        e.remove_column("UsrManager")
        assert "UsrManager" not in [c["A2"] for c in e.columns()] and len(e.delta.find("MetaData.Schema.D2", "~")[3]) == 12
        assert not any("UsrManager" in k for k in e.resources.cultures["en-US"])
        for bad in (lambda: e.remove_column("CreatedBy"), lambda: e.add_column("UsrName", "ShortText"), lambda: e.add_column("UsrX", "Float0")):
            try:
                bad()
                raise AssertionError("must be refused")
            except ValueError:
                pass
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_create_objects_from_the_designer_templates():
    tmp = copy()
    try:
        pkg = tmp / "UsrPkg"
        kind = EntitySchema.create(pkg, "UsrShipmentType", "Shipment type", "BaseLookup")
        ship = EntitySchema.create(pkg, "UsrShipment", "Shipment")
        ship.add_column("UsrNumber", "ShortText", "Number", required=True)
        ship.add_column("UsrType", "Lookup", "Type", ref="UsrShipmentType")
        ship.set_display_column("UsrNumber")
        ship.save()
        for name, n in (("UsrShipmentType", 8), ("UsrShipment", 8)):
            e = EntitySchema(pkg, name)
            meta = read(e.metadata_path)
            assert "{" + "uid}" not in meta
            assert len(e.columns()) == n and not e.flag("virtual") and e.errors() == [], (name, e.validate())
            assert all(e.resources.get("Caption", c) for c in e.resources.cultures)  # every culture, or it shows "Base object"
        assert EntitySchema(pkg, "UsrShipment").column("UsrType")["S4"] == kind.uid
        assert '"Parent": {' in read(pkg / "Schemas" / "UsrShipment" / "descriptor.json")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_replacing_object_reads_its_fetched_base():
    e = EntitySchema(FIXTURES, "Account")  # made in the designer: base columns changed
    assert e.replacing and e.base_info["chain"][-1] == "EmailMining" and e.delta.find("MetaData.Schema.D2", "+") is None
    e.effective
    assert e.delta.unresolved == []  # every line resolves against the merged base
    assert e.delta.value("MetaData.Schema.EG1.BK8") == e.parent["EG1"]["UId"]  # the platform's merge order
    assert e.column("EmployeesNumber")["E2"] == 1 and e.parent and "E2" not in next(c for c in e.parent["D2"] if c["A2"] == "EmployeesNumber")
    assert e.describe_column(e.column("GPSE")).split()[1] == "LongText"
    assert e.resources.get("Columns.AnnualRevenue.Caption") == "Annual revenue test"
    assert e.errors() == []
    rows = [{"pkg": p, "sl": sl, "pl": pl} for p, sl, pl in (("C", "0", "2"), ("R", "0", "2"), ("E", "0", "2"), ("S", "0", "5"), ("Base", "1", "22"))]
    assert [r["pkg"] for r in merge_order(rows)] == ["Base", "S", "C", "R", "E"]


def test_edit_base_columns_of_a_replacing_object():
    tmp = copy()
    try:
        pkg = tmp / "UsrPkg"
        shutil.copytree(FIXTURES.parent / ".creatio-bases", tmp / ".creatio-bases")
        e = EntitySchema(pkg, "Account")
        e.set_column("Phone", indexed=True)
        e.set_type("GPSN", "MediumText")
        e.set_default("Notes", "n/a")
        e.set_caption("Web", "Site", ["en-US"])
        e.add_column("UsrRating", "Integer", "Rating")
        for bad in (lambda: e.set_type("GPSE", "ShortText"), lambda: e.set_type("EmployeesNumber", "LongText"), lambda: e.remove_column("Notes")):
            try:
                bad()
                raise AssertionError("must be refused")
            except ValueError:
                pass
        e.save()
        e = EntitySchema(pkg, "Account")
        meta = read(e.metadata_path)
        phone, code = e.column("Phone"), e.column("GPSN")
        assert f'.["{phone["UId"]}"].E6 true' in meta and phone["E6"] is True
        assert f'= MetaData.Schema.D2.["{code["UId"]}"].S2 "ddb3a1ee-07e8-4d62-b7a9-d0e618b00fbd"' in meta  # MediumText
        assert e.column("Notes")["E12"] == {"FB1": 1, "FB2": "n/a"} and e.resources.get("Columns.Web.Caption") == "Site"
        assert [c["A2"] for c in e.own_columns()] == ["UsrRating"] and e.errors() == []
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_create_a_replacing_object_like_the_designer():
    tmp = copy()
    try:
        pkg = tmp / "UsrPkg"
        designer = read(pkg / "Schemas" / "Account" / "metadata.json").lstrip("﻿")
        designer_props = read(pkg / "Schemas" / "Account" / "properties.json")
        shutil.rmtree(pkg / "Schemas" / "Account")
        shutil.rmtree(pkg / "Resources" / "Account.Entity")
        try:
            EntitySchema.create_replacing(pkg, "Account")
            raise AssertionError("must need the fetched base")
        except ValueError as e:
            assert "objects.py base" in str(e)
        shutil.copytree(FIXTURES.parent / ".creatio-bases", tmp / ".creatio-bases")
        e = EntitySchema.create_replacing(pkg, "Account")
        head = r"^[=+\-~] MetaData\.Schema\.(UId|A5|B6|B7|B8|D8|D36\.\w+|EG1\.(UId|A2|A5|B8|BK8|BK15))( |$)"
        import re
        ours = [ln.split(" ")[0] + " " + ln.split(" ")[1] for ln in read(e.metadata_path).splitlines()]
        theirs = [ln.split(" ")[0] + " " + ln.split(" ")[1] for ln in designer.splitlines() if re.match(head, ln)]
        assert ours == theirs, (ours, theirs)
        assert read(pkg / "Schemas" / "Account" / "properties.json") == designer_props
        assert e.replacing and len(e.columns()) == 35 and e.errors() == [] and e.delta.unresolved == []
        assert e.delta.value("MetaData.Schema.EG1.BK8") == e.parent["EG1"]["UId"]
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_command_line():
    import objects
    tmp = copy()
    try:
        pkg = tmp / "UsrPkg"
        meta = pkg / "Schemas" / "UsrOrder" / "metadata.json"
        before = read(meta)
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            assert objects.main(["column", str(pkg), "UsrOrder", "add", "UsrNotes", "--type", "MediumText", "--dry-run"]) == 0
        assert '"A2": "UsrNotes"' in out.getvalue() and read(meta) == before
        with contextlib.redirect_stdout(io.StringIO()):
            assert objects.main(["set", str(pkg), "UsrOrder", "--off", "virtual", "db-view"]) == 0
            assert objects.main(["column", str(pkg), "UsrOrder", "add", "UsrNotes", "--type", "MediumText", "--caption", "Notes"]) == 0
            assert objects.main(["caption", str(pkg), "UsrOrder", "*=Order"]) == 0
        with contextlib.redirect_stderr(io.StringIO()):
            assert objects.main(["column", str(pkg), "UsrOrder", "remove", "Id"]) == 2
        e = EntitySchema(pkg, "UsrOrder")
        assert e.column("UsrNotes") and not e.flag("virtual") and all(e.resources.get("Caption", c) == "Order" for c in e.resources.cultures)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_repeated_on_and_off_add_up():
    import objects
    tmp = copy()
    try:
        pkg = tmp / "UsrPkg"
        with contextlib.redirect_stdout(io.StringIO()):
            assert objects.main(["set", str(pkg), "UsrOrder", "--off", "admin-columns", "--off", "admin-records"]) == 0
        e = EntitySchema(pkg, "UsrOrder")
        assert not e.flag("admin-columns") and not e.flag("admin-records")
        with contextlib.redirect_stdout(io.StringIO()):
            assert objects.main(["set", str(pkg), "UsrOrder", "--on", "admin-columns", "--on", "admin-records"]) == 0
        e = EntitySchema(pkg, "UsrOrder")
        assert e.flag("admin-columns") and e.flag("admin-records")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_probe_skips_a_replacing_object_whose_parent_is_not_in_the_workspace():
    import objects
    tmp = copy()  # the copy has no .creatio-bases: the base of Account is not known
    try:
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            assert objects.main(["probe", str(tmp / "UsrPkg"), "Account", "--env", "dev"]) == 0
        assert out.getvalue().startswith("skipped: parent ") and "not in the workspace" in out.getvalue() and "base" in out.getvalue()
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_workspace_cache_reuses_scan_with_unchanged_fingerprint():
    tmp = copy()
    try:
        pkg = tmp / "UsrPkg"
        Workspace.forget()
        Workspace.scans = 0
        
        ws1 = Workspace(pkg)
        assert Workspace.scans == 1
        schemas1_count = len(ws1.schemas)
        
        ws2 = Workspace(pkg)
        assert Workspace.scans == 1, "should reuse cache"
        assert len(ws2.schemas) == schemas1_count
        assert ws1.schemas == ws2.schemas
        
        tmp_root = pkg.parent
        new_schema_dir = tmp_root / "UsrPkg" / "Schemas" / "UsrNewObject"
        new_schema_dir.mkdir(parents=True, exist_ok=True)
        (new_schema_dir / "descriptor.json").write_text('{"Descriptor": {"UId": "12345678-1234-1234-1234-123456789012", "Name": "UsrNewObject"}}')
        
        ws3 = Workspace(pkg)
        assert Workspace.scans == 2, "should rescan when folder changes"
        assert len(ws3.schemas) == schemas1_count + 1
        
        Workspace.forget(pkg.parent)
        assert Workspace.scans == 2, "forget should not increment scans"
        
        ws4 = Workspace(pkg)
        assert Workspace.scans == 3, "should rescan after forget"
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
        Workspace.forget()


def test_add_column_and_new_stop_on_what_the_site_already_has():
    import objects as tool
    from creatio_schemas.describe import store
    from creatio_schemas.describe.index import index_path

    tmp = Path(tempfile.mkdtemp())
    try:
        pkg = tmp / "packages" / "UsrPkg"
        shutil.copytree(FIXTURES, pkg)

        def run(*argv):
            err = io.StringIO()
            with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(err):
                try:
                    code = tool.main([str(a) for a in argv])
                except SystemExit as e:
                    code = e.code
            return code, err.getvalue()

        # no site pass yet: one line, and the column is added
        code, err = run("column", pkg, "UsrOrder", "add", "UsrRegion", "--type", "ShortText")
        assert code == 0 and err.strip() == "no site pass yet - run index --env <name>", (code, err)
        con = store.connect(index_path(pkg))
        con.executemany("insert into site_columns values (?, ?, ?, ?, ?, ?, ?, ?, ?)", [
            ("dev", "2026-11-21T08:00:00Z", "UsrPkg", "UsrOrder", "UsrArea", "Lookup", "UsrOtherPkg", "Area", 0),
            ("dev", "2026-11-21T08:00:00Z", "UsrPkg", "UsrOrder", "UsrLegacyCode", "character varying(50)", None, None, 0)])
        con.execute("insert into site_schemas values ('dev', '2026-11-21T08:00:00Z', 'UsrRegion', 'u', 'object', 'UsrOtherPkg', 'Region')")
        con.commit()
        con.close()
        # a site column in another package: exit 1, nothing written; --force adds it with a warning
        code, err = run("column", pkg, "UsrOrder", "add", "usrarea", "--type", "ShortText")
        assert code == 1 and err.strip() == ("error: UsrArea exists on the site (dev, 2026-11-21) in package UsrOtherPkg: reuse it (add that "
                                             "package to the workspace or reference the column); --force adds it anyway"), err
        assert "usrarea" not in (pkg / "Schemas" / "UsrOrder" / "metadata.json").read_text(encoding="utf-8-sig")
        code, err = run("column", pkg, "UsrOrder", "add", "UsrArea", "--type", "ShortText", "--force")
        assert code == 0 and err.startswith("warning: UsrArea exists on the site (dev, 2026-11-21) in package UsrOtherPkg; --force given"), err
        # a physical column (no package): a warning, not a stop
        code, err = run("column", pkg, "UsrOrder", "add", "UsrLegacyCode", "--type", "ShortText")
        assert code == 0 and err.startswith("warning: UsrLegacyCode exists on the site (dev, 2026-11-21) with no package"), err
        code, err = run("column", pkg, "UsrOrder", "add", "UsrFresh", "--type", "ShortText")
        assert code == 0 and err == ""  # the site does not have it
        # a new object named like a site-only schema
        code, err = run("new", pkg, "UsrRegion", "--caption", "Region")
        assert code == 1 and "UsrRegion exists on the site (dev, 2026-11-21) as object in package UsrOtherPkg" in err, err
        assert not (pkg / "Schemas" / "UsrRegion").exists()
        assert run("new", pkg, "UsrRegion", "--caption", "Region", "--force")[0] == 0 and (pkg / "Schemas" / "UsrRegion").is_dir()
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_column_ref_points_a_lookup_at_another_object_in_place():
    from creatio_schemas.entity.catalog import STOCK_ENTITIES

    tmp = copy()
    try:
        pkg = tmp / "UsrPkg"
        e = EntitySchema(pkg, "UsrOrder")
        before = e.column("UsrContact")
        caption = e.resources.get("Columns.UsrContact.Caption")
        assert e.set_ref("UsrContact", "Account") == STOCK_ENTITIES["Account"]
        for bad, why in ((lambda: e.set_ref("CreatedBy", "Account"), "inherited"), (lambda: e.set_ref("UsrName", "Account"), "not a lookup")):
            try:
                bad()
                raise AssertionError("must be refused")
            except ValueError as err:
                assert why in str(err), err
        e.save()
        e = EntitySchema(pkg, "UsrOrder")
        col = e.column("UsrContact")
        assert col["UId"] == before["UId"] and e.ref_name(col["S4"]) == "Account" and e.resources.get("Columns.UsrContact.Caption") == caption
        assert col["E8"] is True and col["E9"] is True  # the flags stay
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_workspace_columns_name_a_platform_reference():
    cols = Workspace(FIXTURES).columns("UsrOrder")  # Contact is not in the workspace: the stock catalogue names it
    assert cols["UsrContact"] == ("Lookup", "Contact") and cols["UsrStatus"] == ("Lookup", "UsrOrderStatus"), cols


def test_add_column_refused_by_the_cached_base_names_its_date():
    tmp = copy()
    try:
        shutil.copytree(FIXTURES.parent / ".creatio-bases", tmp / ".creatio-bases")
        try:
            EntitySchema(tmp / "UsrPkg", "Account").add_column("Phone", "ShortText")
            raise AssertionError("must be refused")
        except ValueError as err:
            assert "exists in the base cached 2026-11-06 from dev" in str(err) and "--refresh --env dev" in str(err), err
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_column_add_refresh_fetches_the_base_and_checks_the_table():
    import objects as tool
    from creatio_schemas.describe import store
    from creatio_schemas.describe.index import index_path

    tmp = Path(tempfile.mkdtemp())
    calls = []

    class FakeClio:
        def __init__(self, env):
            self.env = env

        def sql(self, query):
            calls.append(query)
            return []  # the table has no such column now

    def fake_fetch(clio, obj, package):
        calls.append(f"fetch {obj}")
        return {"object": obj, "package": package, "env": clio.env, "fetched": "2026-11-26 10:00:00", "uid": "u", "caption": obj,
                "chain": ["Base"], "schema": {"D2": []}}

    saved = tool.Clio, tool.fetch_base
    tool.Clio, tool.fetch_base = FakeClio, fake_fetch
    try:
        pkg = tmp / "packages" / "UsrPkg"
        shutil.copytree(FIXTURES, pkg)
        con = store.connect(index_path(pkg))
        con.execute("insert into site_columns values (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    ("dev", "2026-11-21T08:00:00Z", "UsrPkg", "UsrOrder", "UsrArea", "Lookup", "UsrOtherPkg", "Area", 0))
        con.commit()
        con.close()
        err = io.StringIO()
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(err):
            code = tool.main(["column", str(pkg), "UsrOrder", "add", "UsrArea", "--type", "ShortText", "--refresh", "--env", "dev"])
        assert code == 0 and "the stored site pass says UsrArea exists on the site (dev, 2026-11-21)" in err.getvalue(), err.getvalue()
        assert calls[0] == "fetch BaseEntity" and "information_schema.columns" in calls[1]
        assert "UsrArea" in (pkg / "Schemas" / "UsrOrder" / "metadata.json").read_text(encoding="utf-8-sig")
    finally:
        tool.Clio, tool.fetch_base = saved
        shutil.rmtree(tmp, ignore_errors=True)


def test_the_new_schema_is_stamped_with_the_projects_platform_version():
    """S52-T04: --project stamps environment.platformVersion (padded to four parts), --version beats it, none keeps the default."""
    import contextlib, io, json, shutil, tempfile
    import objects as tool
    tmp = Path(tempfile.mkdtemp())
    try:
        project = tmp / "project.json"
        project.write_text(json.dumps({"environment": {"platformVersion": "8.3.2"}}), encoding="utf-8")
        stamps = []
        for extra in ([], ["--project", str(project)], ["--project", str(project), "--version", "8.3.4.2753"]):
            pkg = tmp / f"p{len(stamps)}" / "UsrPkg"
            shutil.copytree(FIXTURES, pkg)
            with contextlib.redirect_stdout(io.StringIO()):
                assert tool.main(["new", str(pkg), "UsrStampObj", "--caption", "Stamp"] + extra) == 0
            props = json.loads((pkg / "Schemas" / "UsrStampObj" / "properties.json").read_text(encoding="utf-8-sig"))["Properties"]
            stamps.append(props["CreatedInVersion"])
        assert stamps == ["8.2.3.1351", "8.3.2.0", "8.3.4.2753"], stamps
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_new_writes_the_description_resource():
    import objects

    tmp = copy()
    try:
        pkg = tmp / "UsrPkg"
        description = "Shipment details"
        with contextlib.redirect_stdout(io.StringIO()):
            assert objects.main(["new", str(pkg), "UsrShipment", "--caption", "Shipment",
                                 "--description", description]) == 0
        assert EntitySchema(pkg, "UsrShipment").resources.get("Description") == description
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_new_dry_run_lists_every_file_without_writing():
    import objects

    tmp = copy()
    try:
        pkg = tmp / "UsrPkg"
        before = {p: p.read_bytes() for p in pkg.rglob("*") if p.is_file()}
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            assert objects.main(["new", str(pkg), "UsrShipment", "--caption", "Shipment", "--dry-run"]) == 0
        for path in ("Schemas/UsrShipment/descriptor.json", "Schemas/UsrShipment/metadata.json",
                     "Schemas/UsrShipment/properties.json", "Schemas/UsrShipment/UsrShipment.cs",
                     "Resources/UsrShipment.Entity/resource.en-US.xml"):
            assert "--- a/" + path in out.getvalue().splitlines()
            assert "+++ b/" + path in out.getvalue().splitlines()
        assert {p: p.read_bytes() for p in pkg.rglob("*") if p.is_file()} == before
        assert not (pkg / "Schemas" / "UsrShipment").exists()
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_replacing_dry_run_uses_the_cached_base():
    import objects

    tmp = copy()
    try:
        pkg = tmp / "UsrPkg"
        shutil.rmtree(pkg / "Schemas" / "Account")
        shutil.rmtree(pkg / "Resources" / "Account.Entity")
        args = ["new", str(pkg), "Account", "--replace", "--dry-run"]
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            assert objects.main(args) == 2
        assert "fetch the base of Account first" in err.getvalue()

        shutil.copytree(FIXTURES.parent / ".creatio-bases", tmp / ".creatio-bases")
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            assert objects.main(args) == 0
        assert "+++ b/Schemas/Account/metadata.json" in out.getvalue()
        assert not (pkg / "Schemas" / "Account").exists()
        assert not (pkg / "Resources" / "Account.Entity").exists()
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def _snapshot(root: Path) -> dict[Path, bytes]:
    return {p.relative_to(root): p.read_bytes() for p in root.rglob("*") if p.is_file()}


def _run_apply(*argv) -> tuple[int, str]:
    import objects
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        code = objects.main(["apply", *[str(a) for a in argv]])
    return code, out.getvalue()


def test_apply_builds_fixture_objects_with_flags_and_defaults():
    tmp = copy()
    try:
        pkg = tmp / "UsrPkg"
        toon = FIXTURES.parent / "UsrContract.toon"
        code, out = _run_apply(pkg, toon)
        assert code == 0, out
        lines = out.strip().splitlines()
        assert "+ object UsrContractType (BaseLookup)" in lines, lines
        assert "+ object UsrContract (BaseEntity) track-changes" in lines, lines
        assert "+ column UsrContract.UsrNumber ShortText required indexed display" in lines, lines

        kind = EntitySchema(pkg, "UsrContractType")
        assert kind.parent_name == "BaseLookup" and kind.resources.get("Caption") == "Contract type"
        assert kind.resources.get("Description") == "[PROJ-1] contract kinds" and kind.errors() == []

        contract = EntitySchema(pkg, "UsrContract")
        assert contract.parent_name == "BaseEntity" and contract.flag("track-changes")
        assert contract.resources.get("Caption") == "Contract"
        assert contract.resources.get("Description") == "[PROJ-1] contracts register"
        assert contract.effective.get("D4") == contract.column("UsrNumber")["UId"]
        num = contract.column("UsrNumber")
        assert num["E2"] == 1 and num["E6"] is True and num["E5"] is False
        ctype = contract.column("UsrType")
        assert ctype["S4"] == kind.uid and ctype["E6"] is True and "E20" not in ctype
        acct = contract.column("UsrAccount")
        assert contract.ref_name(acct["S4"]) == "Account" and acct["E6"] is True
        owner = contract.column("UsrOwner")
        assert contract.ref_name(owner["S4"]) == "Contact" and "E6" not in owner and "E20" not in owner
        assert contract.describe_column(contract.column("UsrStartDate")).split()[1] == "Date"
        assert contract.column("UsrAmount")["E12"] == {"FB1": 1, "FB2": "0"}
        assert contract.column("UsrActive")["E12"] == {"FB1": 1, "FB2": "True"}
        assert contract.errors() == []
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_apply_rerun_is_unchanged_and_byte_identical():
    tmp = copy()
    try:
        pkg = tmp / "UsrPkg"
        toon = FIXTURES.parent / "UsrContract.toon"
        assert _run_apply(pkg, toon)[0] == 0
        before = _snapshot(pkg)
        code, out = _run_apply(pkg, toon)
        assert code == 0, out
        lines = out.strip().splitlines()
        assert lines == ["= UsrContractType: 0 columns unchanged", "= UsrContract: 7 columns unchanged"], lines
        assert _snapshot(pkg) == before
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_apply_diff_adds_column_updates_existing_and_notes_extra():
    tmp = copy()
    try:
        pkg = tmp / "UsrPkg"
        toon = FIXTURES.parent / "UsrContract.toon"
        assert _run_apply(pkg, toon)[0] == 0
        ent = EntitySchema(pkg, "UsrContract")
        ent.add_column("UsrOld", "ShortText", "Old")
        ent.save()

        updated = tmp / "updated.toon"
        updated.write_text(
            "UsrContract,Contract,[PROJ-1] contracts register,,t\n"
            "UsrNumber,Contract number,mtext,,ripd\n"
            "UsrType,Type,UsrContractType,,i\n"
            "UsrAccount,Account,Account,,i\n"
            "UsrOwner,Owner,Contact\n"
            "UsrStartDate,Start date,date\n"
            "UsrAmount,Amount,dec2,,,10\n"
            "UsrActive,Active,bool,,,true\n"
            "UsrNote,Note,ltext\n",
            encoding="utf-8",
        )
        code, out = _run_apply(pkg, updated)
        assert code == 0, out
        lines = out.strip().splitlines()
        assert "~ column UsrContract.UsrNumber type ShortText -> MediumText" in lines, lines
        assert "~ column UsrContract.UsrNumber flags +copy-on-duplicate" in lines, lines
        assert "~ column UsrContract.UsrNumber caption 'Number' -> 'Contract number'" in lines, lines
        assert "~ column UsrContract.UsrAmount default 0 -> 10" in lines, lines
        assert "+ column UsrContract.UsrNote LongText" in lines, lines
        assert "note column UsrContract.UsrOld not in the file" in lines, lines

        ent = EntitySchema(pkg, "UsrContract")
        assert ent.describe_column(ent.column("UsrNumber")).split()[1] == "MediumText"
        assert "E5" not in ent.column("UsrNumber")
        assert ent.resources.get("Columns.UsrNumber.Caption") == "Contract number"
        assert ent.column("UsrAmount")["E12"] == {"FB1": 1, "FB2": "10"}
        assert ent.column("UsrNote") and ent.column("UsrOld") and ent.errors() == []
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_apply_stops_on_bad_input_without_writing():
    tmp = copy()
    try:
        pkg = tmp / "UsrPkg"
        cases = [
            (
                "stray comma in caption",
                "UsrBad,Bad,[PROJ-1] ok\nUsrVal,Bad, caption,text,,r,0\n",
                ("UsrVal", "quote"),
            ),
            (
                "unknown flag letter",
                "UsrBad,Bad,[PROJ-1] ok\nUsrVal,Val,text,,rz\n",
                ("UsrVal", "'z'"),
            ),
            (
                "lookup to nothing",
                "UsrBad,Bad,[PROJ-1] ok\nUsrGhost,Ghost,UsrNoSuchThing\n",
                ("UsrGhost", "UsrNoSuchThing"),
            ),
            (
                "missing task key",
                "UsrBad,Bad,no key here\nUsrVal,Val,text\n",
                ("UsrBad", "task key"),
            ),
            (
                "unsupported parent",
                "UsrBad,Bad,[PROJ-1] ok,Account\n",
                ("stop: parent Account: objects.py new knows BaseEntity and BaseLookup",),
            ),
            (
                "unsupported system default",
                "UsrBad,Bad,[PROJ-1] ok\nUsrWhen,When,text,,,now\nUsrWho,Who,Account,,,user\n",
                ("now needs a date or date-time column", "user needs a Contact or SysAdminUnit lookup"),
            ),
            (
                "forward lookup to later block",
                "UsrFirst,First,[PROJ-1] ok\nUsrRef,Ref,UsrSecond\n\nUsrSecond,Second,[PROJ-1] ok,lookup\n",
                ("UsrSecond",),
            ),
            (
                "8.3 type on 8.2 schema",
                "UsrBad,Bad,[PROJ-1] ok\nUsrCount,Count,dec0\n",
                ("Float0", "8.3"),
            ),
        ]
        before = _snapshot(pkg)
        for label, content, needles in cases:
            f = tmp / "case.toon"
            f.write_text(content, encoding="utf-8")
            code, out = _run_apply(pkg, f)
            assert code == 1 and "stop:" in out, (label, code, out)
            for needle in needles:
                assert needle in out, (label, needle, out)
            assert _snapshot(pkg) == before, label

        # Existing object stops: different parent, non-text type change, different lookup ref
        assert _run_apply(pkg, FIXTURES.parent / "UsrContract.toon")[0] == 0
        after_good = _snapshot(pkg)
        for label, content, needle in (
            ("different parent", "UsrContract,Contract,[PROJ-1] ok,lookup\n", "parent is BaseEntity"),
            ("non-text type change", "UsrContract,Contract,[PROJ-1] ok,,t\nUsrAmount,Amount,int\n", "Float2 -> Integer"),
            ("different lookup ref", "UsrContract,Contract,[PROJ-1] ok,,t\nUsrOwner,Owner,Account\n", "ref is Contact"),
        ):
            f = tmp / "bad_diff.toon"
            f.write_text(content, encoding="utf-8")
            code, out = _run_apply(pkg, f)
            assert code == 1 and "stop:" in out and needle in out, (label, code, out)
            assert _snapshot(pkg) == after_good, label
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_apply_dry_run_prints_lines_and_leaves_package_byte_identical():
    tmp = copy()
    try:
        pkg = tmp / "UsrPkg"
        toon = FIXTURES.parent / "UsrContract.toon"
        before = _snapshot(pkg)
        code, dry_out = _run_apply(pkg, toon, "--dry-run")
        assert code == 0, dry_out
        assert _snapshot(pkg) == before
        assert not (pkg / "Schemas" / "UsrContract").exists()
        assert not (pkg / "Schemas" / "UsrContractType").exists()

        code2, real_out = _run_apply(pkg, toon)
        assert code2 == 0 and dry_out == real_out, (dry_out, real_out)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_apply_version_83_object_updates_and_validate_stop():
    tmp = copy()
    try:
        pkg = tmp / "UsrPkg"
        f83 = tmp / "v83.toon"
        f83.write_text(
            "UsrMetric,Metric,[PROJ-1] metrics,,t\n"
            "UsrCode,Code,ShortText,,rp\n"
            "UsrWhole,Whole,dec0,,,5\n",
            encoding="utf-8",
        )
        code, out = _run_apply(pkg, f83, "--version", "8.3.2")
        assert code == 0, out
        m = EntitySchema(pkg, "UsrMetric")
        assert m.is_83 and m.describe_column(m.column("UsrWhole")).split()[1] == "Float0"

        # Update object caption, description, flags, move display column, remove default
        f83_2 = tmp / "v83_2.toon"
        f83_2.write_text(
            "UsrMetric,Metrics,[PROJ-2] metrics updated,,a\n"
            "UsrCode,Code,ShortText,,r\n"
            "UsrWhole,Whole,dec0,,p\n",
            encoding="utf-8",
        )
        code, out = _run_apply(pkg, f83_2)
        assert code == 0, out
        lines = out.strip().splitlines()
        assert "~ object UsrMetric caption 'Metric' -> 'Metrics'" in lines, lines
        assert "~ object UsrMetric description '[PROJ-1] metrics' -> '[PROJ-2] metrics updated'" in lines, lines
        assert "~ object UsrMetric flags -track-changes +deactivation" in lines, lines
        assert "~ column UsrMetric.UsrWhole display" in lines, lines
        assert "~ column UsrMetric.UsrWhole default 5 -> -" in lines, lines
        m = EntitySchema(pkg, "UsrMetric")
        assert not m.flag("track-changes") and m.flag("deactivation")
        assert "E12" not in m.column("UsrWhole")
        assert m.effective.get("D4") == m.column("UsrWhole")["UId"]

        # Post-write validate() error returns exit 1, keeps files written, notes it on the last line
        f_bad_val = tmp / "val.toon"
        f_bad_val.write_text("UsrValObj,Val,[PROJ-1] check validate\nUsrA,A,text\n", encoding="utf-8")
        orig_errors = EntitySchema.errors
        EntitySchema.errors = lambda self: ["synthetic validation error"]
        try:
            code, out = _run_apply(pkg, f_bad_val)
        finally:
            EntitySchema.errors = orig_errors
        lines = out.strip().splitlines()
        assert code == 1 and "stop: UsrValObj: synthetic validation error" in lines, lines
        assert "stay written" in lines[-1], lines
        assert (pkg / "Schemas" / "UsrValObj" / "metadata.json").is_file()
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def _copy_levels() -> Path:
    tmp = Path(tempfile.mkdtemp())
    ws = tmp / "levels"
    shutil.copytree(FIXTURES.parent / "levels", ws)
    return ws


def test_t24_finding_10_workspace_base_excludes_sibling_columns():
    ws = _copy_levels()
    try:
        packages = ws / "packages"
        base_pkg = packages / "UsrObjects"
        base_descriptor = json.loads((base_pkg / "descriptor.json").read_text(encoding="utf-8-sig"))["Descriptor"]
        EntitySchema.create(base_pkg, "UsrOrder", "Order")
        for suffix, column in (("2", "UsrAmount"), ("3", "UsrNotes")):
            name = "UsrDomain" + suffix
            pkg = packages / name
            pkg.mkdir()
            descriptor = {**base_descriptor, "Name": name, "UId": "5d2a1c3e-0000-4000-8000-00000000000" + suffix,
                          "DependsOn": [{"Name": "UsrObjects", "UId": base_descriptor["UId"]}]}
            (pkg / "descriptor.json").write_text(json.dumps({"Descriptor": descriptor}), encoding="utf-8")
            base = base_from_workspace(ws, "UsrOrder", package=name)
            assert base["chain"] == ["UsrObjects"]
            save_base(pkg, base)
            replacing = EntitySchema.create_replacing(pkg, "UsrOrder")
            replacing.add_column(column, "ShortText")
            replacing.save()
        full = base_from_workspace(ws, "UsrOrder")
        assert {"UsrAmount", "UsrNotes"} <= {column["A2"] for column in full["schema"]["D2"]}
        for name in ("UsrDomain2", "UsrDomain3"):
            base = base_from_workspace(ws, "UsrOrder", package=name)
            assert base["chain"] == ["UsrObjects"]
            assert {"UsrAmount", "UsrNotes"}.isdisjoint(column["A2"] for column in base["schema"]["D2"])
    finally:
        shutil.rmtree(ws.parent)


def test_apply_levels_splits_structure_and_replacing_and_passes_arch_check():
    ws = _copy_levels()
    try:
        objs_pkg = ws / "packages" / "UsrObjects"
        nocode_pkg = ws / "packages" / "UsrNoCode"
        project = ws / "project.json"
        toon = FIXTURES.parent / "UsrContract.toon"

        before = _snapshot(ws)
        code, dry_out = _run_apply(nocode_pkg, toon, "--project", project, "--dry-run")
        assert code == 0, dry_out
        assert _snapshot(ws) == before
        assert not (ws / ".creatio-bases").exists()

        code, out = _run_apply(nocode_pkg, toon, "--project", project)
        assert code == 0 and out == dry_out, (out, dry_out)
        lines = out.strip().splitlines()
        assert "+ depends UsrNoCode -> UsrObjects" in lines, lines
        assert "+ object UsrObjects/UsrContractType (BaseLookup)" in lines, lines
        assert "+ object UsrObjects/UsrContract (BaseEntity) track-changes" in lines, lines
        assert "+ column UsrObjects/UsrContract.UsrNumber ShortText indexed display" in lines, lines
        assert "+ replacing UsrNoCode/UsrContract" in lines, lines
        assert "~ replacing UsrNoCode/UsrContract.UsrNumber required" in lines, lines
        assert "~ replacing UsrNoCode/UsrContract.UsrAmount default=0" in lines, lines
        assert "~ replacing UsrNoCode/UsrContract.UsrActive default=True" in lines, lines

        # Structure package: both objects, every column, no E2/E12
        l1_type = EntitySchema(objs_pkg, "UsrContractType")
        assert not l1_type.replacing and l1_type.parent_name == "BaseLookup" and l1_type.errors() == []
        l1_contract = EntitySchema(objs_pkg, "UsrContract")
        assert not l1_contract.replacing and l1_contract.flag("track-changes")
        assert len(l1_contract.own_columns()) == 7
        for col in l1_contract.own_columns():
            assert "E2" not in col and "E12" not in col, col
        assert l1_contract.column("UsrNumber")["E6"] is True
        assert l1_contract.effective.get("D4") == l1_contract.column("UsrNumber")["UId"]
        assert l1_contract.errors() == []

        # Features package: replacing UsrContract only, no UsrContractType
        assert not (nocode_pkg / "Schemas" / "UsrContractType").exists()
        l4_contract = EntitySchema(nocode_pkg, "UsrContract")
        assert l4_contract.replacing and l4_contract.own_columns() == []
        assert l4_contract.resources.get("Description") == "[PROJ-1] contracts register"
        assert l4_contract.column("UsrNumber")["E2"] == 1
        assert l4_contract.column("UsrAmount")["E12"] == {"FB1": 1, "FB2": "0"}
        assert l4_contract.column("UsrActive")["E12"] == {"FB1": 1, "FB2": "True"}
        assert l4_contract.errors() == []

        # Cached base built from workspace without a site
        cached = load_base(nocode_pkg, "UsrContract")
        assert cached is not None and cached["env"] == "workspace" and cached["chain"] == ["UsrObjects"]
        assert cached["uid"] == l1_contract.uid and cached["caption"] == "Contract"
        full_base = base_from_workspace(ws, "UsrContract")
        assert full_base["env"] == "workspace" and full_base["chain"] == ["UsrObjects", "UsrNoCode"]
        assert next(c for c in full_base["schema"]["D2"] if c["A2"] == "UsrNumber")["E2"] == 1

        # DependsOn gained UsrObjects
        deps = json.loads((nocode_pkg / "descriptor.json").read_text(encoding="utf-8-sig"))["Descriptor"]["DependsOn"]
        dep = next((d for d in deps if d["Name"] == "UsrObjects"), None)
        assert dep is not None and dep["UId"] == "5d2a1c3e-0000-4000-8000-000000000001", deps

        # arch-check reports no level-1 finding
        arch_out, arch_code = arch_check(ws / "packages", ws / "architecture.json")
        assert arch_code == 0 and "0 object(s) defined outside UsrObjects, 0 layer(s) adding columns" in arch_out, arch_out

        # Re-run is all '=' and byte-identical across packages and .creatio-bases
        after_first = _snapshot(ws)
        code, rerun_out = _run_apply(nocode_pkg, toon, "--project", project)
        assert code == 0, rerun_out
        rerun_lines = rerun_out.strip().splitlines()
        assert rerun_lines == [
            "= UsrObjects/UsrContractType: 0 columns unchanged",
            "= UsrObjects/UsrContract: 7 columns unchanged",
            "= UsrNoCode/UsrContract: replacing unchanged",
        ], rerun_lines
        assert _snapshot(ws) == after_first
    finally:
        shutil.rmtree(ws.parent, ignore_errors=True)


def test_apply_levels_updates_replacing_workspace_opt_and_no_architecture_fallback():
    ws = _copy_levels()
    try:
        objs_pkg = ws / "packages" / "UsrObjects"
        nocode_pkg = ws / "packages" / "UsrNoCode"
        project = ws / "project.json"
        toon = FIXTURES.parent / "UsrContract.toon"
        assert _run_apply(nocode_pkg, toon, "--project", project)[0] == 0

        # Update both structure (remove object flag t, add UsrCode) and replacing (toggle required, change/clear defaults, update description)
        updated = ws / "updated.toon"
        updated.write_text(
            "UsrContractType,Contract type,[PROJ-2] contract kinds,lookup\n"
            "UsrKindCode,Kind code,text,,r\n\n"
            "UsrContract,Contract,[PROJ-2] contracts updated\n"
            "UsrNumber,Number,text,,ip\n"
            "UsrType,Type,UsrContractType,,i\n"
            "UsrAccount,Account,Account,,i\n"
            "UsrOwner,Owner,Contact,,r\n"
            "UsrStartDate,Start date,date\n"
            "UsrAmount,Amount,dec2,,,25\n"
            "UsrActive,Active,bool\n"
            "UsrCode,Code,text,,r\n",
            encoding="utf-8",
        )
        code, out = _run_apply(nocode_pkg, updated, "--project", project)
        assert code == 0, out
        lines = out.strip().splitlines()
        assert "+ replacing UsrNoCode/UsrContractType" in lines, lines
        assert "~ replacing UsrNoCode/UsrContractType.UsrKindCode required" in lines, lines
        assert "~ object UsrObjects/UsrContract flags -track-changes" in lines, lines
        assert "+ column UsrObjects/UsrContract.UsrCode ShortText" in lines, lines
        assert "~ replacing UsrNoCode/UsrContract description '[PROJ-1] contracts register' -> '[PROJ-2] contracts updated'" in lines, lines
        assert "~ replacing UsrNoCode/UsrContract.UsrNumber -required" in lines, lines
        assert "~ replacing UsrNoCode/UsrContract.UsrOwner required" in lines, lines
        assert "~ replacing UsrNoCode/UsrContract.UsrAmount default 0 -> 25" in lines, lines
        assert "~ replacing UsrNoCode/UsrContract.UsrActive default True -> -" in lines, lines
        assert "~ replacing UsrNoCode/UsrContract.UsrCode required" in lines, lines

        l1_contract = EntitySchema(objs_pkg, "UsrContract")
        assert all("E2" not in c and "E12" not in c for c in l1_contract.own_columns())
        l4_contract = EntitySchema(nocode_pkg, "UsrContract")
        assert "E2" not in l4_contract.column("UsrNumber") and l4_contract.column("UsrOwner")["E2"] == 1
        assert l4_contract.column("UsrCode")["E2"] == 1 and l4_contract.column("UsrAmount")["E12"] == {"FB1": 1, "FB2": "25"}
        assert "E12" not in l4_contract.column("UsrActive") and l4_contract.errors() == []
        assert EntitySchema(nocode_pkg, "UsrContractType").column("UsrKindCode")["E2"] == 1
        assert arch_check(ws / "packages", ws / "architecture.json")[1] == 0
    finally:
        shutil.rmtree(ws.parent, ignore_errors=True)

    # No architecture in project.json: T01 behaviour unchanged (everything lands whole in --package)
    ws_plain = _copy_levels()
    try:
        plain_proj = ws_plain / "plain_project.json"
        plain_proj.write_text(json.dumps({"environment": {"platformVersion": "8.2.3"}}), encoding="utf-8")
        nocode_pkg = ws_plain / "packages" / "UsrNoCode"
        objs_pkg = ws_plain / "packages" / "UsrObjects"
        code, out = _run_apply(nocode_pkg, FIXTURES.parent / "UsrContract.toon", "--project", plain_proj)
        assert code == 0, out
        assert "+ object UsrContract (BaseEntity) track-changes" in out.splitlines()
        assert not (objs_pkg / "Schemas").exists()
        whole = EntitySchema(nocode_pkg, "UsrContract")
        assert not whole.replacing and whole.column("UsrNumber")["E2"] == 1 and whole.column("UsrAmount")["E12"] == {"FB1": 1, "FB2": "0"}
    finally:
        shutil.rmtree(ws_plain.parent, ignore_errors=True)

    # --package is already the level-1 package: same package -> lands whole in UsrObjects
    ws_same = _copy_levels()
    try:
        objs_pkg = ws_same / "packages" / "UsrObjects"
        code, out = _run_apply(objs_pkg, FIXTURES.parent / "UsrContract.toon", "--project", ws_same / "project.json")
        assert code == 0, out
        assert "+ object UsrContract (BaseEntity) track-changes" in out.splitlines()
        assert EntitySchema(objs_pkg, "UsrContract").column("UsrNumber")["E2"] == 1
        assert not (ws_same / "packages" / "UsrNoCode" / "Schemas").exists()
    finally:
        shutil.rmtree(ws_same.parent, ignore_errors=True)

    # --workspace when the features package lives outside the workspace folder, plus stop on missing structure package
    ws_ext = _copy_levels()
    try:
        ext_pkg = ws_ext.parent / "elsewhere" / "UsrNoCode"
        shutil.move(str(ws_ext / "packages" / "UsrNoCode"), str(ext_pkg))
        code, out = _run_apply(ext_pkg, FIXTURES.parent / "UsrContract.toon", "--project", ws_ext / "project.json", "--workspace", ws_ext)
        assert code == 0 and "+ replacing UsrNoCode/UsrContract" in out.splitlines(), out
        assert EntitySchema(ext_pkg, "UsrContract").column("UsrNumber")["E2"] == 1

        shutil.rmtree(ws_ext / "packages" / "UsrObjects")
        code, out = _run_apply(ext_pkg, FIXTURES.parent / "UsrContract.toon", "--project", ws_ext / "project.json", "--workspace", ws_ext)
        assert code == 1 and "stop:" in out and "UsrObjects" in out, out
    finally:
        shutil.rmtree(ws_ext.parent, ignore_errors=True)


def test_apply_push():
    from subprocess import CompletedProcess

    with tempfile.TemporaryDirectory() as tmp:
        package = Path(tmp) / "UsrPkg"
        shutil.copytree(FIXTURES, package)
        toon = FIXTURES.parent / "UsrContract.toon"
        before = _snapshot(package)
        with patch("objects.subprocess.run", return_value=CompletedProcess([], 7, "first line\npush summary\n")) as run:
            code, out = _run_apply(package, toon, "--push", "--dry-run", "-e", "dev")
            assert code == 0, out
            command = out.splitlines()[-1]
            assert "push.py" in command and "UsrPkg" in command and "-e dev" in command, command
            assert _snapshot(package) == before
            with contextlib.redirect_stderr(io.StringIO()) as err:
                code, out = _run_apply(package, toon, "--push")
            assert code == 2 and "--push requires -e/--env" in err.getvalue()
            assert _snapshot(package) == before
            invalid = Path(tmp) / "invalid.toon"
            invalid.write_text("UsrContract\n", encoding="utf-8")
            code, out = _run_apply(package, invalid, "--push", "-e", "dev")
            assert code == 1 and "stop:" in out, out
            run.assert_not_called()

            code, out = _run_apply(package, toon, "--push", "-e", "dev", "--probe", "--skip-drift", "--skip-sql-dates")
            assert code == 7 and out.splitlines()[-1] == "push summary", out
            assert "first line" not in out and "+ object UsrContract " in out, out
            assert run.call_args.args[0][2:] == [
                str(package), "-e", "dev", "--probe", "--skip-drift", "--skip-sql-dates",
            ]
            assert (package / "Schemas" / "UsrContract").is_dir()

            run.return_value = CompletedProcess([], 0, "")
            code, out = _run_apply(package, toon, "--push", "-e", "dev")
            assert code == 0 and out.splitlines()[-1].startswith("= UsrContract:"), out
            assert run.call_args.args[0][2:] == [str(package), "-e", "dev"]


def test_new_with_own_parent_in_same_package_and_dry_run():
    import objects

    tmp = copy()
    try:
        pkg = tmp / "UsrPkg"
        parent = EntitySchema(pkg, "UsrOrder")
        before = _snapshot(pkg)

        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
            assert objects.main(["new", str(pkg), "UsrSubOrder", "--caption", "Sub order", "--parent", "UsrOrder", "--dry-run"]) == 0
        assert '"Name": "UsrOrder"' in out.getvalue() and _snapshot(pkg) == before
        assert not (pkg / "Schemas" / "UsrSubOrder").exists()

        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
            assert objects.main(["new", str(pkg), "UsrSubOrder", "--caption", "Sub order", "--parent", "UsrOrder"]) == 0
        child = EntitySchema(pkg, "UsrSubOrder")
        assert child.descriptor.data["Parent"] == {"UId": parent.uid, "Name": "UsrOrder"}
        assert child.parent_name == "UsrOrder" and child.own_columns() == []
        parent_cols = {c["A2"] for c in parent.columns()}
        assert parent_cols.issubset({c["A2"] for c in child.columns()})
        assert "UsrName" in [c["A2"] for c in child.columns()] and "UsrAmount" in [c["A2"] for c in child.columns()]
        assert child.delta.unresolved == [] and child.errors() == []

        child.add_column("UsrSubCode", "ShortText", "Sub code")
        child.save()
        reloaded = EntitySchema(pkg, "UsrSubOrder")
        assert [c["A2"] for c in reloaded.own_columns()] == ["UsrSubCode"]
        assert len(reloaded.columns()) == len(parent.columns()) + 1
        assert reloaded.errors() == [] and reloaded.diff() == ""
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_apply_parent_child_fixture_builds_both_and_dry_run_is_pure():
    import objects

    tmp = copy()
    try:
        pkg = tmp / "UsrPkg"
        toon = FIXTURES.parent / "UsrParentChild.toon"
        before = _snapshot(pkg)

        code, dry_out = _run_apply(pkg, toon, "--dry-run")
        assert code == 0 and _snapshot(pkg) == before, dry_out
        assert not (pkg / "Schemas" / "UsrBaseDocument").exists()
        assert not (pkg / "Schemas" / "UsrInvoiceDocument").exists()

        code, out = _run_apply(pkg, toon)
        assert code == 0 and out == dry_out, (out, dry_out)
        lines = out.strip().splitlines()
        assert "+ object UsrBaseDocument (BaseEntity)" in lines, lines
        assert "+ object UsrInvoiceDocument (UsrBaseDocument)" in lines, lines

        base_doc = EntitySchema(pkg, "UsrBaseDocument")
        inv_doc = EntitySchema(pkg, "UsrInvoiceDocument")
        assert inv_doc.descriptor.data["Parent"] == {"UId": base_doc.uid, "Name": "UsrBaseDocument"}
        assert [c["A2"] for c in inv_doc.own_columns()] == ["UsrTotal", "UsrCustomer"]
        inv_meta = read(inv_doc.metadata_path)
        assert '"A2": "UsrDocNumber"' not in inv_meta and '"A2": "UsrDocDate"' not in inv_meta
        assert '"A2": "UsrTotal"' in inv_meta and '"A2": "UsrCustomer"' in inv_meta
        eff_names = [c["A2"] for c in inv_doc.columns()]
        for col_name in ("Id", "UsrDocNumber", "UsrDocDate", "UsrTotal", "UsrCustomer"):
            assert col_name in eff_names, eff_names
        assert inv_doc.errors() == [] and base_doc.errors() == []

        # Re-run is unchanged and byte-identical
        after_first = _snapshot(pkg)
        code, rerun_out = _run_apply(pkg, toon)
        assert code == 0 and _snapshot(pkg) == after_first, rerun_out
        assert rerun_out.strip().splitlines() == [
            "= UsrBaseDocument: 2 columns unchanged",
            "= UsrInvoiceDocument: 2 columns unchanged",
        ]

        # Re-run with a different parent stays a stop and writes nothing
        bad_parent = tmp / "bad_parent.toon"
        bad_parent.write_text("UsrInvoiceDocument,Invoice document,[PROJ-1] bad parent\nUsrTotal,Total,money,,,0\n", encoding="utf-8")
        code, bad_out = _run_apply(pkg, bad_parent)
        assert code == 1 and "stop:" in bad_out and "parent is UsrBaseDocument" in bad_out, bad_out
        assert _snapshot(pkg) == after_first

        # probe of the child lists inherited columns as inherited from UsrBaseDocument
        rows = [
            {"k": "table", "a": "UsrInvoiceDocument", "b": "BASE TABLE", "c": ""},
            {"k": "column", "a": "Id", "b": "uuid", "c": ""},
            {"k": "column", "a": "CreatedOn", "b": "timestamp without time zone", "c": ""},
            {"k": "column", "a": "CreatedById", "b": "uuid", "c": ""},
            {"k": "column", "a": "ModifiedOn", "b": "timestamp without time zone", "c": ""},
            {"k": "column", "a": "ModifiedById", "b": "uuid", "c": ""},
            {"k": "column", "a": "ProcessListeners", "b": "integer", "c": ""},
            {"k": "column", "a": "UsrDocNumber", "b": "character varying", "c": ""},
            {"k": "column", "a": "UsrDocDate", "b": "date", "c": ""},
            {"k": "column", "a": "UsrTotal", "b": "numeric", "c": ""},
            {"k": "column", "a": "UsrCustomerId", "b": "uuid", "c": ""},
            {"k": "index", "a": "idx_num", "b": 'CREATE INDEX idx_num ON "UsrInvoiceDocument" ("UsrDocNumber")', "c": ""},
            {"k": "index", "a": "idx_cust", "b": 'CREATE INDEX idx_cust ON "UsrInvoiceDocument" ("UsrCustomerId")', "c": ""},
            {"k": "index", "a": "idx_cb", "b": 'CREATE INDEX idx_cb ON "UsrInvoiceDocument" ("CreatedById")', "c": ""},
            {"k": "index", "a": "idx_mo", "b": 'CREATE INDEX idx_mo ON "UsrInvoiceDocument" ("ModifiedOn")', "c": ""},
            {"k": "index", "a": "idx_mb", "b": 'CREATE INDEX idx_mb ON "UsrInvoiceDocument" ("ModifiedById")', "c": ""},
            {"k": "fk", "a": "UsrCustomerId", "b": "Account", "c": "NO ACTION"},
        ]

        class FakeClio:
            def __init__(self, env):
                self.env = env

            def sql(self, _query):
                return rows

        with patch.object(objects, "Clio", FakeClio):
            probe_out = io.StringIO()
            with contextlib.redirect_stdout(probe_out):
                assert objects.main(["probe", str(pkg), "UsrInvoiceDocument", "--env", "dev", "--all"]) == 0
        text = probe_out.getvalue()
        assert "column UsrDocNumber: ShortText stored as character varying  (inherited from UsrBaseDocument)" in text, text
        assert "column UsrTotal: Money stored as numeric\n" in text, text
        assert "inherited from UsrBaseDocument (8):" in text and "UsrDocNumber" in text, text
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_own_parent_in_other_package_checks_depends_and_writes_nothing():
    import objects

    ws = _copy_levels()
    try:
        objs_pkg = ws / "packages" / "UsrObjects"
        nocode_pkg = ws / "packages" / "UsrNoCode"
        base_doc = EntitySchema.create(objs_pkg, "UsrBaseDocument", "Base document")
        base_doc.add_column("UsrDocNumber", "ShortText", "Document number")
        base_doc.save()
        Workspace.forget(ws / "packages")

        child_toon = ws / "child.toon"
        child_toon.write_text(
            "UsrInvoiceDocument,Invoice document,[PROJ-1] child in other pkg,UsrBaseDocument\n"
            "UsrTotal,Total,money\n",
            encoding="utf-8",
        )
        before = _snapshot(ws)

        # Missing dependency: both `new --parent` and `apply` stop and write nothing
        err = io.StringIO()
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(err):
            code = objects.main(["new", str(nocode_pkg), "UsrInvoiceDocument", "--caption", "Invoice", "--parent", "UsrBaseDocument"])
        assert code == 1 and "stop: parent UsrBaseDocument lives in UsrObjects:" in err.getvalue(), (code, err.getvalue())
        assert "push.py deps" in err.getvalue() and "UsrObjects" in err.getvalue(), err.getvalue()
        assert _snapshot(ws) == before

        code, out = _run_apply(nocode_pkg, child_toon)
        assert code == 1 and "stop: parent UsrBaseDocument lives in UsrObjects:" in out, (code, out)
        assert "push.py deps" in out and "UsrObjects" in out, out
        assert _snapshot(ws) == before

        # After adding UsrObjects to UsrNoCode's DependsOn, apply succeeds
        desc_path = nocode_pkg / "descriptor.json"
        desc = json.loads(desc_path.read_text(encoding="utf-8-sig"))
        desc["Descriptor"]["DependsOn"].append({
            "UId": "5d2a1c3e-0000-4000-8000-000000000001",
            "PackageVersion": "7.8.0",
            "Name": "UsrObjects",
        })
        desc_path.write_text(json.dumps(desc, indent=2), encoding="utf-8-sig")

        code, out = _run_apply(nocode_pkg, child_toon)
        assert code == 0 and "+ object UsrInvoiceDocument (UsrBaseDocument)" in out.splitlines(), out
        child = EntitySchema(nocode_pkg, "UsrInvoiceDocument")
        assert child.parent_name == "UsrBaseDocument" and child.column("UsrDocNumber") and child.column("UsrTotal")
        assert [c["A2"] for c in child.own_columns()] == ["UsrTotal"] and child.errors() == []
    finally:
        shutil.rmtree(ws.parent, ignore_errors=True)


def test_own_parent_missing_stops_without_writing():
    import objects

    tmp = copy()
    try:
        pkg = tmp / "UsrPkg"
        before = _snapshot(pkg)

        err = io.StringIO()
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(err):
            code = objects.main(["new", str(pkg), "UsrChild", "--caption", "Child", "--parent", "UsrNoSuchParent"])
        assert code == 2 and "parent UsrNoSuchParent: not an object of the package or its workspace" in err.getvalue(), (code, err.getvalue())
        assert _snapshot(pkg) == before

        missing_toon = tmp / "missing.toon"
        missing_toon.write_text("UsrChild,Child,[PROJ-1] missing parent,UsrNoSuchParent\n", encoding="utf-8")
        code, out = _run_apply(pkg, missing_toon)
        assert code == 1 and "stop: parent UsrNoSuchParent: not an object of the package or its workspace" in out, (code, out)
        assert _snapshot(pkg) == before
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_column_default_now_writes_fixture_block():
    import objects

    fixture = json.loads((FIXTURES.parent / "system_defaults.json").read_text(encoding="utf-8"))
    tmp = copy()
    try:
        pkg = tmp / "UsrPkg"
        with contextlib.redirect_stdout(io.StringIO()):
            assert objects.main(["column", str(pkg), "UsrOrder", "default", "UsrDueDate", "now"]) == 0
            assert objects.main(["column", str(pkg), "UsrOrder", "add", "UsrShipDate", "--type", "Date", "--default", "now"]) == 0
        e = EntitySchema(pkg, "UsrOrder")
        dt_e12 = e.column("UsrDueDate")["E12"]
        d_e12 = e.column("UsrShipDate")["E12"]
        assert dt_e12 == fixture["now:DateTime"]["E12"] and list(dt_e12.items()) == list(fixture["now:DateTime"]["E12"].items())
        assert d_e12 == fixture["now:Date"]["E12"] and list(d_e12.items()) == list(fixture["now:Date"]["E12"].items())
        assert e.errors() == []
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_column_default_user_writes_fixture_block():
    import objects

    fixture = json.loads((FIXTURES.parent / "system_defaults.json").read_text(encoding="utf-8"))
    tmp = copy()
    try:
        pkg = tmp / "UsrPkg"
        with contextlib.redirect_stdout(io.StringIO()):
            assert objects.main(["column", str(pkg), "UsrOrder", "default", "UsrContact", "user"]) == 0
            assert objects.main(["column", str(pkg), "UsrOrder", "add", "UsrOwnerUser", "--type", "Lookup", "--ref", "SysAdminUnit", "--default", "user"]) == 0
        e = EntitySchema(pkg, "UsrOrder")
        c_e12 = e.column("UsrContact")["E12"]
        u_e12 = e.column("UsrOwnerUser")["E12"]
        assert c_e12 == fixture["user:Contact"]["E12"] and list(c_e12.items()) == list(fixture["user:Contact"]["E12"].items())
        assert u_e12 == fixture["user:SysAdminUnit"]["E12"] and list(u_e12.items()) == list(fixture["user:SysAdminUnit"]["E12"].items())
        assert e.errors() == []
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_system_default_wrong_column_type_raises():
    import objects

    tmp = copy()
    try:
        pkg = tmp / "UsrPkg"
        e = EntitySchema(pkg, "UsrOrder")
        for fn, msg in (
            (lambda: e.set_default("UsrName", "now"), "now needs a date or date-time column"),
            (lambda: e.add_column("UsrBadNow", "ShortText", "Bad", default="now"), "now needs a date or date-time column"),
            (lambda: e.set_default("UsrName", "user"), "user needs a Contact or SysAdminUnit lookup"),
            (lambda: e.set_default("UsrStatus", "user"), "user needs a Contact or SysAdminUnit lookup"),
            (lambda: e.add_column("UsrBadUser", "Lookup", "Bad", ref="Account", default="user"), "user needs a Contact or SysAdminUnit lookup"),
        ):
            try:
                fn()
                raise AssertionError(f"must raise {msg!r}")
            except ValueError as err:
                assert str(err) == msg, err
        assert "UsrBadNow" not in [c["A2"] for c in e.columns()]
        assert "UsrBadUser" not in [c["A2"] for c in e.columns()]

        err = io.StringIO()
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(err):
            code = objects.main(["column", str(pkg), "UsrOrder", "default", "UsrName", "now"])
        assert code == 2 and "now needs a date or date-time column" in err.getvalue(), (code, err.getvalue())
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_apply_system_defaults_and_rerun_prints_only_equal():
    fixture = json.loads((FIXTURES.parent / "system_defaults.json").read_text(encoding="utf-8"))
    tmp = copy()
    try:
        pkg = tmp / "UsrPkg"
        toon = tmp / "defaults.toon"
        toon.write_text(
            "UsrDefaults,Defaults,[PROJ-1] system defaults\n"
            "UsrMoment,Moment,datetime,,,now\n"
            "UsrDay,Day,date,,,now\n"
            "UsrAuthor,Author,Contact,,,user\n"
            "UsrLogin,Login,SysAdminUnit,,,user\n",
            encoding="utf-8",
        )
        code, out = _run_apply(pkg, toon)
        assert code == 0, out
        e = EntitySchema(pkg, "UsrDefaults")
        assert e.column("UsrMoment")["E12"] == fixture["now:DateTime"]["E12"]
        assert e.column("UsrDay")["E12"] == fixture["now:Date"]["E12"]
        assert e.column("UsrAuthor")["E12"] == fixture["user:Contact"]["E12"]
        assert e.column("UsrLogin")["E12"] == fixture["user:SysAdminUnit"]["E12"]
        assert e.errors() == []

        before = _snapshot(pkg)
        code, rerun_out = _run_apply(pkg, toon)
        assert code == 0, rerun_out
        lines = rerun_out.strip().splitlines()
        assert lines and all(line.startswith("= ") for line in lines), lines
        assert _snapshot(pkg) == before
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_apply_diff_constant_to_now_and_clear():
    fixture = json.loads((FIXTURES.parent / "system_defaults.json").read_text(encoding="utf-8"))
    tmp = copy()
    try:
        pkg = tmp / "UsrPkg"
        toon1 = tmp / "step1.toon"
        toon1.write_text(
            "UsrLog,Log,[PROJ-1] log\n"
            "UsrWhen,When,date,,,0\n",
            encoding="utf-8",
        )
        assert _run_apply(pkg, toon1)[0] == 0

        toon2 = tmp / "step2.toon"
        toon2.write_text(
            "UsrLog,Log,[PROJ-1] log\n"
            "UsrWhen,When,date,,,now\n",
            encoding="utf-8",
        )
        code, out = _run_apply(pkg, toon2)
        assert code == 0, out
        lines = out.strip().splitlines()
        assert "~ column UsrLog.UsrWhen default 0 -> now" in lines, lines
        assert EntitySchema(pkg, "UsrLog").column("UsrWhen")["E12"] == fixture["now:Date"]["E12"]

        toon3 = tmp / "step3.toon"
        toon3.write_text(
            "UsrLog,Log,[PROJ-1] log\n"
            "UsrWhen,When,date\n",
            encoding="utf-8",
        )
        code, out = _run_apply(pkg, toon3)
        assert code == 0, out
        assert "~ column UsrLog.UsrWhen default now -> -" in out.strip().splitlines(), out
        assert "E12" not in EntitySchema(pkg, "UsrLog").column("UsrWhen")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_new_with_stock_parent_matches_export_and_fetches_missing_metadata():
    import objects
    from creatio_schemas.entity.catalog import STOCK_ENTITIES, stock_parent

    with tempfile.TemporaryDirectory() as tmp:
        pkg = Path(tmp) / "UsrPkg"
        pkg.mkdir()
        uid = "5d2a1c3e-0000-4000-8000-00000000000"
        (pkg / "descriptor.json").write_text(json.dumps({"Descriptor": {"Name": "UsrPkg", "UId": uid + "0"}}))
        args = ["new", str(pkg), "UsrOrderFile", "--parent", "File", "--caption", "Order file"]
        with patch("creatio_schemas.entity.schema.new_uid", side_effect=[uid + "1", uid + "2"]), \
                contextlib.redirect_stdout(io.StringIO()):
            assert objects.main(args) == 0
        item = EntitySchema(pkg, "UsrOrderFile")
        assert item.metadata_path.read_bytes() == (HERE / "fixtures" / "UsrOrderFile.metadata.json").read_bytes()
        assert item.parent_uid == STOCK_ENTITIES["File"] and item.column("Data")

        # A parent outside the shipped assets uses the same cache format as objects.py base.
        base_uid = STOCK_ENTITIES["Account"]
        base = {"uid": base_uid, "object": "Account", "package": "UsrPkg", "env": "dev", "fetched": "2026-12-06",
                "caption": "Account", "chain": ["UsrPkg"],
                "schema": {**stock_parent(STOCK_ENTITIES["File"]), "UId": base_uid}}
        args = ["new", str(pkg), "UsrAccount", "--parent", "Account", "--caption", "Account"]
        with contextlib.redirect_stderr(io.StringIO()) as error:
            assert objects.main(args) == 2
        assert "offline asset or --env" in error.getvalue()
        with patch("creatio_schemas.entity.schema.fetch_base", return_value=base) as fetch, \
                contextlib.redirect_stdout(io.StringIO()):
            assert objects.main([*args, "--env", "dev", "--dry-run"]) == 0
            assert not (pkg / "Schemas" / "UsrAccount").exists() and load_base(pkg, "Account") is None
            assert objects.main([*args, "--env", "dev"]) == 0
            assert objects.main([*args[:2], "UsrShipment", *args[3:], "--dry-run"]) == 0
        assert [call.args[1:] for call in fetch.call_args_list] == [("Account", "UsrPkg")] * 2
        assert load_base(pkg, "Account") == base
        assert EntitySchema(pkg, "UsrAccount").parent_uid == base_uid


def test_apply_stops_on_an_indented_row_in_an_objects_file():
    from creatio_schemas.entity.apply import apply_file

    tmp = copy()
    try:
        file = tmp / "x.toon"
        file.write_text("UsrBad,Bad,[PROJ-1] ok\nUsrVal,Val,text\n  UsrSub,Sub,text\n", encoding="utf-8")
        lines = apply_file(tmp / "UsrPkg", file, dry_run=True)
        assert any("row 2: indented rows have no meaning in an objects file" in line for line in lines), lines
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            print("ok", name)
