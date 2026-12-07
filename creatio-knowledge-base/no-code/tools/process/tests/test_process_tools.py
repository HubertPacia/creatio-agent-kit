"""
Checks for the process tools. Pure standard library:  python tests/test_process_tools.py
(also collected by pytest). The fixtures are two real processes exported from Creatio 8.2.3.
"""

import json
import shutil
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent.parent))

from creatio_schemas import ProcessSchema, rename_schema  # noqa: E402
from creatio_schemas.process import ELEMENT_KINDS, TASK_ALIASES, USER_TASKS, short_type  # noqa: E402

FIXTURES = HERE / "fixtures" / "UsrPkg"


def read(path: Path) -> str:
    with open(path, encoding="utf-8", newline="") as fh:
        return fh.read()


def test_round_trip_is_byte_identical():
    for name in ("UsrProcess_0d4c445", "UsrDeleteOldLogs_Process"):
        p = ProcessSchema(FIXTURES, name)
        files = p.files()
        for path, (text, bom) in files.items():
            assert read(path) == ("﻿" if bom else "") + text, path
        p.describe()
        assert p.files() == files and p.diff() == ""  # reading never changes the metadata


def test_inspect_decodes_user_task_and_captions():
    p = ProcessSchema(FIXTURES, "UsrDeleteOldLogs_Process")
    text = p.describe()
    assert "DeleteDataUserTask1 [DeleteDataUserTask]" in text
    assert "cron '0 0 0 * * ? *'" in text
    assert p.resources.get("BaseElements.DeleteDataUserTask1.Caption", "uk-UA") is None  # designer writes element captions to en-US only
    assert p.validate() == []


def test_build_process_from_scratch():
    tmp = Path(tempfile.mkdtemp())
    try:
        pkg = tmp / "UsrPkg"
        shutil.copytree(FIXTURES, pkg)
        p = ProcessSchema.create(pkg, "UsrDemo_Process", "Demo", ["en-US", "ru-RU"])
        p.add_param("Counter", "Integer", "Variable", "Counter", 1)
        p.add_param("Verdict", "Text", "Out", "Verdict")
        p.add_element("formula", "Compute", "Add 41", after="StartEvent1", before="TerminateEvent1")
        p.set_formula("Compute", "{Parameter:Counter} + 41", "Counter")
        p.add_element("exclusiveGateway", "Check", after="Compute", before="TerminateEvent1")
        p.add_element("formula", "Big", "big", after="Check", before="TerminateEvent1")
        p.set_formula("Big", '"big"', "Verdict")
        p.set_condition("SequenceFlow3", "{Parameter:Counter} > 10")
        read_el = p.add_element("readData", "ReadTests", "Read tests", after="StartEvent1", before="Compute")
        p.set_entity(read_el, "UsrPkg")
        p.set_caption("Compute", "Прибавить 41", ["ru-RU"])
        p.save()

        q = ProcessSchema(pkg, "UsrDemo_Process")
        assert q.validate() == []
        names = [e["A2"] for e in q.elements]
        # every node precedes every flow: the platform resolves flow endpoints while reading
        first_flow = next(i for i, e in enumerate(q.elements) if short_type(e).endswith("Flow"))
        assert all(not short_type(e).endswith("Flow") for e in q.elements[:first_flow])
        assert all(short_type(e).endswith("Flow") for e in q.elements[first_flow:])
        assert "ConditionalSequenceFlow3" in names
        assert q.element("ConditionalSequenceFlow3")["CI4"] == 2
        assert "{Parameter:Counter} > 10" == q.expressions.decode(q.element("ConditionalSequenceFlow3")["CI3"])
        assert q.element("Compute")["HS1"] == q.param("Counter")["UId"]
        rt = q.element("ReadTests")
        assert q.element_param(rt, "ResultEntity")["L9"] == "8e9352c9-3362-4c77-8dc2-acbb079c1040"
        filters = json.loads(q.element_param(rt, "DataSourceFilters")["L8"]["GS2"])
        assert json.loads(filters["dataSourceFilters"])["rootSchemaName"] == "UsrPkg"
        assert len(q.mappings) == len(q.element_params(rt))
        expected = USER_TASKS["ReadDataUserTask"]["captions"]["Parameters.ResultType.Caption"]
        assert q.resources.get("BaseElements.ReadTests.Parameters.ResultType.Caption", "ru-RU") == expected["ru-RU"]
        assert q.resources.get("BaseElements.ReadTests.Parameters.ResultType.Caption", "en-US") == expected["en-US"]
        assert q.resources.get("BaseElements.Compute.Caption", "ru-RU") == "Прибавить 41"
        assert '"Caption": "Demo"' in q.descriptor.text and "\\/Date(" in q.descriptor.text

        q.rename_element("Compute", "AddFortyOne")
        assert q.resources.get("BaseElements.AddFortyOne.Caption") == "Add 41"
        q.remove_element("Big")
        assert "ConditionalSequenceFlow3" not in [e["A2"] for e in q.elements]
        assert q.validate() == []

        report = rename_schema(pkg, "UsrDemo_Process", "UsrRenamed_Process", apply=True)
        assert any("Schemas\\UsrDemo_Process -> Schemas\\UsrRenamed_Process" in r.replace("/", "\\") for r in report)
        r = ProcessSchema(pkg, "UsrRenamed_Process")
        assert r.uid == q.uid and r.name == "UsrRenamed_Process"
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_every_element_kind_builds_and_validates():
    tmp = Path(tempfile.mkdtemp())
    try:
        pkg = tmp / "UsrPkg"
        shutil.copytree(FIXTURES, pkg)
        p = ProcessSchema.create(pkg, "UsrAll_Process", "All kinds")
        p.add_param("Counter", "Integer", "Variable", "Counter", 1)
        prev = "StartEvent1"
        for i, kind in enumerate(ELEMENT_KINDS):
            el = p.add_element(kind, f"El{i}_{kind}", kind, after=None if kind.startswith("start") else prev)
            if kind.startswith("start"):
                p.add_flow(el["A2"], "TerminateEvent1")
            else:
                prev = el["A2"]
            if kind == "startSignal":
                p.set_entity(el, "UsrPkg")
                assert el["FC2"] == "8e9352c9-3362-4c77-8dc2-acbb079c1040"
            if kind == "subProcess":
                p.set_calls(el, "UsrProcess_0d4c445")
                assert el["CK4"] == "5939a180-af82-42dd-bf53-23ea059da70a"
            if kind in ("throwMessage", "catchMessage"):
                p.set_message(el, "Msg")
        for i, task in enumerate(USER_TASKS):
            el = p.add_element(f"userTask:{task}", f"Task{i}", task, after=prev)
            assert len(p.element_params(el)) == len(USER_TASKS[task]["parameters"])
            results = [prm["A2"] for prm in el["BP2"] if prm.get("L13")]  # S45-T09: a page task's button flows need its result parameter
            assert results == (["PressedButtonCode"] if task in ("PreconfiguredPageUserTask", "AutoGeneratedPageUserTask") else []), (task, results)
            prev = el["A2"]
        for i, alias in enumerate(TASK_ALIASES):
            p.add_element(alias, f"Alias{i}", alias, after=prev)
            prev = f"Alias{i}"
        p.add_flow(prev, "TerminateEvent1")
        p.save()
        q = ProcessSchema(pkg, "UsrAll_Process")
        assert q.validate() == [], q.validate()
        assert len(q.nodes()) == 2 + len(ELEMENT_KINDS) + len(USER_TASKS) + len(TASK_ALIASES)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_command_line():
    import contextlib
    import io
    sys.path.insert(0, str(HERE.parent))
    import proc
    tmp = Path(tempfile.mkdtemp())
    try:
        pkg = tmp / "UsrPkg"
        shutil.copytree(FIXTURES, pkg)
        meta = pkg / "Schemas" / "UsrProcess_0d4c445" / "metadata.json"
        before = read(meta)
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            assert proc.main(["param", str(pkg), "UsrProcess_0d4c445", "add", "Counter", "--type", "Integer", "--dry-run"]) == 0
        assert '"A2": "Counter"' in out.getvalue() and read(meta) == before  # a dry run writes nothing
        with contextlib.redirect_stdout(io.StringIO()):
            assert proc.main(["param", str(pkg), "UsrProcess_0d4c445", "add", "Counter", "--type", "Integer"]) == 0
            assert proc.main(["element", str(pkg), "UsrProcess_0d4c445", "add", "Calc", "--kind", "formula", "--after", "StartEvent1"]) == 0
            assert proc.main(["element", str(pkg), "UsrProcess_0d4c445", "formula", "Calc", "{Parameter:Counter} + 1", "--result", "Counter"]) == 0
        with contextlib.redirect_stderr(io.StringIO()):
            assert proc.main(["element", str(pkg), "UsrProcess_0d4c445", "remove", "Nope"]) == 2
        q = ProcessSchema(pkg, "UsrProcess_0d4c445")
        assert q.expressions.decode(q.element("Calc")["CH1"]) == "{Parameter:Counter} + 1" and q.validate() == []
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_record_signals_modes_columns_and_conditions():
    import json
    tmp = Path(tempfile.mkdtemp()) / "packages"
    shutil.copytree(FIXTURES, tmp / "UsrPkg")
    try:
        pkg = tmp / "UsrPkg"
        p = ProcessSchema.create(pkg, "UsrSignals_Process", "Signals")
        start = p.add_element("startSignal", "OnOrderChange", "On order change")
        p.set_signal(start, "UsrPkg", "added,modified", ["UsrName", "UsrIsActive"], "UsrNumber > 100; UsrIsActive = true; UsrContactLookup is not null")
        assert start["FC2"] == "8e9352c9-3362-4c77-8dc2-acbb079c1040" and start["DZ5"] == 3 and start["DZ3"] is True and start["DZ2"] is False
        assert start["DZ11"] is True and len(json.loads(start["DZ12"])) == 2 and start["DZ8"] is True
        outer = json.loads(start["DZ13"])
        edit, run = json.loads(outer["serializedFilterEditData"]), json.loads(outer["dataSourceFilters"])
        kinds = sorted(i["className"] for i in edit["items"].values())
        assert kinds == ["Terrasoft.CompareFilter", "Terrasoft.CompareFilter", "Terrasoft.IsNullFilter"] and edit["rootSchemaName"] == "UsrPkg"
        assert len(run["items"]) == 3 and all("className" not in i for i in run["items"].values())
        gt = next(i for i in edit["items"].values() if i["leftExpression"]["columnPath"] == "UsrNumber")
        assert gt["comparisonType"] == 7 and gt["rightExpression"]["parameter"]["value"] == 100 and gt["dataValueType"] == 4
        filled = next(i for i in edit["items"].values() if i["leftExpression"]["columnPath"] == "UsrContactLookup")
        assert filled["comparisonType"] == 2 and filled["isNull"] is False  # 2 = IsNotNull; 15 / 16 are Exists / NotExists
        flag = next(i for i in edit["items"].values() if i["leftExpression"]["columnPath"] == "UsrIsActive")
        assert flag["rightExpression"]["parameter"]["value"] is True and flag["dataValueType"] == 12
        assert p.describe_signal(start) == ("record signal: UsrPkg added or modified (columns: UsrName, UsrIsActive); "
                                            "when UsrPkg where UsrNumber > 100 and UsrIsActive = True and UsrContactLookup is not null")
        # a named (non-record) signal on a catch element, then back to a record one
        catch = p.add_element("catchSignal", "WaitSig", "Wait", after="OnOrderChange")
        p.set_message(catch, "OrderClosed")
        assert catch["CA1"] == "OrderClosed" and catch["CA2"] is True and catch["CA3"] is False and p.describe_signal(catch) == "signal 'OrderClosed'"
        p.set_signal(catch, "UsrPkg", "deleted")
        assert catch["CA3"] is True and catch["CA5"] == 4 and catch["CA6"] == start["FC2"] and "CA13" in catch
        p.add_flow("WaitSig", "TerminateEvent1")
        p.save()
        again = ProcessSchema(pkg, "UsrSignals_Process")
        assert again.describe_signal(again.element("OnOrderChange")).startswith("record signal: UsrPkg added or modified")
        assert again.errors() == []
        for bad in (lambda: p.set_signal(start, on="renamed"), lambda: p.set_signal(start, columns=["Nope"]), lambda: p.set_signal(start, condition="UsrNumber ~ 1")):
            try:
                bad()
                raise AssertionError("expected an error")
            except (ValueError, KeyError):
                pass
    finally:
        shutil.rmtree(tmp.parent, ignore_errors=True)


def test_record_values_and_sub_process_mappings():
    import contextlib
    import io
    sys.path.insert(0, str(HERE.parent))
    import proc
    tmp = Path(tempfile.mkdtemp()) / "packages"
    shutil.copytree(FIXTURES, tmp / "UsrPkg")
    try:
        pkg = tmp / "UsrPkg"
        child = ProcessSchema(pkg, "UsrProcess_0d4c445")
        child.add_param("RecordId", "Guid", "In", "Record")
        child.add_param("Note", "Text", "In", "Note")
        child.save()
        p = ProcessSchema.create(pkg, "UsrValues_Process", "Values")
        p.add_param("StatusId", "Guid", "Variable", "Status")
        add = p.add_element("addData", "AddTest", "Add test", after="StartEvent1", before="TerminateEvent1")
        p.set_entity(add, "UsrPkg")
        p.set_record_values(add, {"UsrNumber": 100, "UsrName": 'Say "hi"', "UsrIsActive": "true", "UsrContactLookup": "{Parameter:StatusId}",
                                  "UsrAccount": "c4ed336c-3e9b-40fe-8b82-5632476472b4", "UsrAmount": "null"})
        p.set_record_values(add, {"UsrNumber": "200"})  # a column set again keeps its place and item id
        change = p.add_element("changeData", "MarkTest", "Mark test", after="AddTest", before="TerminateEvent1")
        p.set_entity(change, "UsrPkg")
        p.set_record_values(change, {"UsrComment": "{Element:AddTest.Parameter:RecordId}"}, expression=True)
        sub = p.add_element("subProcess", "CallChild", "Call child", after="MarkTest", before="TerminateEvent1")
        p.set_calls(sub, "UsrProcess_0d4c445")
        p.map_params(sub, {"RecordId": "{Parameter:StatusId}"})
        p.save()

        q = ProcessSchema(pkg, "UsrValues_Process")
        assert q.validate() == [], q.validate()
        add = q.element("AddTest")
        assert q.describe_record_values(add) == ('UsrNumber = 200, UsrName = "Say \\"hi\\"", UsrIsActive = True, UsrContactLookup = {Parameter:StatusId}, '
                                                 'UsrAccount = c4ed336c-3e9b-40fe-8b82-5632476472b4, UsrAmount = null')
        assert q.describe_record_values(q.element("MarkTest")) == "UsrComment = {Element:AddTest.Parameter:RecordId}"
        values = q.element_param(add, "RecordDefValues")
        items = json.loads(values["L8"]["GS2"])["$values"]
        assert list(items[0]) == ["ItemUId", "columnMetaPath", "schemaUId", "value", "displayValue", "parameterValue"]
        assert items[3]["displayValue"]["value"] == "[#StatusId#]" and items[4]["value"]["value"].startswith("[#Lookup.25d7c1ab-1de0-4501-b402-02e0e5a72d6e.")
        assert json.loads(items[0]["parameterValue"]["value"])["DataValueTypeUId"] == "6b6b74e2-820d-490e-a017-2b73d4ccf2b0"
        assert next(m for m in q.mappings if m["GT3"] == values["UId"])["GT1"] == values["L8"]  # the mapping carries the same value
        sub = q.element("CallChild")
        assert q.describe_call(sub) == "calls UsrProcess_0d4c445 with RecordId = {Parameter:StatusId}"
        assert [x["A2"] for x in sub["BP2"]] == ["RecordId", "Note"] and all(x["A3"] == child.uid for x in sub["BP2"])
        maps = [m for m in q.mappings if m["A2"] == "CallChild"]
        assert len(maps) == 2 and {m["GT5"] for m in maps} == {x["UId"] for x in child.params} and all(m["GT4"] == child.uid for m in maps)
        text = q.describe()
        assert "values: UsrNumber = 200" in text and "calls UsrProcess_0d4c445 with RecordId" in text
        assert ProcessSchema(pkg, "UsrValues_Process").diff() == ""  # a no-op load writes the same bytes

        for bad, error in ((lambda: q.set_record_values(add, {"Nope": 1}), KeyError), (lambda: q.set_record_values(add, {"UsrNumber": "many"}), ValueError),
                           (lambda: q.set_record_values(add, {"UsrAccount": "Acme"}), ValueError), (lambda: q.set_record_values(add, {"UsrDate": "2026-01-01"}), ValueError),
                           (lambda: q.set_record_values(sub, {"UsrNumber": 1}), ValueError), (lambda: q.map_params(sub, {"Nope": 1}), KeyError),
                           (lambda: q.map_params(add, {"RecordId": 1}), ValueError)):
            try:
                bad()
            except error:
                pass
            else:
                raise AssertionError(f"expected {error.__name__}")
        # a value list that names a column the object no longer has
        stale = json.loads(values["L8"]["GS2"])
        stale["$values"][0]["columnMetaPath"]["value"] = "11111111-1111-1111-1111-111111111111"
        q._set_source(values, dict(values["L8"], GS2=json.dumps(stale)))  # value and mapping together: only the column is wrong
        assert q.validate() == ["element AddTest: column 11111111-1111-1111-1111-111111111111 is not a column of UsrPkg"]
        # an unknown called process is refused (a for-each is mapped: test_foreach_add_map_retarget_and_inspect)
        sub["CK4"] = "22222222-2222-2222-2222-222222222222"
        try:
            q.called_process(sub)
        except KeyError as e:
            assert "not in the workspace" in str(e)
        else:
            raise AssertionError("an unknown called process must raise")

        with contextlib.redirect_stdout(io.StringIO()):
            assert proc.main(["element", str(pkg), "UsrValues_Process", "values", "MarkTest", "UsrNumber=7"]) == 0
            assert proc.main(["element", str(pkg), "UsrValues_Process", "map", "CallChild", "Note={Parameter:StatusId}", "--expr"]) == 0
        with contextlib.redirect_stderr(io.StringIO()):
            assert proc.main(["element", str(pkg), "UsrValues_Process", "values", "MarkTest", "Nope=1"]) == 2
        r = ProcessSchema(pkg, "UsrValues_Process")
        assert r.describe_record_values(r.element("MarkTest")).endswith("UsrNumber = 7")
        assert r.describe_call(r.element("CallChild")).endswith("Note = {Parameter:StatusId}")
    finally:
        shutil.rmtree(tmp.parent, ignore_errors=True)


def test_expressions_refuse_unencoded_references_and_encode_entity_columns():
    tmp = Path(tempfile.mkdtemp())
    try:
        pkg = tmp / "UsrPkg"
        shutil.copytree(FIXTURES, pkg)
        p = ProcessSchema.create(pkg, "UsrExpr_Process", "Expr", ["en-US"])
        p.add_param("Counter", "Integer", "Variable", "Counter", 1)
        read_el = p.add_element("readData", "ReadTests", "Read tests", after="StartEvent1", before="TerminateEvent1")
        p.set_entity(read_el, "UsrPkg")
        column, uid = next(iter(p.workspace.column_uids("UsrPkg").items()))
        # a column of the read entity, by name or by UId: the designer's third meta path segment
        encoded = p.expressions.encode(f"{{Element:ReadTests.Parameter:ResultEntity.EntityColumn:{column}}} == 1")
        assert encoded.endswith(f".[EntityColumn:{{{uid}}}]#] == 1") and "[Element:{" in encoded and "[Parameter:{" in encoded, encoded
        assert p.expressions.encode(f"{{Element:ReadTests.Parameter:ResultEntity.EntityColumn:{uid}}}") == encoded[: -len(" == 1")]
        assert p.expressions.decode(encoded) == f"{{Element:ReadTests.Parameter:ResultEntity.EntityColumn:{uid}}} == 1"
        from creatio_schemas.entity.catalog import stock_columns
        inherited = stock_columns("BaseEntity")
        for column in ("Id", "CreatedBy", "ModifiedOn", "CreatedOn", "ModifiedBy"):
            encoded = p.expressions.encode(f"{{Element:ReadTests.Parameter:ResultEntity.EntityColumn:{column}}}")
            assert encoded.endswith(f".[EntityColumn:{{{inherited[column]}}}]#]"), encoded
        # what reached the platform as text before: an unknown form, a column that is not there - refused, never written
        for text, kind, msg in (("{Element:ReadTests.Parameter:ResultEntity.Column:X}", ValueError, "cannot encode"),
                                ("{Element:ReadTests.Parameter:ResultEntity.EntityColumn:NoSuch}", KeyError, "no column 'NoSuch' on UsrPkg"),
                                ("{Record:Name} > 1", ValueError, "cannot encode {Record:Name}")):
            try:
                p.expressions.encode(text)
                raise AssertionError(text)
            except kind as e:
                assert msg in str(e), str(e)
        result_entity = p.element_param(read_el, "ResultEntity")
        entity_uid = result_entity.pop("L9")
        reference = "{Element:ReadTests.Parameter:ResultEntity.EntityColumn:Id}"
        try:
            p.expressions.encode(reference)
        except KeyError as e:
            assert "the parameter names no entity" in str(e)
        else:
            raise AssertionError(reference)
        result_entity["L9"] = "5d2a1c3e-0000-4000-8000-000000000001"
        assert p.expressions.encode(reference).endswith(f".[EntityColumn:{{{inherited['Id']}}}]#]")
        result_entity["L9"] = entity_uid
        # validate reads what is stored: a reference left as text, a meta path to nothing
        flow = next(f for f in p.flows() if f["CI1"] == p.element("ReadTests")["UId"])
        flow["CI3"] = "{Parameter:Counter} > 1"
        p.element("ReadTests")["BP2"][0]["L8"] = {"GS1": 3, "GS2": "[#[IsOwnerSchema:false].[IsSchema:false].[Parameter:{deadbeef-0000-0000-0000-000000000000}]#]"}
        problems = p.validate()
        assert any(f"flow {flow['A2']}: formula is not a meta path ({{Parameter:... is outside a [#...#] macro)" in x for x in problems), problems
        assert any("parameter" in x and "[Parameter:deadbeef-0000-0000-0000-000000000000] is not in the process" in x for x in problems), problems
        flow["CI3"] = p.expressions.encode("{Parameter:Counter} > 1")
        p._set_source(p.element("ReadTests")["BP2"][0], {"GS1": 3, "GS2": flow["CI3"]})  # the value and its mapping row together
        assert p.validate() == []
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_validate_flags_a_flow_formula_that_is_not_a_meta_path_and_a_script_without_the_using():
    tmp = Path(tempfile.mkdtemp())
    try:
        pkg = tmp / "UsrPkg"
        shutil.copytree(FIXTURES, pkg)
        p = ProcessSchema.create(pkg, "UsrFormula_Process", "Formula", ["en-US"])
        p.add_param("Counter", "Integer", "Variable", "Counter", 1)
        read_el = p.add_element("readData", "ReadTests", "Read tests", after="StartEvent1", before="TerminateEvent1")
        p.set_entity(read_el, "UsrPkg")
        flow = next(f for f in p.flows() if f["CI1"] == p.element("ReadTests")["UId"])
        # the readable form written by hand reaches the engine as text: "Expression expected (at index 0)" on every run
        for bad in ("{Element:ReadTests.Parameter:ResultEntity.EntityColumn:UsrNumber} == 1", "[Element:ReadTests] == 1", "{Parameter:Counter} > 1"):
            flow["CI3"] = bad
            errors = [x for x in p.validate() if x.startswith(f"flow {flow['A2']}: formula is not a meta path")]
            assert len(errors) == 1 and "outside a [#...#] macro" in errors[0], (bad, p.validate())
        flow["CI3"] = p.expressions.encode("{Parameter:Counter} > 1")
        assert not [x for x in p.validate() if "not a meta path" in x]  # the macro form passes
        # a script task that names a class of the workspace without `using Terrasoft.Configuration`
        (pkg / "Files" / "cs").mkdir(parents=True, exist_ok=True)
        (pkg / "Files" / "cs" / "UsrHelper.cs").write_text("namespace Terrasoft.Configuration { public class UsrHelper { } }", encoding="utf-8")
        p.add_element("script", "Calc", "Calc", after="ReadTests", before="TerminateEvent1")
        p.set_script("Calc", 'var h = new UsrHelper(); // UsrHelper\nvar s = "UsrHelper";')
        warn = [x for x in p.validate() if x.startswith("warning: script Calc:")]
        assert len(warn) == 1 and "Terrasoft.Configuration is not among the usings" in warn[0] and "Terrasoft.Configuration.UsrHelper" in warn[0], warn
        p.set_script("Calc", "var h = new Terrasoft.Configuration.UsrHelper();")  # the full name is the fix
        assert not [x for x in p.validate() if "script Calc" in x]
        p.set_script("Calc", "var h = new UsrHelper();")
        p.schema["B3"] = ["Terrasoft.Configuration"]  # or the using
        assert not [x for x in p.validate() if "script Calc" in x]
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_mapping_agreement_and_data_element_filters():
    import contextlib
    import io
    sys.path.insert(0, str(HERE.parent))
    import proc
    from creatio_schemas import filters
    tmp = Path(tempfile.mkdtemp())
    try:
        pkg = tmp / "UsrPkg"
        shutil.copytree(FIXTURES, pkg)
        # the designer's own fixture: a date macro on the right side reads back, and nothing disagrees
        designer = ProcessSchema(pkg, "UsrDeleteOldLogs_Process")
        assert designer.describe_filter(designer.element("DeleteDataUserTask1")) == "UsrSQLConsole where CreatedOn = (macro 6)"
        p = ProcessSchema.create(pkg, "UsrFilter_Process", "Filter")
        p.add_param("OrderId", "Guid", "In", "Order")
        read_el = p.add_element("readData", "ReadOrder", "Read order", after="StartEvent1", before="TerminateEvent1")
        p.set_entity(read_el, "UsrPkg")
        change = p.add_element("changeData", "MarkOrder", "Mark order", after="ReadOrder", before="TerminateEvent1")
        p.set_entity(change, "UsrPkg")
        delete = p.add_element("deleteData", "DropOrder", "Drop order", after="MarkOrder", before="TerminateEvent1")
        p.set_entity(delete, "UsrPkg")
        p.save()
        before = {e["A2"]: json.dumps(e, sort_keys=True) for e in ProcessSchema(pkg, "UsrFilter_Process").elements}
        p.set_filter(read_el, 'Id = {Parameter:OrderId}; UsrAmount > 100; UsrComment is not null')
        p.set_filter(change, "UsrContactLookup = {Element:ReadOrder.Parameter:ResultEntity.EntityColumn:UsrContactLookup}")
        p.set_filter(delete, "UsrIsActive = false")
        p.save()

        q = ProcessSchema(pkg, "UsrFilter_Process")
        assert q.validate() == [], q.validate()
        assert q.describe_filter(q.element("ReadOrder")) == "UsrPkg where Id = {Parameter:OrderId} and UsrAmount > 100.0 and UsrComment is not null", q.describe_filter(q.element("ReadOrder"))
        assert q.describe_filter(q.element("MarkOrder")) == ("UsrPkg where UsrContactLookup = {Element:ReadOrder.Parameter:ResultEntity.EntityColumn:"  # the column by its UId: the decoder names elements and parameters
            + q.workspace.column_uids("UsrPkg")["UsrContactLookup"] + "}")
        assert q.describe_filter(q.element("DropOrder")) == "UsrPkg where UsrIsActive = False"
        assert "filter: UsrPkg where Id = {Parameter:OrderId}" in q.describe()
        stored = q.element_param(q.element("ReadOrder"), "DataSourceFilters")
        right = next(iter(filters.load(stored["L8"]["GS2"])["items"].values()))["rightExpression"]["parameter"]
        assert right["dataValueType"] == 26 and right["value"] == {"value": f"[IsOwnerSchema:false].[IsSchema:false].[Parameter:{{{q.param('OrderId')['UId']}}}]",
                                                                    "displayValue": "OrderId"}, right
        run = json.loads(json.loads(stored["L8"]["GS2"])["dataSourceFilters"])
        assert next(iter(run["items"].values()))["rightExpression"]["parameter"]["value"] == {"value": right["value"]["value"]}
        assert next(m for m in q.mappings if m["GT3"] == stored["UId"])["GT1"] == stored["L8"]  # L8 and BK15 written together
        assert q.element_param(q.element("MarkOrder"), "IsMatchConditions")["L8"]["GS2"] == "true"
        after = {e["A2"]: json.dumps(e, sort_keys=True) for e in q.elements}
        assert [n for n in before if before[n] != after[n]] == ["ReadOrder", "MarkOrder", "DropOrder"]  # nothing else was touched

        # the incident: the filter edited by hand in L8 only - the platform runs the old mapping
        stored["L8"] = dict(stored["L8"], GS2=filters.build("UsrPkg", [("UsrAmount", ">", "1")], q.workspace.columns("UsrPkg")))
        assert q.validate() == ["element ReadOrder parameter DataSourceFilters: value and mapping differ (the platform reads the mapping)"]
        q._set_source(stored, stored["L8"])
        assert q.validate() == []
        # the designer's own forms are not reported: a localizable text kept in the mapping only, a mapping row without a value
        assert not proc_disagree({"GS1": 1}, {"GS1": 1, "GS2": "Fill in"}) and not proc_disagree({"GS1": 1, "GS2": "x"}, {"GS5": "u"})
        lcz = '{"$values":[{"value":{"isLczValue":true%s}}]}'
        assert not proc_disagree({"GS1": 1, "GS2": lcz % ""}, {"GS1": "1", "GS2": lcz % ',"value":"Profile"'})
        assert proc_disagree({"GS1": 3, "GS2": "false"}, {"GS1": 3, "GS2": "true"}) and proc_disagree({"GS1": 1, "GS2": "a"}, {"GS1": 3, "GS2": "a"})

        for bad, error, text in ((lambda: q.set_filter(q.element("StartEvent1"), "Id = 1"), ValueError, "no record filter"),
                                 (lambda: q.set_filter(q.element("ReadOrder"), "Nope = 1"), KeyError, "no column Nope"),
                                 (lambda: q.set_filter(q.element("ReadOrder"), "Id = {Parameter:Nope}"), KeyError, "Nope")):
            try:
                bad()
                raise AssertionError(text)
            except error as e:
                assert text in str(e), str(e)
        with contextlib.redirect_stdout(io.StringIO()):
            assert proc.main(["element", str(pkg), "UsrFilter_Process", "filter", "DropOrder", "UsrNumber >= 3"]) == 0
        with contextlib.redirect_stderr(io.StringIO()):
            assert proc.main(["element", str(pkg), "UsrFilter_Process", "filter", "DropOrder", "Nope = 3"]) == 2
        assert ProcessSchema(pkg, "UsrFilter_Process").describe_filter(ProcessSchema(pkg, "UsrFilter_Process").element("DropOrder")) == "UsrPkg where UsrNumber >= 3"
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_filter_accepts_lookup_rows_named_in_a_localization_file_and_count_sets_the_read_data_function():
    import contextlib
    import io
    sys.path.insert(0, str(HERE.parent))
    import proc
    tmp = Path(tempfile.mkdtemp())
    try:
        pkg = tmp / "UsrPkg"
        shutil.copytree(FIXTURES, pkg)
        done, new, bare = "453c3213-1122-4a3c-8249-d4f900cc268f", "5a7d3a7e-2f0b-4f6e-9b0a-6a3f0c9d1e11", "6b8e4b8f-3a1c-4a7f-8c1b-7b4a1dae2f22"
        binding = pkg / "Data" / "UsrStatus"
        (binding / "Localization").mkdir(parents=True)
        (binding / "descriptor.json").write_text(json.dumps({"Descriptor": {"Schema": {"Name": "UsrStatus"}, "Columns": []}}), encoding="utf-8")
        cells = lambda **c: {"Row": [{"ColumnName": k, "Value": v} for k, v in c.items()]}
        # the Name is only in the Localization files (ru-RU sorts after en-US, and en-US wins); `bare` has no Name anywhere
        (binding / "data.json").write_text(json.dumps({"PackageData": [cells(Id=done), cells(Id=new, Name="Created"), cells(Id=bare)]}), encoding="utf-8")
        (binding / "Localization" / "data.en-US.json").write_text(json.dumps({"PackageData": [cells(Id=done, Name="Delivered")]}), encoding="utf-8")
        (binding / "Localization" / "data.de-DE.json").write_text(json.dumps({"PackageData": [cells(Id=done, Name="Geliefert")]}), encoding="utf-8")
        p = ProcessSchema.create(pkg, "UsrCount_Process", "Count")
        read_el = p.add_element("readData", "ReadOrder", "Read order", after="StartEvent1", before="TerminateEvent1")
        p.set_entity(read_el, "UsrPkg")
        p.save()
        uid_el = p.add_element("readData", "ReadByUid", "Read by uid", after="ReadOrder", before="TerminateEvent1")
        p.set_entity(uid_el, p.workspace.uid_of("UsrPkg", "EntitySchemaManager"))  # an entity given by UId still gets L16
        assert p.element_param(uid_el, "ResultEntity")["L16"] == "UsrPkg"
        assert p.workspace.lookup_rows()["UsrStatus"] == {done: "Delivered", new: "Created", bare: ""}, p.workspace.lookup_rows()
        assert p.workspace.lookup_captions() == {done: "Delivered", new: "Created"}
        for text in ("UsrContactLookup = Delivered", f"UsrContactLookup = {done}", f"UsrContactLookup = {bare}", "UsrContactLookup != delivered"):
            p.set_filter(read_el, text)
        assert p.describe_filter(read_el) == "UsrPkg where UsrContactLookup != Delivered", p.describe_filter(read_el)
        try:
            p.set_filter(read_el, "UsrContactLookup = Nope")
            raise AssertionError("an unknown row")
        except KeyError as e:
            assert "no row 'Nope'" in str(e)

        # count: the two values and the mapping; --into creates the Integer parameter
        with contextlib.redirect_stdout(io.StringIO()) as out:
            assert proc.main(["element", str(pkg), "UsrCount_Process", "count", "ReadOrder", "--into", "OrderCount"]) == 0
        assert out.getvalue().splitlines()[0] == "ReadOrder: ResultType=1 (Function), FunctionType=0 (Count), formula ReadOrderInto: ResultCount -> OrderCount", out.getvalue()
        q = ProcessSchema(pkg, "UsrCount_Process")
        el = q.element("ReadOrder")
        assert [q.element_param(el, n)["L8"]["GS2"] for n in ("ResultType", "FunctionType")] == ["1", "0"]
        f = q.element("ReadOrderInto")
        assert q.param("OrderCount")["UId"] == f["HS1"] and q.expressions.decode(f["CH1"]) == "{Element:ReadOrder.Parameter:ResultCount}"
        assert [(x["CI1"], x["CI2"]) for x in q.flows()] == [(q.element("StartEvent1")["UId"], el["UId"]), (el["UId"], f["UId"]), (f["UId"], q.element("TerminateEvent1")["UId"])], "chain Start, Read, Into, End"
        assert q.validate() == [], q.validate()
        with contextlib.redirect_stderr(io.StringIO()):
            assert proc.main(["element", str(pkg), "UsrCount_Process", "count", "StartEvent1"]) == 2
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_system_variable_is_the_designers_macro():
    # S47-T01: the designer's own text on a page task's owner (a bed process written by hand); stored as given, the run failed
    macro = "[#SysVariable.CurrentUserContact#]"
    tmp = Path(tempfile.mkdtemp())
    try:
        pkg = tmp / "UsrPkg"
        shutil.copytree(FIXTURES, pkg)
        p = ProcessSchema.create(pkg, "UsrSysVar_Process", "SysVar", ["en-US"])
        assert p.expressions.encode("{SysVariable.CurrentUserContact}") == macro
        assert p.expressions.decode(macro) == "{SysVariable.CurrentUserContact}"
        page = p.add_element("preconfiguredPage", "Page", after="StartEvent1", before="TerminateEvent1")
        p.set_value(page, "OwnerId", "{SysVariable.CurrentUserContact}")  # has_names: an expression without --expr
        owner = p.element_param(page, "OwnerId")
        mapping = next(m for m in p.mappings if m.get("GT3") == owner["UId"])
        assert owner["L8"]["GS1"] == 3 and owner["L8"]["GS2"] == macro and mapping["GT1"] == owner["L8"], (owner, mapping)
        assert p.validate() == [], p.validate()
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


# S47-T02: the designer's forms of a page task's buttons (a bed process the designer reads, its button flows run)
DESIGNER_BUTTON = ('{"ItemUId":"@B@","Caption":{"isLczValue":true},"Name":{"value":"SaveButton"},"Id":{"value":"@B@"},'
                   '"Tag":{"value":"SaveButton_clicked"},"Event":{"value":"clicked"},"PerformClosePage":{"value":"True"},'
                   '"PerformValidation":{"value":"True"}}')
DESIGNER_GV2 = ('{"$type":"System.Collections.Generic.Dictionary`2[[System.Guid, mscorlib],[System.Collections.ObjectModel.Collection`1'
                '[[System.Guid, mscorlib]], mscorlib]], mscorlib","@E@":{"$type":"System.Collections.ObjectModel.Collection`1'
                '[[System.Guid, mscorlib]], mscorlib","$values":["@B@"]}}')
DESIGNER_AUTO_ITEM = ('{"$type":"System.Collections.Generic.Dictionary`2[[System.String, mscorlib],[System.Object, mscorlib]], mscorlib",'
                      '"Id":"@B@","isEnabled":true,"performValidation":true,"caption":"OK","name":"OkButton","style":"primary","generateSignal":""}')


def test_page_task_buttons_with_their_flows_and_captions():
    import contextlib
    import io
    sys.path.insert(0, str(HERE.parent))
    import proc
    tmp = Path(tempfile.mkdtemp())
    try:
        pkg = tmp / "UsrPkg"
        shutil.copytree(FIXTURES, pkg)
        name = "UsrButtons_Process"

        def run(*args):
            with contextlib.redirect_stdout(io.StringIO()) as out:
                assert proc.main([args[0], str(pkg), name, *args[1:]]) == 0, args
            return out.getvalue()

        with contextlib.redirect_stdout(io.StringIO()):
            assert proc.main(["new", str(pkg), name, "--caption", "Buttons", "--cultures", "en-US", "ru-RU"]) == 0
        run("element", "add", "Page", "--kind", "preconfiguredPage", "--after", "StartEvent1", "--before", "TerminateEvent1")
        run("element", "add", "Done", "--kind", "formula")
        run("flow", "add", "Done", "TerminateEvent1")
        run("element", "buttons", "Page", "add", "SaveButton", "--caption", "Save", "--to", "Done")              # a new flow
        run("element", "buttons", "Page", "add", "CancelButton", "--caption", "Cancel", "--to", "TerminateEvent1")  # the plain one, promoted
        run("element", "buttons", "Page", "add", "RetryButton", "--caption", "Retry", "--to", "Done")            # the same flow, a second button
        p = ProcessSchema(pkg, name)
        page = p.element("Page")
        save = next(b for b in p.buttons(page) if b["code"] == "SaveButton")
        items = json.loads(p.element_param(page, "Buttons")["L8"]["GS2"])
        assert json.dumps(items["$values"][0], separators=(",", ":")) == DESIGNER_BUTTON.replace("@B@", save["uid"])
        to_done = next(f for f in p.flows() if f["CI2"] == p.element("Done")["UId"])
        assert short_type(to_done) == "ProcessSchemaConditionalFlow" and to_done["CI4"] == 2 and to_done["CI3"] == "null"
        retry = next(b for b in p.buttons(page) if b["code"] == "RetryButton")["uid"]
        assert to_done["GV2"] == DESIGNER_GV2.replace("@E@", page["UId"]).replace('"@B@"', f'"{save["uid"]}","{retry}"'), to_done["GV2"]
        key = f"BaseElements.Page.Parameters.Buttons.Value.{save['uid']}.Caption"
        assert [p.resources.get(key, c) for c in ("en-US", "ru-RU")] == ["Save | SaveButton"] * 2
        assert f"button SaveButton 'Save | SaveButton' -> {to_done['A2']} to Done" in run("inspect")
        assert p.validate() == [], p.validate()

        # remove: the item, its caption and a flow that waits for it alone; a flow shared with another button stays
        run("element", "buttons", "Page", "remove", "RetryButton")
        run("element", "buttons", "Page", "remove", "CancelButton")
        p = ProcessSchema(pkg, name)
        page = p.element("Page")
        assert [b["code"] for b in p.buttons(page)] == ["SaveButton"]
        assert [b["flows"] for b in p.buttons(page)] == [[(to_done["A2"], "Done")]]
        assert not any(f["CI2"] == p.element("TerminateEvent1")["UId"] and f["CI1"] == page["UId"] for f in p.flows())
        assert not [k for k in p.resources.cultures["en-US"] if "Buttons.Value." in k and save["uid"] not in k]

        # an auto-generated page: the list in the resources of every culture, with its style
        run("element", "add", "Form", "--kind", "userTask:AutoGeneratedPageUserTask")
        run("element", "buttons", "Form", "add", "OkButton", "--caption", "OK", "--style", "primary")
        p = ProcessSchema(pkg, name)
        ok = p.buttons(p.element("Form"))[0]
        for culture in ("en-US", "ru-RU"):
            stored = json.loads(p.resources.get("BaseElements.Form.Parameters.Buttons.Value", culture))["$values"]
            assert json.dumps(stored[0], separators=(",", ":")) == DESIGNER_AUTO_ITEM.replace("@B@", ok["uid"])
        with contextlib.redirect_stderr(io.StringIO()):  # a button only on a page task, a style only on an auto-generated one
            assert proc.main(["element", str(pkg), name, "buttons", "Done", "add", "X", "--caption", "X"]) == 2
            assert proc.main(["element", str(pkg), name, "buttons", "Page", "add", "X", "--caption", "X", "--style", "primary"]) == 2
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_an_entity_the_workspace_does_not_hold_comes_from_the_sites_sys_schema():
    # S47-T03: a platform object (Contact) is not in the workspace; the site's SysSchema names it (a fake `rows_of` here)
    contact = "16be3651-8fe2-4159-8dd0-a803d4683dd3"
    tmp = Path(tempfile.mkdtemp())
    try:
        pkg = tmp / "UsrPkg"
        shutil.copytree(FIXTURES, pkg)
        p = ProcessSchema.create(pkg, "UsrSite_Process", "Site", ["en-US"])
        read_el = p.add_element("readData", "ReadContact", after="StartEvent1", before="TerminateEvent1")
        try:
            p.set_entity(read_el, "Contact")
            raise AssertionError("no site: the stop it was")
        except KeyError as e:
            assert "give --env <env> to resolve Contact from the site" in str(e), str(e)
        queries = []
        site = {"Contact": [{"Name": "Contact", "UId": contact.upper()}], contact: [{"Name": "Contact", "UId": contact}]}
        p.rows_of = lambda sql: queries.append(sql) or next((rows for k, rows in site.items() if f"= '{k}'" in sql), [])
        result = p.element_param(read_el, "ResultEntity")
        p.set_entity(read_el, contact)  # a UId: its name (L16) from the site
        assert (result["L9"], result["L16"]) == (contact, "Contact") and f'"UId" = \'{contact}\'' in queries[-1]
        del result["L16"]
        p.set_entity(read_el, "Contact")  # a name: its UId from the site
        assert (result["L9"], result["L16"]) == (contact, "Contact") and '"Name" = \'Contact\'' in queries[-1]
        assert "\"ManagerName\" = 'EntitySchemaManager' and \"ExtendParent\" = false" in queries[-1]
        assert json.loads(json.loads(p.element_param(read_el, "DataSourceFilters")["L8"]["GS2"])["dataSourceFilters"])["rootSchemaName"] == "Contact"
        n = len(queries)
        p.set_entity(read_el, "UsrPkg")  # the workspace answers first: no select
        assert len(queries) == n and result["L16"] == "UsrPkg"
        try:
            p.set_entity(read_el, "UsrNowhere")
            raise AssertionError("neither knows it")
        except KeyError as e:
            assert "neither in the workspace nor on the site" in str(e)
        # the command line: --env opens the site through clio's select (Clio(env).execute_sql_rows)
        import contextlib
        import io
        from unittest.mock import patch
        sys.path.insert(0, str(HERE.parent))
        import proc
        p.save()
        with patch.object(proc, "Clio") as clio, contextlib.redirect_stdout(io.StringIO()):
            clio.return_value.execute_sql_rows.side_effect = p.rows_of
            assert proc.main(["element", str(pkg), "UsrSite_Process", "add", "ReadAgain", "--kind", "readData", "--after", "ReadContact",
                              "--entity", "Contact", "--env", "dev"]) == 0
        clio.assert_called_once_with("dev")
        q = ProcessSchema(pkg, "UsrSite_Process")
        assert q.element_param(q.element("ReadAgain"), "ResultEntity")["L16"] == "Contact"
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_signal_filter_of_an_existing_start_is_rewritten_and_printed():
    # S48-T13 (D29): a start signal's filter changes after a column split; mode and columns stay, the line is what inspect shows
    import contextlib
    import io
    sys.path.insert(0, str(HERE.parent))
    import proc
    tmp = Path(tempfile.mkdtemp())
    try:
        pkg = tmp / "UsrPkg"
        shutil.copytree(FIXTURES, pkg)
        p = ProcessSchema.create(pkg, "UsrSig_Process", "Sig", ["en-US"])
        start = p.add_element("startSignal", "OnChange", "On change")
        p.set_signal(start, "UsrPkg", "modified", ["UsrName"], "UsrNumber > 100")
        p.save()
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            assert proc.main(["element", str(pkg), "UsrSig_Process", "signal", "OnChange", "--filter", "UsrName = abc; UsrIsActive = true"]) == 0
        line = out.getvalue().splitlines()[0]
        assert line == ("OnChange: record signal: UsrPkg modified (columns: UsrName); when UsrPkg where UsrName = abc and UsrIsActive = True"), line
        q = ProcessSchema(pkg, "UsrSig_Process")
        assert q.element("OnChange")["DZ8"] is True and "UsrNumber" not in q.element("OnChange")["DZ13"]
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_retask_moves_an_element_to_another_user_task_keeping_values_by_name():
    # S48-T13 (D81): J6/BL7, the parameters' owner, GT4 and GT5 follow the new task; unmatched ones listed
    import contextlib
    import io
    from creatio_schemas.usertask import UserTaskSchema
    sys.path.insert(0, str(HERE.parent))
    import proc
    tmp = Path(tempfile.mkdtemp())
    try:
        pkg = tmp / "UsrPkg"
        shutil.copytree(FIXTURES, pkg)
        a = UserTaskSchema.create(pkg, "UsrTaskA", "A", [("RecordId", "Guid"), ("Note", "Text"), ("Old", "Integer")])
        b = UserTaskSchema.create(pkg, "UsrTaskB", "B", [("RecordId", "Guid"), ("Note", "Text"), ("Extra", "Boolean")])
        p = ProcessSchema.create(pkg, "UsrRetask_Process", "Retask", ["en-US"])
        el = p.add_element("readData", "Step", "Step", after="StartEvent1", before="TerminateEvent1")
        first = p.retask(el, "UsrTaskA")
        assert first["old"] == "ReadDataUserTask" and first["new"] == "UsrTaskA" and first["added"] == ["RecordId", "Note", "Old"]
        assert "ResultEntity" in first["removed"] and el["J6"] == el["BL7"] == a.uid
        p.set_value(el, "Note", "hello")
        p.save()
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            assert proc.main(["element", str(pkg), "UsrRetask_Process", "retask", "Step", "--task", "UsrTaskB"]) == 0
        assert out.getvalue().splitlines()[0] == "Step: UsrTaskA -> UsrTaskB; kept 2 parameter(s); removed (not in UsrTaskB): Old; added: Extra", out.getvalue()
        q = ProcessSchema(pkg, "UsrRetask_Process")
        step = q.element("Step")
        by_name = {x["A2"]: x for x in b.params}
        assert step["J6"] == step["BL7"] == b.uid and [x["A2"] for x in step["BP2"]] == ["RecordId", "Note", "Extra"]
        assert all(x["A3"] == x["A4"] == b.uid for x in step["BP2"])
        note = q.element_param(step, "Note")
        assert note["L8"]["GS2"] == "hello"
        rows = [m for m in q.mappings if m.get("A2") == "Step"]
        assert len(rows) == 3 and all(m["GT4"] == b.uid for m in rows)
        assert next(m for m in rows if m["GT3"] == note["UId"])["GT5"] == by_name["Note"]["UId"] and q.validate() == []
        # a task the workspace does not hold: --env reads its metadata from the site's SysSchema (a fake select here)
        site_uid = "5e1f0000-0000-4000-8000-000000000001"
        meta = json.dumps({"MetaData": {"Schema": {"UId": site_uid.upper(), "A2": "UsrSiteTask", "FJ1": [
            {"A2": "Note", "UId": "5e1f0000-0000-4000-8000-000000000002", "L1": by_name["Note"]["L1"]}]}}})
        queries = []
        q.rows_of = lambda sql: queries.append(sql) or ([{"meta": meta}] if "'UsrSiteTask'" in sql else [])
        r = q.retask(step, "UsrSiteTask")
        assert r["kept"] == ["Note"] and step["J6"] == site_uid and "ProcessUserTaskSchemaManager" in queries[-1]
        q.rows_of = None
        for bad, kind in ((lambda: q.retask(step, "UsrNowhere"), KeyError), (lambda: q.retask(q.element("StartEvent1"), "UsrTaskA"), ValueError)):
            try:
                bad()
                raise AssertionError("expected an error")
            except kind:
                pass
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_find_streams_hits_and_reads_the_bindings_only_to_caption_a_printed_id():
    # S48-T13 (E11): a cold package spent 230 of 273 s reading every data binding; now only a printed hit holding an Id reads them
    import contextlib
    import io
    from unittest.mock import patch
    from creatio_schemas.workspace import Workspace
    sys.path.insert(0, str(HERE.parent))
    import proc
    reads = []

    def rows(self):
        if getattr(self, "_rows", None) is None:
            reads.append(1)
            self._rows = {"UsrLog": {"368340c2-dddc-46fe-ac7f-d3485b497f95": "Logs"}}
        return self._rows

    def run(*argv):
        out = io.StringIO()
        with patch.object(Workspace, "lookup_rows", rows), contextlib.redirect_stdout(out):
            assert proc.main(["find", str(FIXTURES), *argv]) == 0
        return out.getvalue().splitlines()
    from creatio_schemas import workspace
    with patch.object(workspace, "_fingerprint", wraps=workspace._fingerprint) as fingerprint:
        assert run("UsrNothingMatches") == ["no process text matches /UsrNothingMatches/"] and reads == []
        assert fingerprint.call_count == 1
    lines = run(".", "--limit", "1")
    assert len(lines) == 2 and lines[1] == "  ... more; next: --offset 1", lines
    lines = run("Const: 368340c2")
    assert lines[0].endswith("EntitySchemaId: Const: Logs (368340c2-dddc-46fe-ac7f-d3485b497f95)") and reads == [1], (lines, reads)
    assert run(".", "--offset", "9") == ["  (offset 9 is past the end: 3 hits)"]


def proc_disagree(value, mapping):
    from creatio_schemas.process.schema import _disagree
    return _disagree(value, mapping)

def test_cron_on_a_start_timer_only():
    import contextlib
    import io
    sys.path.insert(0, str(HERE.parent))
    import proc
    tmp = Path(tempfile.mkdtemp())
    try:
        pkg = tmp / "UsrPkg"
        shutil.copytree(FIXTURES, pkg)
        with contextlib.redirect_stdout(io.StringIO()):
            assert proc.main(["element", str(pkg), "UsrProcess_0d4c445", "add", "Timer", "--kind", "startTimer", "--cron", "0 0 0 1 1 ? *"]) == 0
        el = ProcessSchema(pkg, "UsrProcess_0d4c445").element("Timer")
        # the shape of a hand-made timer start: cron in PS1, expression type 2, no dates, UTC
        assert {k: el[k] for k in ("PS1", "PS3", "PS4", "PS5", "PS6")} == {"PS1": "0 0 0 1 1 ? *", "PS3": 2, "PS4": "null", "PS5": "null", "PS6": "UTC"}
        with contextlib.redirect_stderr(io.StringIO()) as err:
            assert proc.main(["element", str(pkg), "UsrProcess_0d4c445", "add", "Calc", "--kind", "formula", "--cron", "0 0 0 * * ? *"]) == 2
        assert "--cron is for startTimer only" in err.getvalue()
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_the_new_schema_is_stamped_with_the_projects_platform_version():
    """S52-T04: --project stamps environment.platformVersion (padded to four parts), none keeps the default."""
    import contextlib, io, json, shutil, tempfile
    import proc
    tmp = Path(tempfile.mkdtemp())
    try:
        project = tmp / "project.json"
        project.write_text(json.dumps({"environment": {"platformVersion": "8.3.2"}}), encoding="utf-8")
        stamps = []
        for extra in ([], ["--project", str(project)]):
            pkg = tmp / f"p{len(stamps)}" / "UsrPkg"
            shutil.copytree(FIXTURES, pkg)
            with contextlib.redirect_stdout(io.StringIO()):
                assert proc.main(["new", str(pkg), "UsrStampProc", "--caption", "Stamp"] + extra) == 0
            props = json.loads((pkg / "Schemas" / "UsrStampProc" / "properties.json").read_text(encoding="utf-8-sig"))["Properties"]
            stamps.append(props["CreatedInVersion"])
        assert stamps == ["8.2.3.1351", "8.3.2.0"], stamps
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def _apply_package(tmp: Path) -> Path:
    from creatio_schemas import EntitySchema, UserTaskSchema

    pkg = tmp / "UsrPkg"
    shutil.copytree(FIXTURES, pkg)
    contract = EntitySchema.create(pkg, "UsrContract", "Contract")
    contract.add_column("UsrAmount", "Integer")
    contract.save()
    UserTaskSchema.create(pkg, "UsrApprove_UserTask", "Approve", [("Caption", "Text")])
    return pkg


def _package_bytes(pkg: Path) -> dict[Path, bytes]:
    return {p.relative_to(pkg): p.read_bytes() for p in pkg.rglob("*") if p.is_file()}


def test_apply_stamps_the_projects_platform_version_and_takes_both_task_key_forms():
    import contextlib, io
    import proc
    from creatio_schemas.describe.lint import TASK_KEY
    for good in ("[PROJ-1] x", "[S62-T07] x", "[PROJ-1, S62-T07] x"):
        assert TASK_KEY.match(good), good
    for bad in ("[no key] x", "S62-T07 x", "[S62-] x"):
        assert not TASK_KEY.match(bad), bad
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        pkg = _apply_package(root)
        project = root / "project.json"
        project.write_text(json.dumps({"environment": {"platformVersion": "8.3.2"}}), encoding="utf-8")
        dsl = root / "p.toon"
        dsl.write_text("UsrStamp_Process,Stamp,[S62-T07] stamp\nStart,start,,Done\nDone,end", encoding="utf-8")
        with contextlib.redirect_stdout(io.StringIO()):
            assert proc.main(["apply", str(pkg), str(dsl), "--project", str(project)]) == 0
        props = json.loads((pkg / "Schemas" / "UsrStamp_Process" / "properties.json").read_text(encoding="utf-8-sig"))["Properties"]
        assert props["CreatedInVersion"] == "8.3.2.0", props


def test_apply_builds_the_story_process_and_reapplies_it():
    from contextlib import redirect_stdout
    from io import StringIO

    import proc

    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        pkg = _apply_package(root)
        fixture = HERE / "fixtures" / "UsrContractApproval.process.toon"
        command = ["apply", str(pkg), str(fixture)]
        before = _package_bytes(pkg)
        with redirect_stdout(StringIO()) as output:
            assert proc.main(command + ["--dry-run"]) == 0
        assert "+ element Start" in output.getvalue()
        assert _package_bytes(pkg) == before
        with redirect_stdout(StringIO()):
            assert proc.main(command) == 0
        name = "UsrContractApproval_Process"
        process = ProcessSchema(pkg, name)
        assert len(process.nodes()) == 5
        assert len(process.flows()) == 5
        with redirect_stdout(StringIO()) as output:
            assert proc.main(["inspect", str(pkg), name]) == 0
        inspected = output.getvalue()
        for expected in ("filter: UsrContract where Id = {Element:Start.Parameter:RecordId}", "Start [StartSignalEvent]", "ReadContract [ReadDataUserTask]",
                         "Decide [ExclusiveGateway]", "Approve [UsrApprove_UserTask]", "Done [TerminateEvent]",
                         " > 10000"):
            assert expected in inspected, inspected
        assert [el["A2"] for el in process.nodes()] == ["Start", "ReadContract", "Decide", "Approve", "Done"]
        expression = "{Element:ReadContract.Parameter:ResultEntity.EntityColumn:UsrAmount} > 10000"
        assert any(f["CI3"] == process.expressions.encode(expression) for f in process.flows())
        assert any(f.get("CI4") == 1 and f["CI2"] == process.element("Done")["UId"] for f in process.flows())
        before = _package_bytes(pkg)
        with redirect_stdout(StringIO()) as output:
            assert proc.main(command) == 0
        assert all(line.startswith("= ") for line in output.getvalue().splitlines()), output.getvalue()
        assert _package_bytes(pkg) == before
        changed = root / fixture.name
        changed.write_text(fixture.read_text(encoding="utf-8").replace("> 10000", "> 20000"), encoding="utf-8")
        with redirect_stdout(StringIO()) as output:
            assert proc.main(["apply", str(pkg), str(changed), "--dry-run"]) == 0
        assert "~ flow Decide -> Approve" in output.getvalue()
        assert _package_bytes(pkg) == before
        with redirect_stdout(StringIO()) as output:
            assert proc.main(["apply", str(pkg), str(changed)]) == 0
        assert "~ flow Decide -> Approve" in output.getvalue()
        assert " > 20000" in ProcessSchema(pkg, name).describe()


def test_apply_defaults_the_end_caption_and_preserves_an_explicit_caption():
    from contextlib import redirect_stdout
    from io import StringIO

    import proc

    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        pkg = _apply_package(root)
        path = root / "UsrOrder.process.toon"
        name = "UsrOrder_Process"
        source = f"{name},Order,[PROJ-1] order\nStart,start,,Done\nDone,end"
        for row_suffix, expected_change, caption in (("", "+", "End"), (",Finished", "~", "Finished"),
                                                     ("", "~", "End")):
            path.write_text(source + row_suffix + "\n", encoding="utf-8")
            with redirect_stdout(StringIO()) as output:
                assert proc.main(["apply", str(pkg), str(path)]) == 0
            assert f"{expected_change} element Done ({caption})" in output.getvalue().splitlines()
            with redirect_stdout(StringIO()) as output:
                assert proc.main(["inspect", str(pkg), name]) == 0
            assert f"Done [TerminateEvent] caption={caption!r}" in output.getvalue()


def test_apply_stops_at_the_invalid_row_without_writing():
    from contextlib import redirect_stderr, redirect_stdout
    from io import StringIO

    import proc

    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        pkg = _apply_package(root)
        before = _package_bytes(pkg)
        fixture = HERE / "fixtures" / "UsrContractApproval.process.toon"
        source = fixture.read_text(encoding="utf-8")
        changed = root / fixture.name
        for old, new, message in (
            ("ReadContract,read,", "ReadContract,unknown,", "unknown kind"),
            ("contract,Decide,entity", "contract,Missing,entity", "unknown Next target"),
            ("contract,Decide,entity", "contract,,entity", "missing Next"),
            ("entity=UsrContract;filter=Id", "entity=UsrContract;unknown=Id", "unknown Params key 'unknown' for read"),
        ):
            assert old in source
            changed.write_text(source.replace(old, new), encoding="utf-8")
            with redirect_stderr(StringIO()) as err:
                assert proc.main(["apply", str(pkg), str(changed)]) == 1
            assert "row 3 'ReadContract'" in err.getvalue() and message in err.getvalue(), err.getvalue()
            assert _package_bytes(pkg) == before
        with redirect_stdout(StringIO()):
            assert proc.main(["apply", str(pkg), str(fixture)]) == 0
        before = _package_bytes(pkg)
        changed.write_text(source.replace("ReadContract,read,", "ReadContract,delete,"), encoding="utf-8")
        with redirect_stderr(StringIO()) as err:
            assert proc.main(["apply", str(pkg), str(changed)]) == 1
        assert "row 3 'ReadContract': existing element has a different kind" in err.getvalue()
        assert _package_bytes(pkg) == before


def test_apply_stops_on_invalid_next_condition_operators():
    from contextlib import redirect_stderr
    from io import StringIO

    import proc

    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        pkg = _apply_package(root)
        before = _package_bytes(pkg)
        changed = root / "UsrContractApproval.process.toon"
        source = (HERE / "fixtures" / changed.name).read_text(encoding="utf-8")
        for condition, message in (
            ("a = true", "'=' assigns in C# - write '=='"),
            ("a or b", "'or' is not a C# operator - write '||'"),
            ("a AND b", "'AND' is not a C# operator - write '&&'"),
            ("not a", "'not' is not a C# operator - write '!'"),
        ):
            start = source.index("Approve?") + len("Approve?")
            end = source.index(" | Done", start)
            changed.write_text(source[:start] + condition + source[end:], encoding="utf-8")
            with redirect_stderr(StringIO()) as err:
                assert proc.main(["apply", str(pkg), str(changed)]) == 1
            assert f"stop: row 4 'Decide': Next condition {condition!r}: {message}" in err.getvalue(), err.getvalue()
            assert _package_bytes(pkg) == before


def test_apply_next_accepts_csharp_and_masks_references_and_strings():
    from creatio_schemas.process.apply import _flows

    for condition in (
        "a == b || c > 5",
        '{Element:X.Parameter:Y} == "a=b"',
        '{Element:X.Parameter:or=Y} != "and" && amount <= 5 && order >= 1 && !notice',
        r'a == "a\" or b=c" && b < 5',
    ):
        assert _flows(f"Approve?{condition} | Done", "if") == [("Approve", condition), ("Done", "")]


def test_apply_other_kinds_and_notes_for_omitted_elements():
    from creatio_schemas.process.apply import apply_file

    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        pkg = _apply_package(root)
        (root / "body.cs").write_text("return true;", encoding="utf-8")
        dsl = root / "UsrOrder.process.toon"
        rows = [
            "UsrOrder_Process,Order,[PROJ-1] order",
            "param,Amount,Integer,Variable,10",
            "Start,start,,Add",
            "Add,add,,Modify,entity=UsrContract;UsrAmount={Parameter:Amount}",
            """Modify,modify,,Delete,entity=UsrContract;filter='UsrAmount > 2; UsrAmount < 20';UsrAmount=25""",
            "Delete,delete,,Formula,entity=UsrContract;filter=UsrAmount = 25",
            "Formula,formula,,Call,expr={Parameter:Amount} + 1;result=Amount",
            "Call,sub,,Script,calls=UsrChild_Process;Amount={Parameter:Amount}",
            "Script,script,,Done,file=body.cs",
            "Done,end",
            "",
            "UsrChild_Process,Child,[PROJ-1] child",
            "param,Amount,Integer,In",
            "Start,start,,Done",
            "Done,end",
            "",
            "UsrTimer_Process,Timer,[PROJ-1] timer",
            "Tick,timer,,Done,cron=0 0 0 * * ? *",
            "Done,end",
        ]
        dsl.write_text("\n".join(rows), encoding="utf-8")
        applied = apply_file(pkg, dsl, dry_run=False, env=None)
        assert "+ element Tick" in applied
        process = ProcessSchema(pkg, "UsrOrder_Process")
        assert process.record_values(process.element("Add")) == [("UsrAmount", "{Parameter:Amount}")]
        assert "UsrAmount < 20" in process.describe_filter(process.element("Modify"))
        assert process.get_script("Script") == "return true;"
        assert ProcessSchema(pkg, "UsrTimer_Process").element("Tick")["PS1"] == "0 0 0 * * ? *"
        same = apply_file(pkg, dsl, dry_run=False, env=None)
        assert all(line.startswith("= ") for line in same), same
        rows[1] = rows[1].replace(",10", ",20")
        rows[7] = rows[7].replace(",Script,", ",Done,")
        rows.pop(8)
        dsl.write_text("\n".join(rows), encoding="utf-8")
        changes = apply_file(pkg, dsl, dry_run=False, env=None)
        assert "~ param Amount" in changes
        assert "note element Script not in the file" in changes
        process = ProcessSchema(pkg, "UsrOrder_Process")
        assert process.element("Script")
        assert [flow["CI2"] for flow in process.flows() if flow["CI1"] == process.element("Call")["UId"]] == [
            process.element("Done")["UId"]
        ]
        before = _package_bytes(pkg)
        for head, message in (
            ("UsrTimer_Process,Timer,[PROJ-1] timer,x", "unknown flag"),
            ("UsrTimer_Process,Timer,Missing key", "comment must start with a task key"),
        ):
            rows[-3] = head
            dsl.write_text("\n".join(rows), encoding="utf-8")
            try:
                apply_file(pkg, dsl, dry_run=False, env=None)
            except ValueError as exc:
                assert message in str(exc), exc
            else:
                raise AssertionError(message)
            assert _package_bytes(pkg) == before


ACTIVITY_SOURCE = (
    "UsrActivity_Process,Activity,[PROJ-1] Add an activity\n"
    "param,UsrDueDate,DateTime,Variable,\n"
    "Start,start,Start,AddActivity\n"
    "AddActivity,add,Add activity,Done,entity=Activity;Title=Review request;"
    "Owner=5d2a1c3e-0000-4000-8000-000000000005;Contact=5d2a1c3e-0000-4000-8000-000000000006;"
    "DueDate={Parameter:UsrDueDate}\n"
    "Done,end\n"
)


def test_add_activity_uses_cached_column_types_and_references():
    from creatio_schemas.entity.hierarchy import cache_path
    from creatio_schemas.files import EMPTY_GUID
    from creatio_schemas.process.apply import apply_file

    fixture = HERE / "fixtures" / "Activity.base.json"
    base = json.loads(fixture.read_text(encoding="utf-8"))
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        pkg = _apply_package(root)
        cache = cache_path(pkg, "Activity")
        cache.parent.mkdir(parents=True)
        shutil.copyfile(fixture, cache)
        source = root / "UsrActivity.process.toon"
        source.write_text(ACTIVITY_SOURCE, encoding="utf-8")
        apply_file(pkg, source, dry_run=False, env=None)
        process = ProcessSchema(pkg, "UsrActivity_Process")
        element = process.element("AddActivity")
        param = process.element_param(element, "RecordDefValues")
        items = json.loads(param["L8"]["GS2"])["$values"]
        assert len(items) == 4
        for item, column in zip(items, base["schema"]["D2"]):
            value = json.loads(item["parameterValue"]["value"])
            assert item["schemaUId"]["value"] == base["uid"]
            assert item["columnMetaPath"]["value"] == column["UId"]
            assert value["DataValueTypeUId"] == column["S2"]
            assert value["ReferenceSchemaUId"] == column.get("S4", EMPTY_GUID)


def test_activity_without_cache_names_the_base_command():
    from creatio_schemas.process.apply import apply_file

    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        pkg = _apply_package(root)
        source = root / "UsrActivity.process.toon"
        source.write_text(ACTIVITY_SOURCE, encoding="utf-8")
        try:
            apply_file(pkg, source, dry_run=False, env=None)
        except ValueError as exc:
            assert "object Activity is not in the workspace: run objects.py base <package> Activity --env <env> first, or give -e" in str(exc)
        else:
            raise AssertionError("expected missing Activity columns")


def test_missing_stock_columns_are_fetched_for_apply_and_element_set():
    from contextlib import redirect_stdout
    from io import StringIO
    from unittest.mock import patch

    import proc
    from creatio_schemas.entity.hierarchy import cache_path, load_base

    base = json.loads((HERE / "fixtures" / "Activity.base.json").read_text(encoding="utf-8"))
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        pkg = _apply_package(root)
        source = root / "UsrActivity.process.toon"
        source.write_text(ACTIVITY_SOURCE, encoding="utf-8")
        with patch("creatio_schemas.entity.hierarchy.fetch_base", return_value=base) as fetch, redirect_stdout(StringIO()):
            assert proc.main(["apply", str(pkg), str(source), "-e", "dev"]) == 0
            fetch.assert_called_once()
            clio, entity, package = fetch.call_args.args
            assert (clio.env, entity, package) == ("dev", "Activity", "UsrPkg")
            assert load_base(pkg, "Activity") == base
            cache_path(pkg, "Activity").unlink()
            fetch.reset_mock()
            assert proc.main(["element", str(pkg), "UsrActivity_Process", "set", "AddActivity",
                              "Title=Review activity", "--env", "dev"]) == 0
            fetch.assert_called_once()
            assert load_base(pkg, "Activity") == base
        process = ProcessSchema(pkg, "UsrActivity_Process")
        assert dict(process.record_values(process.element("AddActivity")))["Title"] == '"Review activity"'


def test_task_row_rejects_undeclared_parameter():
    from creatio_schemas.process.apply import apply_file

    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        pkg = _apply_package(root)
        source = root / "UsrContractApproval.process.toon"
        fixture = HERE / "fixtures" / source.name
        source.write_text(fixture.read_text(encoding="utf-8").replace(";Caption=", ";UsrTitle="), encoding="utf-8")
        try:
            apply_file(pkg, source, dry_run=False, env=None)
        except ValueError as exc:
            assert "unknown Params key 'UsrTitle' for task" in str(exc)
        else:
            raise AssertionError("expected an unknown user task parameter")


def test_formula_cell_stores_doubled_quotes_as_one_pair():
    from creatio_schemas.process.apply import apply_file

    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        pkg = _apply_package(root)
        source = root / "UsrActivity.process.toon"
        source.write_text(
            "UsrActivity_Process,Activity,[PROJ-1] Build a title\n"
            "param,UsrTitle,Text,Variable,\n"
            "Start,start,Start,Title\n"
            'Title,formula,Build title,Done,"expr=""Review request "";result=UsrTitle"\n'
            "Done,end\n",
            encoding="utf-8",
        )
        apply_file(pkg, source, dry_run=False, env=None)
        assert ProcessSchema(pkg, "UsrActivity_Process").element("Title")["CH1"] == '"Review request "'


def test_apply_interactive_task_matches_designer_export():
    from creatio_schemas import UserTaskSchema
    from creatio_schemas.process.apply import apply_file

    exported_pkg = HERE / "fixtures" / "UsrWaitProbe"
    exported = ProcessSchema(exported_pkg, "UsrWaitProbe_Process")
    assert exported.diff() == ""
    exported_el = exported.element("UserTask1")
    assert exported_el.get("BO2") is True and "IL3" not in exported_el

    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        pkg = _apply_package(root)
        wait_task = UserTaskSchema.create(pkg, "UsrWait_UserTask", "Wait", interactive=True)
        sync_task = UserTaskSchema.create(pkg, "UsrSync_UserTask", "Sync", interactive=False)
        source = root / "UsrWait.process.toon"
        source.write_text(
            "UsrWait_Process,Wait process,[PROJ-1] Interactive and sync user tasks\n"
            "Start,start,Start,WaitStep\n"
            "WaitStep,task,Wait step,PerformStep,task=UsrWait_UserTask\n"
            "PerformStep,task,Perform step,SyncStep,task=performTask;Recommendation=Review;OwnerId={SysVariable.CurrentUserContact}\n"
            "SyncStep,task,Sync step,Done,task=UsrSync_UserTask\n"
            "Done,end\n",
            encoding="utf-8",
        )
        apply_file(pkg, source, dry_run=False, env=None)
        proc_schema = ProcessSchema(pkg, "UsrWait_Process")
        assert proc_schema.errors() == []
        wait_el = proc_schema.element("WaitStep")
        perform_el = proc_schema.element("PerformStep")
        sync_el = proc_schema.element("SyncStep")
        assert wait_el["J6"] == wait_task.uid
        assert wait_el.get("BO2") == exported_el.get("BO2") is True
        assert ("IL3" in wait_el) == ("IL3" in exported_el) is False
        assert wait_el.get("BO3") is True
        assert perform_el["J6"] == "b5c726f2-af5b-4381-bac6-913074144308"
        assert perform_el.get("BO2") is True and "IL3" not in perform_el
        assert sync_el["J6"] == sync_task.uid and sync_el.get("IL3") is True
        # Re-applying is idempotent, and clears a stale IL3 left on an existing interactive element
        same = apply_file(pkg, source, dry_run=False, env=None)
        assert all(line.startswith("= ") for line in same), same
        wait_el["IL3"] = True
        proc_schema.save()
        fixed = apply_file(pkg, source, dry_run=False, env=None)
        assert "~ element WaitStep" in fixed
        assert "IL3" not in ProcessSchema(pkg, "UsrWait_Process").element("WaitStep")


# -- record filter grammar (S62-T01) ------------------------------------------- #

# the platform columns the designer's filters of UsrFilterProbe name: (type, referenced object), as their dataValueType shows
PROBE_COLUMNS = {
    "Activity": {"ShowInScheduler": ("Boolean", None), "StartDate": ("DateTime", None), "DueDate": ("DateTime", None), "Owner": ("Lookup", "Contact"),
                 "Lead": ("Lookup", "Lead"), "IsAutoSubmitted": ("Boolean", None), "ActivityCategory": ("Lookup", "ActivityCategory")},
    "ActivityParticipant": {"Activity": ("Lookup", "Activity"), "Participant": ("Lookup", "Contact")},
    "City": {"TimeZone": ("Lookup", "TimeZone")}, "Contact": {"City": ("Lookup", "City")},
    "Opportunity": {"Account": ("Lookup", "Account"), "Stage": ("Lookup", "OpportunityStage")},
    "OpportunityStage": {"Successful": ("Boolean", None), "End": ("Boolean", None)}, "Account": {"Industry": ("Lookup", "AccountIndustry")},
    "Call": {"Lead": ("Lookup", "Lead")}, "FormSubmit": {"AdCampaign": ("Lookup", "AdCampaign"), "Contact": ("Lookup", "Contact")},
    "Lead": {"QualifyStatus": ("Lookup", "QualifyStatus"), "MovedToFinalStateOn": ("DateTime", None)}, "QualifyStatus": {"IsFinal": ("Boolean", None)},
}
PROBE_ROWS = {"email": ("8038a396-7825-e011-8165-00155d043204", "Email"), "paper work": ("2365ae4f-58e6-df11-971b-001d60e938c6", "Paper work"),
              "to do": ("f51c4643-58e6-df11-971b-001d60e938c6", "To do"), "meeting": ("42c74c49-58e6-df11-971b-001d60e938c6", "Meeting")}
STATE_ROWS = {"Open": "5d2a1c3e-0000-4000-8000-00000000000a", "Paid": "5d2a1c3e-0000-4000-8000-00000000000b", "Closed": "5d2a1c3e-0000-4000-8000-00000000000c"}


def _generated_free(node):
    """A stored filter without what each build makes afresh: keys, captions, display values, an `in` item's Id; items as a list."""
    if isinstance(node, list):
        return [_generated_free(x) for x in node]
    if not isinstance(node, dict):
        return node
    return {k: [_generated_free(x) for x in v.values()] if k == "items" else _generated_free(v) for k, v in node.items()
            if k not in ("key", "leftExpressionCaption", "displayValue", "Id", "Name")}


def _same_filter(a: str, b: str) -> bool:
    x, y = json.loads(a), json.loads(b)
    return list(x) == list(y) and all(_generated_free(json.loads(x[k])) == _generated_free(json.loads(y[k]))
                                      for k in ("serializedFilterEditData", "dataSourceFilters"))


def _stored_filters(node):
    if isinstance(node, dict):
        for v in node.values():
            yield from ([v] if isinstance(v, str) and "serializedFilterEditData" in v else _stored_filters(v))
    elif isinstance(node, list):
        for v in node:
            yield from _stored_filters(v)


def _ledger_package(tmp: Path) -> Path:
    """UsrPkg with the live proof's objects: UsrClient, UsrOrderState (three bound rows), UsrOrder, UsrOrderItem; Activity in the base cache."""
    from creatio_schemas import EntitySchema
    from creatio_schemas.entity.hierarchy import cache_path

    pkg = tmp / "UsrPkg"
    shutil.copytree(FIXTURES, pkg)
    for name, cols in (("UsrClient", [("UsrRegion", "ShortText", None)]), ("UsrOrderState", []),
                       ("UsrOrder", [("UsrClient", "Lookup", "UsrClient"), ("UsrState", "Lookup", "UsrOrderState"), ("UsrDue", "DateTime", None),
                                     ("UsrNumber", "ShortText", None), ("UsrTotal", "Integer", None), ("UsrActivity", "Lookup", "Activity")]),
                       ("UsrOrderItem", [("UsrOrder", "Lookup", "UsrOrder"), ("UsrDone", "Boolean", None)])):
        entity = EntitySchema.create(pkg, name, name[3:])
        for col, kind, ref in cols:
            entity.add_column(col, kind, ref=ref)
        entity.save()
    binding = pkg / "Data" / "UsrOrderState"
    binding.mkdir(parents=True)
    (binding / "descriptor.json").write_text(json.dumps({"Descriptor": {"Schema": {"Name": "UsrOrderState"}, "Columns": []}}), encoding="utf-8")
    (binding / "data.json").write_text(json.dumps({"PackageData": [{"Row": [{"ColumnName": "Id", "Value": i}, {"ColumnName": "Name", "Value": n}]}
                                                                  for n, i in STATE_ROWS.items()]}), encoding="utf-8")
    cache = cache_path(pkg, "Activity")
    cache.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(HERE / "fixtures" / "Activity.base.json", cache)
    p = ProcessSchema.create(pkg, "UsrLedger_Process", "Ledger")
    p.add_param("Region", "Text")
    p.add_param("From", "DateTime")
    p.set_entity(p.add_element("readData", "ReadOrder", "Read order", after="StartEvent1", before="TerminateEvent1"), "UsrOrder")
    p.set_entity(p.add_element("readData", "ReadItem", "Read item", after="ReadOrder", before="TerminateEvent1"), "UsrOrderItem")
    p.save()
    return pkg


def _filter_of(p: ProcessSchema, element: str) -> dict:
    from creatio_schemas import filters
    return filters.load(p.element_param(p.element(element), "DataSourceFilters")["L8"]["GS2"])


def test_the_designers_filters_round_trip_through_the_grammar():
    # every filter of the export: JSON -> text -> JSON equal but for the generated keys and captions; the text a fixed point
    from creatio_schemas import filters
    from creatio_schemas.workspace import BASE_COLUMNS
    probe = HERE / "fixtures" / "UsrFilterProbe"
    texts = []
    for folder in sorted((probe / "Schemas").iterdir()):
        p = ProcessSchema(probe, folder.name)
        for raw in dict.fromkeys(_stored_filters(p.meta)):
            text = filters.summarize(filters.load(raw), decode=p.expressions.decode)
            root, _, grammar = text.partition(" where ")
            rebuilt = filters.build(root, grammar, lambda e: {**BASE_COLUMNS, **PROBE_COLUMNS.get(e, {})}, p.expressions.encode,
                                    lambda schema, value: PROBE_ROWS.get(value.lower()))
            assert _same_filter(raw, rebuilt), text
            assert filters.summarize(filters.load(rebuilt), decode=p.expressions.decode) == text
            texts.append(text)
    assert len(texts) == 12, texts
    assert ("Activity where ShowInScheduler = True and StartDate >= {Parameter:SearchStartDate} and DueDate <= {Parameter:SearchEndDate} and "
            "(exists ActivityParticipant where (ActivityParticipant.Activity = Id and ActivityParticipant.Participant in ({Parameter:ContactId})) "
            "or Owner in ({Parameter:ContactId}))") in texts
    assert "TimeZone where exists Contact where (Contact.City.TimeZone = Id and Contact.Id = {Parameter:ContactId})" in texts
    assert "Activity where Lead in ({Parameter:LeadId}) and ActivityCategory in (Paper work, To do, Meeting)" in texts
    assert "Lead where QualifyStatus.IsFinal = True and MovedToFinalStateOn is null (date only)" in texts
    assert any(t.startswith("Contact where exists FormSubmit") and " and not exists FormSubmit where (" in t for t in texts)


def test_filter_or_group():
    with tempfile.TemporaryDirectory() as tmp:
        p = ProcessSchema(_ledger_package(Path(tmp)), "UsrLedger_Process")
        p.set_filter(p.element("ReadOrder"), "UsrNumber = A or UsrNumber = B; UsrTotal > 5")  # `and` / `;` bind first
        f = _filter_of(p, "ReadOrder")
        first, second = f["items"].values()
        assert f["logicalOperation"] == 1 and first["leftExpression"]["columnPath"] == "UsrNumber"
        assert second["className"] == "Terrasoft.FilterGroup" and second["logicalOperation"] == 0 and len(second["items"]) == 2
        assert p.describe_filter(p.element("ReadOrder")) == "UsrOrder where UsrNumber = A or (UsrNumber = B and UsrTotal > 5)"


def test_filter_in_list_by_names():
    with tempfile.TemporaryDirectory() as tmp:
        p = ProcessSchema(_ledger_package(Path(tmp)), "UsrLedger_Process")
        p.set_filter(p.element("ReadOrder"), "UsrState in (Open, paid) and UsrState not in (Closed)")
        item, negated = _filter_of(p, "ReadOrder")["items"].values()
        assert (item["className"], item["filterType"], item["comparisonType"], item["dataValueType"], item["referenceSchemaName"]) == \
            ("Terrasoft.InFilter", 4, 3, 10, "UsrOrderState")
        assert [r["parameter"]["value"] for r in item["rightExpressions"]] == [
            {"Name": n, "Id": STATE_ROWS[n], "value": STATE_ROWS[n], "displayValue": n} for n in ("Open", "Paid")]
        assert negated["comparisonType"] == 4
        stored = p.element_param(p.element("ReadOrder"), "DataSourceFilters")["L8"]["GS2"]
        run = next(iter(json.loads(json.loads(stored)["dataSourceFilters"])["items"].values()))
        assert [r["parameter"]["value"] for r in run["rightExpressions"]] == [STATE_ROWS["Open"], STATE_ROWS["Paid"]]  # the bare Id at run time
        assert p.describe_filter(p.element("ReadOrder")) == "UsrOrder where UsrState in (Open, Paid) and UsrState not in (Closed)"


def test_filter_two_hop_path():
    with tempfile.TemporaryDirectory() as tmp:
        p = ProcessSchema(_ledger_package(Path(tmp)), "UsrLedger_Process")
        p.set_filter(p.element("ReadItem"), "UsrOrder.UsrClient.UsrRegion = {Parameter:Region}")
        (item,) = _filter_of(p, "ReadItem")["items"].values()
        assert item["leftExpression"]["columnPath"] == "UsrOrder.UsrClient.UsrRegion" and item["dataValueType"] == 27
        assert item["rightExpression"]["parameter"]["dataValueType"] == 26
        # a hop through an object the workspace does not hold: its columns from the base cache (Activity)
        p.set_filter(p.element("ReadOrder"), "UsrActivity.Title = Call and UsrActivity.Owner is not null")
        title, owner = _filter_of(p, "ReadOrder")["items"].values()
        assert title["leftExpression"]["columnPath"] == "UsrActivity.Title" and owner["referenceSchemaName"] == "Contact"
        assert p.describe_filter(p.element("ReadItem")) == "UsrOrderItem where UsrOrder.UsrClient.UsrRegion = {Parameter:Region}"


def test_filter_exists_on_a_back_reference():
    from creatio_schemas.describe import describe_item
    with tempfile.TemporaryDirectory() as tmp:
        pkg = _ledger_package(Path(tmp))
        p = ProcessSchema(pkg, "UsrLedger_Process")
        p.set_filter(p.element("ReadOrder"), "exists UsrOrderItem where UsrOrderItem.UsrOrder = Id and UsrOrderItem.UsrDone = false")
        (item,) = _filter_of(p, "ReadOrder")["items"].values()
        assert (item["className"], item["filterType"], item["comparisonType"], item["isAggregative"], item["dataValueType"]) == \
            ("Terrasoft.ExistsFilter", 5, 15, True, 0)
        assert item["leftExpression"]["columnPath"] == "[UsrOrderItem:UsrOrder].Id"
        sub = item["subFilters"]
        assert sub["rootSchemaName"] == "UsrOrderItem" and sub["key"] and [i["leftExpression"]["columnPath"] for i in sub["items"].values()] == ["UsrDone"]
        text = "UsrOrder where exists UsrOrderItem where (UsrOrderItem.UsrOrder = Id and UsrOrderItem.UsrDone = False)"
        assert p.describe_filter(p.element("ReadOrder")) == text
        p.set_filter(p.element("ReadOrder"), "not exists UsrOrderItem where (UsrOrderItem.UsrOrder = Id) and UsrNumber = A")
        first, _ = _filter_of(p, "ReadOrder")["items"].values()
        assert first["comparisonType"] == 16 and not first["subFilters"]["items"]
        for bad in ("exists UsrOrderItem where UsrOrderItem.UsrDone = false", "exists UsrOrderItem where UsrOrderItem.UsrDone = Id"):
            try:
                p.set_filter(p.element("ReadOrder"), bad)
                raise AssertionError(bad)
            except (KeyError, ValueError) as e:
                assert "UsrOrderItem" in str(e), str(e)
        # describe item: the filter whole in the grammar; detail=true the stored JSON uncut
        p.set_filter(p.element("ReadOrder"), text.partition(" where ")[2])
        p.save()
        plain = describe_item(pkg, "UsrLedger_Process", "element ReadOrder")
        assert f"    DataSourceFilters = {text}\n" in plain + "\n", plain
        raw = p.element_param(p.element("ReadOrder"), "DataSourceFilters")["L8"]["GS2"]
        assert f"DataSourceFilters = Const: {raw}" in describe_item(pkg, "UsrLedger_Process", "element ReadOrder detail=true") and len(raw) > 160


def test_filter_datetime_compare():
    with tempfile.TemporaryDirectory() as tmp:
        p = ProcessSchema(_ledger_package(Path(tmp)), "UsrLedger_Process")
        p.set_filter(p.element("ReadOrder"), "UsrDue >= {Parameter:From} and UsrDue < 2026-01-31 (date only)")
        param, const = _filter_of(p, "ReadOrder")["items"].values()
        assert param["dataValueType"] == const["dataValueType"] == 7  # the outer type is the column's, as the designer's
        assert param["rightExpression"]["parameter"]["dataValueType"] == 26
        assert const["rightExpression"]["parameter"] == {"className": "Terrasoft.Parameter", "dataValueType": 7, "value": '"2026-01-31T00:00:00.000"'}
        assert const["trimDateTimeParameterToDate"] is True and param["trimDateTimeParameterToDate"] is False
        assert p.describe_filter(p.element("ReadOrder")) == "UsrOrder where UsrDue >= {Parameter:From} and UsrDue < 2026-01-31T00:00:00.000 (date only)"
        try:
            p.set_filter(p.element("ReadOrder"), "UsrDue < tomorrow")
            raise AssertionError("not a date")
        except ValueError as e:
            assert "ISO date" in str(e)


def test_filter_operators_the_export_lacks():
    # derived from Terrasoft.ComparisonType / FilterType / BetweenFilter of the client; the live step proves them
    with tempfile.TemporaryDirectory() as tmp:
        p = ProcessSchema(_ledger_package(Path(tmp)), "UsrLedger_Process")
        text = ('UsrTotal > 5 and UsrNumber contains x and UsrNumber starts with y and UsrNumber ends with "a, b" and '
                "UsrDue between 2026-01-01T00:00:00.000 and 2026-02-01T10:30:00.000")
        p.set_filter(p.element("ReadOrder"), text)
        items = list(_filter_of(p, "ReadOrder")["items"].values())
        assert [(i["filterType"], i["comparisonType"]) for i in items] == [(1, 7), (1, 11), (1, 9), (1, 13), (3, 0)]
        between = items[-1]
        assert between["className"] == "Terrasoft.BetweenFilter"
        assert [between[k]["parameter"]["value"] for k in ("rightLessExpression", "rightGreaterExpression")] == [
            '"2026-01-01T00:00:00.000"', '"2026-02-01T10:30:00.000"']
        assert p.describe_filter(p.element("ReadOrder")) == "UsrOrder where " + text


def test_filter_unknown_hop_stops():
    with tempfile.TemporaryDirectory() as tmp:
        p = ProcessSchema(_ledger_package(Path(tmp)), "UsrLedger_Process")
        for text, message in (("UsrClient.UsrNope = x", "UsrClient.UsrNope: UsrClient (hop 2) has no column UsrNope"),
                              ("UsrActivity.Owner.UsrNope = x", "UsrActivity.Owner.UsrNope: Contact (hop 3) has no column UsrNope"),
                              ("UsrNumber.UsrNope = x", "UsrNumber.UsrNope: UsrOrder.UsrNumber is not a lookup")):
            try:
                p.set_filter(p.element("ReadOrder"), text)
                raise AssertionError(text)
            except KeyError as e:
                assert message in str(e), str(e)


def test_apply_filter_cell_builds_what_the_command_builds():
    from contextlib import redirect_stdout
    from io import StringIO

    import proc
    from creatio_schemas.process.apply import apply_file

    text = "UsrState in (Open, Paid) and (UsrNumber = A or UsrClient.UsrRegion = {Parameter:Region})"
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        pkg = _ledger_package(root)
        source = root / "UsrLedgerToon.process.toon"
        source.write_text("UsrLedgerToon_Process,Ledger toon,[PROJ-1] the filter grammar in a cell\n"
                          "param,Region,Text,Variable,\n"
                          "Start,start,Start,ReadOrder\n"
                          f'ReadOrder,read,Read order,Done,"entity=UsrOrder;filter={text}"\n'
                          "Done,end\n", encoding="utf-8")
        apply_file(pkg, source, dry_run=False, env=None)
        stored = lambda: (s := ProcessSchema(pkg, "UsrLedgerToon_Process")).element_param(s.element("ReadOrder"), "DataSourceFilters")["L8"]["GS2"]  # noqa: E731
        cell = stored()
        with redirect_stdout(StringIO()):  # the command on the same element: the same parameter UIds
            assert proc.main(["element", str(pkg), "UsrLedgerToon_Process", "filter", "ReadOrder", text]) == 0
        assert _same_filter(cell, stored()) and cell != stored()
        p = ProcessSchema(pkg, "UsrLedgerToon_Process")
        assert p.describe_filter(p.element("ReadOrder")) == "UsrOrder where " + text
        before = _package_bytes(pkg)
        assert all(line.startswith("= ") for line in apply_file(pkg, source, dry_run=False, env=None))  # nested keys do not churn
        assert _package_bytes(pkg) == before


SURGERY = HERE / "fixtures" / "UsrSurgeryProbe"  # T07: the designer's spellings, README.md beside it


def _surgery(tmp: Path) -> tuple[Path, Path]:
    """A copy of the two packages of UsrSurgeryProbe: (UsrSurgeryBase, UsrSurgeryNext)."""
    for name in ("UsrSurgeryBase", "UsrSurgeryNext"):
        shutil.copytree(SURGERY / name, tmp / name)
    return tmp / "UsrSurgeryBase", tmp / "UsrSurgeryNext"


def _main(*argv: str) -> int:
    import contextlib
    import io
    sys.path.insert(0, str(HERE.parent))
    import proc
    with contextlib.redirect_stdout(io.StringIO()):
        return proc.main([str(a) for a in argv])


def _properties(pkg: Path, name: str) -> dict:
    return json.loads(read(pkg / "Schemas" / name / "properties.json").lstrip("\ufeff"))["Properties"]


def test_surgery_fixture_round_trips_and_its_for_each_inspects_clean():
    for pkg, name in ((SURGERY / "UsrSurgeryBase", n) for n in ("UsrSurgeryForEach_Process", "UsrSurgeryBackground_Process", "UsrSurgeryText_Process")):
        p = ProcessSchema(pkg, name)
        assert p.render_metadata() == read(p.metadata_path).lstrip("\ufeff"), name
        assert p.validate() == [], (name, p.validate())  # row 151: the items' mappings are not "a missing parameter"
    p = ProcessSchema(SURGERY / "UsrSurgeryBase", "UsrSurgeryForEach_Process")
    assert p.describe_call(p.element("SubProcess1")).startswith(
        "for each of {Parameter:Contacts}: calls UsrSurgeryChild_Process with Name = {Parameter:Contacts.Parameter:Name}, JobTitle = ")


def test_new_version_copies_the_latest_of_the_family_with_the_exports_spelling():
    with tempfile.TemporaryDirectory() as tmp:
        base, nxt = _surgery(Path(tmp))
        v2 = ProcessSchema(nxt, "UsrSurgeryFamilyV2_Process")
        assert _main("new-version", nxt, "UsrSurgeryFamily_Process", "--activate") == 0  # any member names the family
        v3 = ProcessSchema(nxt, "UsrSurgeryFamilyV3_Process")
        desc = v3.descriptor.data
        assert desc["Parent"] == {"UId": "5d2a1c3e-0000-4000-8000-000000000011", "Name": "UsrSurgeryFamily_Process"} and desc["UId"] == v3.uid
        assert list(desc) == list(v2.descriptor.data)
        assert _properties(nxt, v3.name)["Version"] == "2" and _properties(nxt, v3.name)["IsActiveVersion"] == "True"
        assert _properties(nxt, v2.name)["IsActiveVersion"] == "False" and _properties(base, "UsrSurgeryFamily_Process")["IsActiveVersion"] == "False"
        s, old = v3.schema, v2.schema
        assert list(s) == list(old) and s["BK8"] == "5d2a1c3e-0000-4000-8000-000000000011" and s["IJ9"] == 2 and s["B6"] == old["B6"]
        text = read(v3.metadata_path)
        assert text.count(v3.uid) == read(v2.metadata_path).count(v2.uid) == 101 and v2.uid not in text
        assert [e["UId"] for e in v3.elements] == [e["UId"] for e in v2.elements]  # the designer keeps the element UIds
        assert v3.resources.get("Caption") == v2.resources.get("Caption")
        assert _main("new-version", base, "UsrSurgeryFamilyV3_Process") == 0  # into the root's package, not active
        v4 = ProcessSchema(base, "UsrSurgeryFamilyV4_Process")
        assert v4.schema["IJ9"] == 3 and v4.schema["B6"] == "5d2a1c3e-0000-4000-8000-0000000000f1" and "IJ7" not in v4.schema
        assert _properties(base, v4.name)["IsActiveVersion"] == "False" and _properties(nxt, v3.name)["IsActiveVersion"] == "True"


def test_foreach_add_map_retarget_and_inspect():
    with tempfile.TemporaryDirectory() as tmp:
        base, _ = _surgery(Path(tmp))
        name = "UsrSurgeryForEach_Process"
        assert _main("element", base, name, "add", "Loop", "--kind", "foreach", "--collection", "{Parameter:Contacts}",
                     "--calls", "UsrSurgeryChild_Process", "--after", "StartEvent1") == 0
        assert _main("element", base, name, "map", "Loop", "Name={Parameter:Contacts.Parameter:Name}", "Account={Parameter:AccountID}") == 0
        p = ProcessSchema(base, name)
        ours, theirs = p.element("Loop"), p.element("SubProcess1")
        keys = list(ours)
        assert keys.index("BP6") + 1 == keys.index("BP2") < keys.index("CK4") and list(ours["BP6"]) == list(theirs["BP6"])
        shape = lambda el: [(x["A2"], x["L1"], x["L12"], x["A3"]) for x in el["BP2"]]  # noqa: E731
        assert shape(ours) == shape(theirs)
        assert [x["UId"] for x in ours["BP2"]] == list(ours["BP6"].values())
        src = lambda el: el["BP2"][0]["L8"]  # noqa: E731
        assert src(ours) == src(theirs)
        item = lambda el, n: next(x for x in el["BP2"][0]["L18"] if x["A2"] == n)  # noqa: E731
        assert [x["A2"] for x in ours["BP2"][0]["L18"]] == [x["A2"] for x in theirs["BP2"][0]["L18"]]
        for n in ("Name", "Account"):
            assert item(ours, n)["L8"] == item(theirs, n)["L8"] and item(ours, n)["A3"] == item(theirs, n)["A3"], n
        assert p.validate() == [] and p.describe_call(ours) == ("for each of {Parameter:Contacts}: calls UsrSurgeryChild_Process with "
                                                                "Name = {Parameter:Contacts.Parameter:Name}, Account = {Parameter:AccountID}")
        assert _main("element", base, name, "retarget", "Loop", "--calls", "UsrSurgeryOther_Process") == 0
        p = ProcessSchema(base, name)
        p.set_calls(p.element("SubProcess3"), "UsrSurgeryChild_Process")  # a plain call: what referred to its outputs is reported
        assert p.validate() == [f"parameter {x}: [Parameter:4eab80eb-5a4d-45f5-995e-79fb4295e056] is not in the process"
                                for x in ("AddedContactsCount", "ExistingContacts")], p.validate()
        other = ProcessSchema(base, "UsrSurgeryOther_Process")
        loop, plain = p.element("Loop"), p.element("SubProcess3")
        assert loop["CK4"] == other.uid and [x["A2"] for x in loop["BP2"][0]["L18"]] == [x["A2"] for x in other.params]
        assert all(x["L8"] == {"GS5": other.uid} for x in loop["BP2"][0]["L18"])  # a new nested list, unmapped
        assert plain["BP2"] == [] and not [m for m in p.mappings if m["A2"] == "SubProcess3"]
        assert len([m for m in p.mappings if m["A2"] == "Loop"]) == len(other.params)  # and validate() named only the two above
        try:
            p.map_params(loop, {"Contacts": "{Parameter:Contacts.Parameter:Nope}"})
            raise AssertionError("an unknown item field must stop")
        except KeyError as e:
            assert "Contacts has no item field 'Nope'" in str(e)


def test_param_default_expression_constant_and_text_in_the_resources():
    with tempfile.TemporaryDirectory() as tmp:
        base, _ = _surgery(Path(tmp))
        name = "UsrSurgeryForEach_Process"
        expr = "{Parameter:Contacts}.Count - {Element:SubProcess3.Parameter:InsertedRecordsCount}"
        assert _main("param", base, name, "add", "Left", "--type", "Integer", "--default", expr) == 0
        assert _main("param", base, name, "add", "Five", "--type", "Integer", "--default", "5") == 0
        p = ProcessSchema(base, name)
        assert p.param("Left")["L8"] == p.param("ExistingContacts")["L8"]
        assert p.param("Five")["L8"] == {"GS1": 1, "GS2": "5", "GS5": p.uid} and p.validate() == []
        text = "UsrSurgeryText_Process"
        t = ProcessSchema(base, text)
        t.resources.cultures.setdefault("ru-RU", {})
        t.add_param("Query", "LongText", "In", default="Creatio")
        t.save()
        t = ProcessSchema(base, text)
        assert t.param("Query")["L8"] == {"GS1": 1, "GS5": t.uid} == t.param("SearchQuery")["L8"]
        for culture in ("en-US", "ru-RU"):
            assert [t.resources.get(f"Parameters.Query.{k}", culture) for k in ("Value", "DisplayValue")] == ["Creatio", "Creatio"], culture
        assert "SearchQuery (LongText, In) caption='SearchQuery' default=Const: Creatio" in t.describe()
        t.set_param_default(t.param("Query"), "{Parameter:SearchQuery}")  # a reference replaces the resource text
        assert t.param("Query")["L8"]["GS1"] == 3 and t.resources.get("Parameters.Query.Value") is None


def test_element_background_on_and_off_the_designers_way():
    with tempfile.TemporaryDirectory() as tmp:
        base, _ = _surgery(Path(tmp))
        name = "UsrSurgeryBackground_Process"
        meta = base / "Schemas" / name / "metadata.json"
        exported = read(meta)
        assert _main("element", base, name, "background", "SubProcess1", "off") == 0
        assert '"IL3"' not in json.dumps(ProcessSchema(base, name).element("SubProcess1"))
        assert _main("element", base, name, "background", "SubProcess1", "on") == 0
        assert read(meta) == exported  # back to the export, byte for byte
        assert _main("element", base, "UsrSurgeryForEach_Process", "background", "SubProcess1", "on") == 0
        keys = list(ProcessSchema(base, "UsrSurgeryForEach_Process").element("SubProcess1"))
        assert keys.index("IL3") == keys.index("IL2") + 1


def _read_item(read_uid: str, nested_uid: str) -> str:
    return f"[#[IsOwnerSchema:false].[IsSchema:false].[Element:{{{read_uid}}}].[Parameter:{{{nested_uid}}}]#]"


def test_designers_read_collection_item_decodes_and_encodes_to_its_bytes():
    p = ProcessSchema(SURGERY / "UsrSurgeryBase", "UsrSurgeryReadEach_Process")
    assert p.render_metadata() == read(p.metadata_path).lstrip("\ufeff")
    read_el, loop = p.element("ReadDataUserTask1"), p.element("SubProcess1")
    item = next(x for x in loop["BP2"][0]["L18"] if x["A2"] == "Account")
    readable = "{Element:ReadDataUserTask1.Parameter:ResultCompositeObjectList.Parameter:Account}"
    assert item["L8"]["GS2"] == _read_item(read_el["UId"], "0f9afd98-f004-a97b-c21b-1a0196d3ce19")
    assert p.expressions.decode(item["L8"]["GS2"]) == readable and p.expressions.encode(readable) == item["L8"]["GS2"]
    assert p.describe_call(loop).endswith(f"with Account = {readable}")


def _usr_item(base: Path) -> None:
    from creatio_schemas import EntitySchema
    item = EntitySchema.create(base, "UsrItem", "Item")
    item.add_column("UsrName", "ShortText")
    item.add_column("UsrAccount", "Lookup", ref="Account")
    item.save()


def test_apply_foreach_over_a_read_collection_writes_the_exports_spelling():
    from creatio_schemas.process.apply import apply_file

    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        base, _ = _surgery(root)
        _usr_item(base)
        each = "{Element:Read.Parameter:ResultCompositeObjectList.Parameter:"
        source = root / "UsrLoop.process.toon"
        source.write_text("UsrLoop_Process,Loop over items,[PROJ-1] the for-each row\n"
                          "param,Found,Integer,Variable,{Element:Read.Parameter:ResultRowsCount}\n"
                          "param,Greeting,Text,Variable,Hello\n"
                          "Start,start,Start,Read\n"
                          "Read,read,Read items,Loop,entity=UsrItem;collection=50\n"
                          "Loop,foreach,For each item,Done,collection={Element:Read.Parameter:ResultCompositeObjectList};"
                          f"calls=UsrSurgeryChild_Process;Name={each}UsrName}};Account={each}UsrAccount}}\n"
                          "Done,end\n", encoding="utf-8")
        lines = apply_file(base, source, dry_run=False, env=None)
        assert "+ element Loop" in lines and "+ param Found" in lines and "+ param Greeting" in lines, lines
        p = ProcessSchema(base, "UsrLoop_Process")
        ex = ProcessSchema(base, "UsrSurgeryReadEach_Process")
        read_el, ex_read = p.element("Read"), ex.element("ReadDataUserTask1")
        mine = lambda name: p.element_param(read_el, name)["L8"]  # noqa: E731
        theirs = lambda name: {**ex.element_param(ex_read, name)["L8"], "GS5": p.uid}  # noqa: E731
        for name in ("ResultType", "ReadSomeTopRecords", "NumberOfRecords"):
            assert mine(name) == theirs(name), name
        columns = p.workspace.column_uids("UsrItem")
        assert mine("EntityColumnMetaPathes") == {**theirs("EntityColumnMetaPathes"), "GS2": f"{columns['UsrName']};{columns['UsrAccount']}"}
        nested = {x["A2"]: x for x in p.element_param(read_el, "ResultCompositeObjectList")["L18"]}
        ex_nested = ex.element_param(ex_read, "ResultCompositeObjectList")["L18"][0]
        account = nested["UsrAccount"]
        assert list(account) == list(ex_nested) and account["UId"] == account["L17"] == columns["UsrAccount"]
        assert [account[k] for k in ("L1", "L9", "L12", "L8")] == [ex_nested[k] for k in ("L1", "L9", "L12", "L8")]
        assert account["A3"] == p.uid and account["IL2"] == read_el["UId"] and "L9" not in nested["UsrName"]
        assert p.resources.get("BaseElements.Read.Parameters.ResultCompositeObjectList.UsrAccount.Caption") == "UsrAccount"
        loop = p.element("Loop")
        item = next(x for x in loop["BP2"][0]["L18"] if x["A2"] == "Account")
        assert item["L8"] == {"GS1": 3, "GS2": _read_item(read_el["UId"], columns["UsrAccount"]), "GS5": p.uid}
        assert p.validate() == [] and p.describe_call(loop).endswith(f"Name = {each}UsrName}}, Account = {each}UsrAccount}}")
        assert p.param("Found")["L8"]["GS1"] == 3 and p.resources.get("Parameters.Greeting.Value") == "Hello"
        before = _package_bytes(base)
        again = apply_file(base, source, dry_run=False, env=None)
        assert all(line.startswith("= ") for line in again), again
        assert _package_bytes(base) == before
        for bad, message in (("{Element:Read.Parameter:ResultCompositeObjectList.EntityColumn:UsrName}", "a per-item column of Read is"),
                             ("{Element:Read.Parameter:Nope.Parameter:UsrName}", "cannot encode")):
            try:  # the old form and an unknown form stop; neither is stored as a constant
                p.map_params(loop, {"Name": bad})
                raise AssertionError(bad)
            except (KeyError, ValueError) as e:
                assert message in str(e), (bad, e)


def test_read_collection_and_map_from_the_command_line():
    with tempfile.TemporaryDirectory() as tmp:
        base, _ = _surgery(Path(tmp))
        _usr_item(base)
        name = "UsrSurgeryForEach_Process"
        assert _main("element", base, name, "add", "Items", "--kind", "readData", "--entity", "UsrItem", "--collection") == 0
        assert _main("element", base, name, "add", "Loop", "--kind", "foreach", "--collection", "{Element:Items.Parameter:ResultCompositeObjectList}",
                     "--calls", "UsrSurgeryChild_Process", "--after", "Items") == 0
        assert _main("element", base, name, "add", "Plain", "--kind", "readData", "--entity", "UsrItem") == 0
        p = ProcessSchema(base, name)
        try:  # a column of a Read that does not read a collection
            p.map_params(p.element("Loop"), {"Name": "{Element:Plain.Parameter:ResultCompositeObjectList.Parameter:Id}"})
            raise AssertionError("a Read without --collection has no per-item columns")
        except ValueError as e:
            assert "Plain does not read a collection" in str(e)
        assert _main("element", base, name, "map", "Loop", "--expr", "Account={Element:Items.Parameter:ResultCompositeObjectList.Parameter:UsrAccount}") == 0
        assert _main("element", base, name, "map", "Loop", "Name={Element:Items.Parameter:ResultCompositeObjectList.Parameter:Id}") == 0
        p = ProcessSchema(base, name)
        items = p.element("Items")
        assert p.element_param(items, "ResultType")["L8"]["GS2"] == "2" and p.element_param(items, "ReadSomeTopRecords")["L8"] == {}
        ids = p.workspace.column_uids("UsrItem")
        loop = {x["A2"]: x for x in p.element("Loop")["BP2"][0]["L18"]}
        assert loop["Account"]["L8"]["GS2"] == _read_item(items["UId"], ids["UsrAccount"])
        id_uid = loop["Name"]["L8"]["GS2"].rsplit("{", 1)[1][:36]
        assert loop["Name"]["L8"]["GS1"] == 3 and p.element_param(items, "EntityColumnMetaPathes")["L8"]["GS2"] == f"{ids['UsrAccount']};{id_uid}"
        assert _main("element", base, name, "add", "Bad", "--kind", "subProcess", "--collection", "5") != 0


def test_apply_gateway_wait_and_finish_metadata_and_reapply():
    from creatio_schemas.process.apply import apply_file

    source = HERE / "fixtures" / "UsrOrderWait_Process.toon"
    with tempfile.TemporaryDirectory() as tmp:
        pkg = _apply_package(Path(tmp))
        apply_file(pkg, source, dry_run=False, env=None)
        proc = ProcessSchema(pkg, source.stem)
        export = ProcessSchema(HERE / "fixtures" / "UsrFilterProbe", "UsrFilterProbeIn_Process")
        generated_fields = {"UId", "A2", "A3", "A4", "A5", "IL2", "BL3", "BL8"}
        for name, sample in (("Split", "ParallelGateway1"), ("Join", "ParallelGateway2")):
            actual = {k: v for k, v in proc.element(name).items() if k not in generated_fields}
            expected = {k: v for k, v in export.element(sample).items() if k not in generated_fields}
            assert actual == expected

        flows = {(f["CI1"], f["CI2"]): f for f in proc.flows()}
        for start, end in (("Split", "WaitSignal"), ("Split", "WaitTimer"), ("WaitSignal", "Join"),
                           ("WaitTimer", "Join"), ("Join", "Decide")):
            flow = flows[proc.element(start)["UId"], proc.element(end)["UId"]]
            assert short_type(flow) == "ProcessSchemaSequenceFlow" and "CI4" not in flow
        decide = proc.element("Decide")
        assert short_type(decide) == "ProcessSchemaInclusiveGateway"
        assert flows[decide["UId"], proc.element("WaitRecord")["UId"]]["CI4"] == 2
        assert flows[decide["UId"], proc.element("Done")["UId"]]["CI4"] == 1
        signal = proc.element("WaitSignal")
        assert short_type(signal) == "ProcessSchemaIntermediateCatchSignalEvent"
        assert (signal["CA1"], signal["CA2"], signal["CA3"]) == ("UsrOrderReady", True, False)
        timer = proc.element("WaitTimer")
        assert short_type(timer) == "ProcessSchemaIntermediateCatchTimerEvent"
        assert (timer["IL3"], timer["BY3"]) == (True, 0)
        assert proc.element_param(timer, "StartOffset")["L8"] == {"GS1": 1, "GS2": "5", "GS5": proc.uid}
        record = proc.element("WaitRecord")
        assert (record["CA1"], record["CA2"], record["CA3"], record["CA5"]) == ("null", False, True, 2)
        assert record["CA7"] and record["CA8"]
        assert short_type(proc.element("Done")) == "ProcessSchemaEndEvent"

        before = _package_bytes(pkg)
        assert all(line.startswith("= ") for line in apply_file(pkg, source, dry_run=False, env=None))
        assert _package_bytes(pkg) == before

        branch = flows[proc.element("Split")["UId"], proc.element("WaitSignal")["UId"]]
        branch["CI4"] = 1
        proc.save()
        assert "~ flow Split -> WaitSignal" in apply_file(pkg, source, dry_run=False, env=None)
        repaired = ProcessSchema(pkg, source.stem).element(branch["A2"])
        assert "CI4" not in repaired


def test_apply_record_wait_binds_start_record_id():
    from creatio_schemas.files import DVT_OF
    from creatio_schemas.process.apply import apply_file

    source = HERE / "fixtures" / "UsrOrderWait_Process.toon"
    with tempfile.TemporaryDirectory() as tmp:
        pkg = _apply_package(Path(tmp))
        apply_file(pkg, source, dry_run=False, env=None)
        proc = ProcessSchema(pkg, source.stem)
        start = proc.element("Start")
        record_id = proc.element_param(start, "RecordId")
        wait = proc.element("WaitUnfiltered")
        param = proc.element_param(wait, "RecordId")
        assert wait["FC2"] == wait["CA6"] == start["FC2"]
        assert wait["CA8"] is True
        assert param["IL2"] == wait["UId"] and record_id["IL2"] == start["UId"]
        assert param["L1"] == record_id["L1"] == DVT_OF["Guid"]
        assert param["L8"] == {
            "GS1": 3,
            "GS2": (f"[#[IsOwnerSchema:false].[IsSchema:false].[Element:{{{start['UId']}}}]."
                    f"[Parameter:{{{record_id['UId']}}}]#]"),
            "GS5": proc.uid,
        }

        # Rebuilding an older wait preserves the designer's start parameter and restores the same wait UId.
        wait.pop("FC1")
        wait.pop("FC2")
        wait.pop("CA8")
        proc.save()
        apply_file(pkg, source, dry_run=False, env=None)
        repaired = ProcessSchema(pkg, source.stem)
        assert repaired.element_param(repaired.element("Start"), "RecordId") == record_id
        assert repaired.element_param(repaired.element("WaitUnfiltered"), "RecordId") == param

        standalone = ProcessSchema(pkg, "UsrOrderReady_Process")
        catch = standalone.add_element("catchSignal", "WaitRecord", "Wait")
        standalone.set_signal(catch, "UsrContract", "modified")
        assert catch["FC2"] == catch["CA6"] and catch["CA8"] is True
        assert standalone.element_params(catch) == []


def test_apply_record_wait_requires_matching_record_start():
    from creatio_schemas.process.apply import apply_file

    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        pkg = _apply_package(root)
        before = _package_bytes(pkg)
        source = root / "UsrOrderWait_Process.toon"
        for start in (
            "Start,start,,WaitRecord",
            "Start,signal,,WaitRecord",
            "Start,signal,,WaitRecord,entity=UsrOrder;on=added",
            "Start,signal,,WaitRecord,entity=UsrContract;on=added\nManual,start,,WaitRecord",
        ):
            source.write_text(
                f"UsrOrderWait_Process,Wait for order,[S65-T07] Wait\n{start}\n"
                "WaitRecord,wait,,Done,entity=UsrContract;on=modified\nDone,finish\n",
                encoding="utf-8",
            )
            try:
                apply_file(pkg, source, dry_run=True, env=None)
            except ValueError as exc:
                assert str(exc) == (
                    "WaitRecord: a record-change wait needs the record the process was started with - "
                    "start the process by a signal on UsrContract, or wait on a signal (wait signal=)"
                )
            else:
                raise AssertionError(f"expected a record context stop for {start}")
            assert _package_bytes(pkg) == before


def test_apply_throw_signal_metadata_and_reapply():
    from creatio_schemas.process.apply import apply_file

    source = HERE / "fixtures" / "UsrOrderWait_Process.toon"
    with tempfile.TemporaryDirectory() as tmp:
        pkg = _apply_package(Path(tmp))
        assert "+ element ThrowReady" in apply_file(pkg, source, dry_run=False, env=None)
        sender = ProcessSchema(pkg, "UsrOrderReady_Process")
        throw = sender.element("ThrowReady")
        assert short_type(throw) == "ProcessSchemaIntermediateThrowSignalEvent"
        receiver = ProcessSchema(pkg, source.stem)
        assert throw["CC1"] == receiver.element("WaitSignal")["CA1"] == "UsrOrderReady"
        before = _package_bytes(pkg)
        assert "= element ThrowReady" in apply_file(pkg, source, dry_run=False, env=None)
        assert _package_bytes(pkg) == before


def test_apply_reports_named_stops_and_invalid_gateway_or_wait_rows():
    from creatio_schemas.process.apply import apply_file

    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        pkg = _apply_package(root)
        before = _package_bytes(pkg)
        source = root / "UsrOrderWait_Process.toon"
        for row, message in (
            ("onevent", "event sub-process: not in the toolkit: add an Event sub-process"),
            ("email", "not in the toolkit: add a Send email task"),
            ("webservice", "not in the toolkit: add a Call web service task"),
            ("lane", "not in the toolkit: add a lane"),
            ("parallel,,Done?true", "parallel Next accepts only unconditional targets"),
            ("wait,,Done", "wait requires exactly one of"),
            ("wait,,Done,signal=", "wait requires exactly one of"),
            ("wait,,Done,signal=UsrOrderReady;timer=5", "wait requires exactly one of"),
            ("throw,,Done,signal=", "throw requires signal=<Message>"),
        ):
            source.write_text(f"UsrOrderWait_Process,Wait for order,[S65-T03] Wait\n"
                              f"Start,start,,Step\nStep,{row}\nDone,finish\n", encoding="utf-8")
            try:
                apply_file(pkg, source, dry_run=False, env=None)
            except ValueError as exc:
                assert "row 3 'Step'" in str(exc) and message in str(exc), str(exc)
            else:
                raise AssertionError(f"expected a stop for {row}")
            assert _package_bytes(pkg) == before


PILOT_FLAT = """UsrDslPilot3_Process,Contract approval,[S65-T01] contract approval pilot
Start,signal,Contract created,ReadContract,entity=UsrDslPilotContract;on=added;filter=UsrAmount > 1000 and UsrState = Draft
ReadContract,read,Read the contract,Decide,entity=UsrDslPilotContract;filter=Id = {Element:Start.Parameter:RecordId} and UsrAmount > 1000 and UsrState = Draft
Decide,if,Amount above 10 000?,Approve?{Element:ReadContract.Parameter:ResultEntity.EntityColumn:UsrAmount} > 10000 | AutoApprove
Approve,task,Approve the contract,ReadItems,task=performTask;OwnerId={Element:ReadContract.Parameter:ResultEntity.EntityColumn:UsrOwner};Recommendation=Big contract: check the account;Account={Element:ReadContract.Parameter:ResultEntity.EntityColumn:UsrAccount}
AutoApprove,modify,Approve automatically,ReadItems,entity=UsrDslPilotContract;filter=Id = {Element:Start.Parameter:RecordId};UsrState=5d2a1c3e-0000-4000-8000-000000000002
ReadItems,read,Read the line items,Recalc,entity=UsrDslPilotItem;filter=UsrContract = {Element:Start.Parameter:RecordId};collection=
Recalc,foreach,Recalculate each item,Done,collection={Element:ReadItems.Parameter:ResultCompositeObjectList};calls=UsrDslPilotItem_Process;ItemId={Element:ReadItems.Parameter:ResultCompositeObjectList.Parameter:Id};Name={Element:ReadItems.Parameter:ResultCompositeObjectList.Parameter:UsrName};Qty={Element:ReadItems.Parameter:ResultCompositeObjectList.Parameter:UsrQty};Price={Element:ReadItems.Parameter:ResultCompositeObjectList.Parameter:UsrPrice}
Done,end
"""


def _pilot_package(root: Path) -> Path:
    from creatio_schemas import EntitySchema
    from creatio_schemas.process.apply import apply_file

    pkg = root / "UsrPkg"
    shutil.copytree(FIXTURES, pkg)
    EntitySchema.create(pkg, "UsrDslPilotState", "Contract state").save()
    binding = pkg / "Data" / "UsrDslPilotState"
    binding.mkdir(parents=True)
    (binding / "descriptor.json").write_text(json.dumps({"Descriptor": {"Schema": {"Name": "UsrDslPilotState"}, "Columns": []}}), encoding="utf-8")
    rows = [{"Row": [{"ColumnName": "Id", "Value": f"5d2a1c3e-0000-4000-8000-00000000000{n}"}, {"ColumnName": "Name", "Value": name}]}
            for n, name in ((1, "Draft"), (2, "Approved"))]
    (binding / "data.json").write_text(json.dumps({"PackageData": rows}), encoding="utf-8")
    contract = EntitySchema.create(pkg, "UsrDslPilotContract", "Pilot contract")
    contract.add_column("UsrAmount", "Integer")
    for name, ref in (("UsrOwner", "Contact"), ("UsrAccount", "Account"), ("UsrState", "UsrDslPilotState")):
        contract.add_column(name, "Lookup", ref=ref)
    contract.save()
    item = EntitySchema.create(pkg, "UsrDslPilotItem", "Pilot contract item")
    item.add_column("UsrContract", "Lookup", ref="UsrDslPilotContract")
    item.add_column("UsrName", "ShortText")
    item.add_column("UsrQty", "Integer")
    item.add_column("UsrPrice", "Integer")
    item.save()
    child = root / "UsrDslPilotItem_Process.toon"
    child.write_text("UsrDslPilotItem_Process,Recalculate an item,[S65-T01] one line item\n"
                     "param,ItemId,Guid,In\nparam,Name,ShortText,In\nparam,Qty,Integer,In\nparam,Price,Integer,In\n"
                     "Start,start,Start,Done\nDone,end\n", encoding="utf-8")
    apply_file(pkg, child, dry_run=False, env=None)
    return pkg


def test_apply_nested_parameters_equal_the_flat_rows_of_the_same_process():
    from creatio_schemas.process.apply import apply_file

    nested = HERE / "fixtures" / "UsrDslPilot3_Process.process.toon"
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        pkg = _pilot_package(root)
        flat = root / "UsrDslPilot3_Process.process.toon"
        flat.write_text(PILOT_FLAT, encoding="utf-8")
        apply_file(pkg, flat, dry_run=False, env=None)
        proc = ProcessSchema(pkg, "UsrDslPilot3_Process")
        assert [el["A2"] for el in proc.nodes()] == ["Start", "ReadContract", "Decide", "Approve", "AutoApprove",
                                                      "ReadItems", "Recalc", "Done"]
        assert len(proc.flows()) == 8 and proc.validate() == []
        before = _package_bytes(pkg)
        lines = apply_file(pkg, nested, dry_run=False, env=None)  # the nested file over the flat one changes nothing
        assert all(line.startswith("= ") for line in lines), lines
        assert _package_bytes(pkg) == before


def test_apply_nested_parameters_stop_on_a_wrong_shape():
    from creatio_schemas.process.apply import apply_file

    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        pkg = _apply_package(root)
        before = _package_bytes(pkg)
        source = root / "UsrNested_Process.toon"
        for rows, message in (
            ("Read,read,Read,Done,entity=UsrContract\n  entity,UsrContract\n", "element Read: parameters twice"),
            ("Read,read,Read,Done\n  entity,UsrContract\n  filter\n    UsrAmount\n", "filter rows are Column,Op,Value"),
            ("Read,read,Read,Done\n  entity,UsrContract\n  filter\n", "filter: a table needs rows"),
            ("Read,read,Read,Done\n  entity,UsrContract\n    UsrAmount,>,1\n", "rows under 'entity'"),
            ("Read,read,Read,Done\n  entity,UsrContract\n  entity,UsrContract\n", "repeated parameter 'entity'"),
        ):
            source.write_text(f"UsrNested_Process,Nested,[S65-T02] nested\nStart,start,,Read\n{rows}Done,end\n", encoding="utf-8")
            try:
                apply_file(pkg, source, dry_run=False, env=None)
            except ValueError as exc:
                assert "row 3 'Read'" in str(exc) and message in str(exc), str(exc)
            else:
                raise AssertionError(f"expected a stop for {rows!r}")
            assert _package_bytes(pkg) == before


def test_apply_collects_every_column_stop_with_the_nearest_names_and_no_resolve_notes_them():
    from creatio_schemas.process.apply import apply_file

    bad = ("UsrCols_Process,Cols,[S65-T04] columns\nparam,Region,Text,Variable,\n"
           "Start,signal,Start,ReadOrder,entity=UsrOrder;on=modified;columns=UsrTotl\n"
           "ReadOrder,read,Read,AddOrder,entity=UsrOrder;filter=UsrNumbr = A\n"
           "AddOrder,add,Add,Done,entity=UsrOrder;UsrTotl=1;UsrStat=Open\nDone,end\n")
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        pkg = _ledger_package(root)
        before = _package_bytes(pkg)
        source = root / "UsrCols_Process.toon"
        source.write_text(bad, encoding="utf-8")
        try:
            apply_file(pkg, source, dry_run=True, env=None)
        except ValueError as exc:
            lines = str(exc).split("\nstop: ")
        else:
            raise AssertionError("expected stops")
        assert lines == ["row 3 'Start': UsrOrder has no column UsrTotl: did you mean UsrTotal",
                         "row 4 'ReadOrder': UsrOrder has no column UsrNumbr: did you mean UsrNumber",
                         "row 5 'AddOrder': UsrOrder has no column UsrTotl: did you mean UsrTotal",
                         "UsrOrder has no column UsrStat: did you mean UsrState, UsrTotal"], lines
        done = apply_file(pkg, source, dry_run=True, env=None, no_resolve=True)
        assert sum(line.startswith("note columns not checked") for line in done) == 3, done
        assert _package_bytes(pkg) == before
        good = bad.replace("UsrTotl", "UsrTotal").replace("UsrNumbr", "UsrNumber").replace("UsrStat=", "UsrState=")
        source.write_text(good, encoding="utf-8")
        assert not any(line.startswith("note") for line in apply_file(pkg, source, dry_run=True, env=None))


def test_apply_values_take_a_lookup_row_by_name_and_stop_on_a_name_with_no_row():
    from creatio_schemas.process.apply import apply_file

    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        pkg = _ledger_package(root)
        source = root / "UsrNames_Process.toon"
        source.write_text("UsrNames_Process,Names,[S65-T04] names\nStart,start,Start,ByName\n"
                          "ByName,add,Add,ById,entity=UsrOrder;UsrState=Paid\n"
                          f"ById,add,Add,Done,entity=UsrOrder;UsrState={STATE_ROWS['Paid']}\nDone,end\n", encoding="utf-8")
        apply_file(pkg, source, dry_run=False, env=None)
        p = ProcessSchema(pkg, "UsrNames_Process")
        assert p.record_values(p.element("ByName")) == p.record_values(p.element("ById")) == [("UsrState", STATE_ROWS["Paid"])]
        source.write_text(source.read_text(encoding="utf-8").replace("UsrState=Paid", "UsrState=Nope", 1), encoding="utf-8")
        try:
            apply_file(pkg, source, dry_run=True, env=None)
        except ValueError as exc:
            assert "row 3 'ByName'" in str(exc) and "no row 'Nope' in the data bindings of UsrOrderState" in str(exc), str(exc)
        else:
            raise AssertionError("expected a stop")


def test_apply_signal_filter_takes_a_lookup_row_by_name_a_guid_as_is_and_stops_on_an_unknown_name():
    from creatio_schemas.process.apply import apply_file

    def start_filter(pkg: Path, name: str) -> str:
        return ProcessSchema(pkg, name).element("Start")["DZ13"]

    def source_of(value: str) -> str:
        return (f"UsrSigName_Process,Sig,[S65-T08] signal\nStart,signal,Start,Done,entity=UsrOrder;on=added;filter=UsrState = {value}\n"
                "Done,end\n")

    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        pkg = _ledger_package(root)
        source = root / "UsrSigName_Process.toon"
        source.write_text(source_of("Paid"), encoding="utf-8")
        apply_file(pkg, source, dry_run=False, env=None)
        by_name = start_filter(pkg, "UsrSigName_Process")
        assert STATE_ROWS["Paid"] in by_name
        source.write_text(source_of(STATE_ROWS["Paid"]), encoding="utf-8")
        apply_file(pkg, source, dry_run=False, env=None)
        assert _same_filter(start_filter(pkg, "UsrSigName_Process"), by_name)
        source.write_text(source_of("Nope"), encoding="utf-8")
        try:
            apply_file(pkg, source, dry_run=True, env=None)
        except ValueError as exc:
            assert "row 2 'Start'" in str(exc) and "no row 'Nope' in the data bindings of UsrOrderState" in str(exc), str(exc)
        else:
            raise AssertionError("expected a stop")
        done = apply_file(pkg, source, dry_run=True, env=None, no_resolve=True)
        assert any(line.startswith("note lookup names") for line in done), done


def test_apply_a_defect_in_the_called_file_names_that_file():
    from creatio_schemas.process.apply import apply_file

    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        pkg = _ledger_package(root)
        source = root / "UsrCallee_Process.toon"
        source.write_text("UsrCallee_Process,Callee,[S65-T04] callee\nStart,start,Start,Done\nDone,end\n", encoding="utf-8")
        apply_file(pkg, source, dry_run=False, env=None)
        (pkg / "Schemas" / "UsrCallee_Process" / "metadata.json").write_text("{", encoding="utf-8")
        source.write_text("UsrCaller_Process,Caller,[S65-T04] caller\nStart,start,Start,Sub\n"
                          "Sub,sub,Call,Done,calls=UsrCallee_Process\nDone,end\n", encoding="utf-8")
        try:
            apply_file(pkg, source, dry_run=True, env=None)
        except ValueError as exc:
            assert "row 3 'Sub': UsrCallee_Process (called by Sub):" in str(exc), str(exc)
        else:
            raise AssertionError("expected a stop")


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            print("ok", name)
