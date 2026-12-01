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

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent.parent))
sys.path.insert(0, str(HERE.parent))

from creatio_schemas import EntitySchema  # noqa: E402
from creatio_schemas.diff import SchemaDiff, path_of  # noqa: E402
from creatio_schemas.entity.hierarchy import merge_order  # noqa: E402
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


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            print("ok", name)
