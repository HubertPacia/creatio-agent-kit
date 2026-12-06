"""Checks for the user-task tools:  python tests/test_usertask_tools.py  (the fixture is a real user task, names made generic)."""

import contextlib
import io
import shutil
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
TOOLS = HERE.parent.parent
sys.path.insert(0, str(TOOLS))
sys.path.insert(0, str(HERE.parent))

from creatio_schemas.describe import describe_item, describe_package  # noqa: E402
from creatio_schemas.usertask import UserTaskSchema  # noqa: E402
from usertask import main  # noqa: E402

FIXTURES = HERE / "fixtures" / "UsrPkg"


def read(path: Path) -> str:
    with open(path, encoding="utf-8", newline="") as fh:
        return fh.read()


def test_round_trip_keeps_images_in_resources():
    task = UserTaskSchema(FIXTURES, "UsrRunCase_UserTask")
    for path, (text, bom) in task.files().items():
        assert read(path) == ("﻿" if bom else "") + text, path
    assert task.diff() == ""
    assert 'Type="Image" ContentType="Data" FileExtension=".svg"' in task.resources.render("en-US")


def test_describe_and_queries():
    task = UserTaskSchema(FIXTURES, "UsrRunCase_UserTask")
    text = task.describe()
    assert "user task, interactive" in text
    assert "RecordId                     Guid         In        required" in text
    assert "protected override bool InternalExecute(ProcessExecutingContext context)" in text
    assert "UsrCaseHelper" in task.method("InternalExecute") and task.method("InternalExecute").rstrip().endswith("}")
    assert describe_item(FIXTURES, "UsrRunCase_UserTask", "params direction=In").count("\n") == 2
    assert '"A2": "DcmSchemaName"' in describe_item(FIXTURES, "UsrRunCase_UserTask", "param DcmSchemaName")
    assert describe_item(FIXTURES, "UsrRunCase_UserTask", "methods").count("\n") == 4
    assert "RunDcmCase" in describe_item(FIXTURES, "UsrRunCase_UserTask", "method InternalExecute")
    assert "user-task" in describe_package(FIXTURES) and "3 params, 5 methods, interactive" in describe_package(FIXTURES)


def test_edit_and_create():
    tmp = Path(tempfile.mkdtemp()) / "packages"
    shutil.copytree(FIXTURES, tmp / "UsrPkg")
    try:
        task = UserTaskSchema(tmp / "UsrPkg", "UsrRunCase_UserTask")
        p = task.add_param("Note", "Text", "Out", "Note", required=False)
        assert p["L12"] == 1 and "L6" not in p
        task.rename_param("DcmSchemaName", "CaseName")
        task.remove_param("EntitySchemaName")
        assert task.errors() == []
        task.save()
        again = UserTaskSchema(tmp / "UsrPkg", "UsrRunCase_UserTask")
        assert [x["A2"] for x in again.params] == ["RecordId", "CaseName", "Note"]
        assert again.resources.get("Parameters.CaseName.Caption") == "DcmSchemaName" and again.resources.get("Parameters.Note.Caption") == "Note"
        assert again.resources.get("LargeSvgImage") is not None  # images survive an edit
        new = UserTaskSchema.create(tmp / "UsrPkg", "UsrNotify_UserTask", "Notify owner", [("RecordId", "Guid", "In", "Record", True), ("Sent", "Boolean", "Out")])
        reloaded = UserTaskSchema(tmp / "UsrPkg", "UsrNotify_UserTask")
        assert reloaded.errors() == [] and len(reloaded.params) == 2 and reloaded.params[0]["L6"] is True
        assert "partial class UsrNotify_UserTask" in reloaded.source and "InternalExecute" in reloaded.methods()[0]
        assert reloaded.schema["FK7"] is True and reloaded.interactive is False
        assert "UsrNotify_UserTask" in describe_package(tmp / "UsrPkg", "user-task")
        assert not reloaded.generated_path.exists()  # no project in the package: nothing to compile
        (tmp / "UsrPkg" / "Files").mkdir()
        (tmp / "UsrPkg" / "Files" / "UsrPkg.csproj").write_text("<Project />")
        reloaded.add_param("Amount", "Money", "In", "Amount")
        reloaded.save()
        generated = read(reloaded.generated_path)
        assert generated.startswith("﻿namespace Terrasoft.Core.Process.Configuration")
        assert "public partial class UsrNotify_UserTask : ProcessUserTask" in generated
        assert "public virtual Guid RecordId {" in generated and "public virtual bool Sent {" in generated and "public virtual Decimal Amount {" in generated
        assert 'writer.WriteValue("Sent", Sent, false);' in generated and "Amount = reader.GetValue<System.Decimal>();" in generated
        assert f'ResourceManager = "{reloaded.uid.replace("-", "")}"' in generated
        assert UserTaskSchema(tmp / "UsrPkg", "UsrNotify_UserTask").diff() == ""
    finally:
        shutil.rmtree(tmp.parent, ignore_errors=True)


def test_lookup_param_writes_the_reference_uid_and_name():
    from creatio_schemas.entity.catalog import STOCK_ENTITIES

    tmp = Path(tempfile.mkdtemp()) / "packages"
    shutil.copytree(FIXTURES, tmp / "UsrPkg")
    try:
        task = UserTaskSchema(tmp / "UsrPkg", "UsrRunCase_UserTask")
        p = task.add_param("Owner", "Lookup", "In", "Owner", ref_schema="Contact")
        assert p["L9"] == STOCK_ENTITIES["Contact"] and p["L16"] == "Contact"
        assert list(p).index("L9") == list(p).index("L8") + 1  # the platform's key order
        by_uid = task.add_param("Company", "Lookup", "In", "Company", ref_schema=STOCK_ENTITIES["Account"].upper())
        assert by_uid["L16"] == "Account" and by_uid["L9"] == STOCK_ENTITIES["Account"]
        try:
            task.add_param("Other", "Lookup", ref_schema="UsrNowhere")
            raise AssertionError("must be refused")
        except KeyError as err:
            assert "--env" in str(err)
        task.save()
        text = UserTaskSchema(tmp / "UsrPkg", "UsrRunCase_UserTask").describe()
        assert f"-> Contact ({STOCK_ENTITIES['Contact']})" in text, text
    finally:
        shutil.rmtree(tmp.parent, ignore_errors=True)


def test_new_param_names_the_object_of_a_lookup():
    from usertask import parse_param

    assert parse_param("Owner:Lookup:In:required:Contact") == ("Owner", "Lookup", "In", "", True, "Contact")
    assert parse_param("Owner:Lookup:::Contact")[2:] == ("In", "", False, "Contact")
    try:
        parse_param("a:b:c:d:e:f")
        raise AssertionError("six segments must be refused")
    except ValueError as err:
        assert "Name:Type[:Direction[:required[:RefObject]]]" in str(err)
    tmp = Path(tempfile.mkdtemp()) / "packages"
    shutil.copytree(FIXTURES, tmp / "UsrPkg")
    try:
        UserTaskSchema.create(tmp / "UsrPkg", "UsrPick_UserTask", "Pick", [parse_param("Owner:Lookup:In:required:Contact")])
        p = UserTaskSchema(tmp / "UsrPkg", "UsrPick_UserTask").params[0]
        assert p["L16"] == "Contact" and p["L9"] and p["L6"] is True
    finally:
        shutil.rmtree(tmp.parent, ignore_errors=True)


def test_cli():
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        assert main(["inspect", str(FIXTURES), "UsrRunCase_UserTask"]) == 0
        assert main(["method", str(FIXTURES), "UsrRunCase_UserTask", "InternalExecute"]) == 0
    assert "parameters:" in out.getvalue() and "RunDcmCase" in out.getvalue()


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
                assert main(["new", str(pkg), "UsrStamp_UserTask", "--caption", "Stamp"] + extra) == 0
            props = json.loads((pkg / "Schemas" / "UsrStamp_UserTask" / "properties.json").read_text(encoding="utf-8-sig"))["Properties"]
            stamps.append(props["CreatedInVersion"])
        assert stamps == ["8.2.3.1351", "8.3.2.0"], stamps
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_wait_probe_export_round_trips_and_new_interactive_matches_it():
    import json

    exported_pkg = HERE / "fixtures" / "UsrWaitProbe"
    exported = UserTaskSchema(exported_pkg, "UsrWaitProbe_UserTask")
    for path, (text, bom) in exported.files().items():
        assert read(path) == ("﻿" if bom else "") + text, path
    assert exported.diff() == ""

    tmp = Path(tempfile.mkdtemp()) / "packages"
    shutil.copytree(FIXTURES, tmp / "UsrPkg")
    try:
        pkg = tmp / "UsrPkg"
        with contextlib.redirect_stdout(io.StringIO()):
            assert main(["new", str(pkg), "UsrWait_UserTask", "--caption", "Wait", "--interactive"]) == 0
            assert main(["new", str(pkg), "UsrSync_UserTask", "--caption", "Sync"]) == 0
        interactive = UserTaskSchema(pkg, "UsrWait_UserTask")
        sync = UserTaskSchema(pkg, "UsrSync_UserTask")
        fk = lambda s: {k: v for k, v in s.schema.items() if k.startswith("FK")}
        assert fk(interactive) == fk(exported), (fk(interactive), fk(exported))
        assert list(interactive.schema).index("FK4") < list(interactive.schema).index("FK7")
        exp_props = json.loads(read(exported.dir / "properties.json").lstrip("﻿"))["Properties"]
        got_props = json.loads(read(interactive.dir / "properties.json").lstrip("﻿"))["Properties"]
        assert got_props["IsInteractive"] == exp_props["IsInteractive"] == "True"
        assert "return false;" in exported.method("InternalExecute")
        assert "return false;" in interactive.method("InternalExecute")
        assert interactive.errors() == []
        # Non-interactive keeps the synchronous skeleton without FK4
        assert "FK4" not in sync.schema and sync.interactive is False
        assert "return true;" in sync.method("InternalExecute")
    finally:
        shutil.rmtree(tmp.parent, ignore_errors=True)


if __name__ == "__main__":
    for fn in [v for k, v in list(globals().items()) if k.startswith("test_")]:
        fn()
        print("ok", fn.__name__)
