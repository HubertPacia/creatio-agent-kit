"""Checks for the environment layer:  python tests/test_env_tools.py  (a fake HTTP opener and a fake clio; no environment)."""

import base64
import contextlib
import email.message
import importlib.util
import io
import json
import sys
import tempfile
import urllib.error
import urllib.parse
from pathlib import Path
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
TOOLS = HERE.parent.parent
sys.path.insert(0, str(TOOLS))

from creatio_schemas.environment import Environment, Response, reduce_fault, split_statements, unwrap_xml_string  # noqa: E402

SECRET = "pa55-secret"
WCF_FAULT = ("<html><head><title>Request Error</title></head><body><p>The server encountered an error processing the request. "
             "The exception message is 'Object reference not set to an instance of an object &amp; more'. See server logs.</p></body></html>")


def load(name):
    spec = importlib.util.spec_from_file_location(name.replace("-", "_"), HERE.parent / f"{name}.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class FakeResponse:
    def __init__(self, status, body, cookies=()):
        self.status, self._body = status, body.encode("utf-8") if isinstance(body, str) else body
        self.headers = email.message.Message()
        for c in cookies:
            self.headers["Set-Cookie"] = c

    def read(self):
        return self._body


class FakeOpener:
    """Answers by (method, path); `routes` values are (status, body) or a callable(request) -> (status, body)."""

    LOGIN_OK = (200, json.dumps({"Code": 0, "Message": ""}))

    def __init__(self, routes=None, login=LOGIN_OK):
        self.routes = {("POST", "/ServiceModel/AuthService.svc/Login"): login, **(routes or {})}
        self.requests = []

    def open(self, req, timeout=None):
        url = urllib.parse.urlsplit(req.full_url)
        self.requests.append({"method": req.get_method(), "path": url.path, "query": url.query, "headers": dict(req.header_items()),
                              "body": json.loads(req.data) if req.data and "json" in req.get_header("Content-type", "json") else req.data})
        answer = self.routes.get((req.get_method(), url.path), (404, "<html><title>Not Found</title></html>"))
        status, body = answer(req) if callable(answer) else answer
        cookies = ("BPMCSRF=csrf123; path=/", ".ASPXAUTH=auth456; path=/; HttpOnly") if url.path.endswith("AuthService.svc/Login") else ()
        if status >= 400:
            raise urllib.error.HTTPError(req.full_url, status, "error", FakeResponse(status, "", cookies).headers, io.BytesIO(body.encode("utf-8")))
        return FakeResponse(status, body, cookies)


def env(routes=None, **kw):
    opener = FakeOpener(routes, **{k: kw.pop(k) for k in ("login",) if k in kw})
    return Environment("https://site.example/", "Supervisor", SECRET, opener=opener, **kw), opener


def raises(fn, kind, text=""):
    try:
        fn()
    except kind as e:
        assert text in str(e), (text, str(e))
        return str(e)
    raise AssertionError(f"expected {kind.__name__}")


class FakeClio:
    """`clio_run`: records the args; writes `rows[i]` to the -d file of call i; `output` is clio's text."""

    def __init__(self, rows=(), output="Done"):
        self.rows, self.output, self.calls, self.scripts = list(rows), output, [], []

    def __call__(self, args):
        self.calls.append(args)
        if "-f" in args:
            self.scripts.append(Path(args[args.index("-f") + 1]).read_text(encoding="utf-8"))
        if "-d" in args and self.rows:
            rows = self.rows.pop(0)
            if rows is not None:
                Path(args[args.index("-d") + 1]).write_text(json.dumps(rows), encoding="utf-8")
        return 0, self.output


def test_odata_filter_writes_a_lookup_as_a_path():
    guid = "0c48c818-08f0-4f70-9b58-be512227f3bf"
    from creatio_schemas.environment import odata_filter
    assert odata_filter(f"UsrContact={guid}") == f"UsrContact/Id eq {guid}"
    assert odata_filter(f"UsrContact eq {guid} and UsrName eq 'x {guid}'") == f"UsrContact/Id eq {guid} and UsrName eq 'x {guid}'"  # a quoted GUID stays
    for kept in (f"Id eq {guid}", f"UsrOwnerId eq {guid}", f"UsrContact/Id eq {guid}", "UsrAmount eq 5", "UsrName eq 'A'"):
        assert odata_filter(kept) == kept, kept
    e, opener = env({("GET", "/0/odata/UsrOrder"): (200, json.dumps({"value": []}))})
    e.odata("UsrOrder", select=["Id", "UsrContactId"], filter=f"UsrContact={guid}")  # $select names the lookup <Column>Id, $filter the path
    q = urllib.parse.parse_qs(opener.requests[-1]["query"])
    assert q["$filter"] == [f"UsrContact/Id eq {guid}"] and q["$select"] == ["Id,UsrContactId"], q


def test_login_once_and_csrf_echo():
    e, opener = env({("GET", "/0/odata/Contact"): (200, json.dumps({"value": [{"Id": "1"}]}))})
    assert e.odata("Contact") == [{"Id": "1"}] and e.odata("Contact") == [{"Id": "1"}]
    paths = [r["path"] for r in opener.requests]
    assert paths == ["/ServiceModel/AuthService.svc/Login", "/0/odata/Contact", "/0/odata/Contact"], paths  # login once
    assert opener.requests[0]["body"] == {"UserName": "Supervisor", "UserPassword": SECRET}
    h = opener.requests[1]["headers"]
    assert h["Bpmcsrf"] == "csrf123" and h["Forceusesession"] == "true" and "BPMCSRF=csrf123" in h["Cookie"] and ".ASPXAUTH=auth456" in h["Cookie"]
    assert SECRET not in repr(e)


def test_login_refused_hides_the_password():
    e, _ = env(login=(200, json.dumps({"Code": 1, "Message": "Invalid user name or password"})))
    msg = raises(lambda: e.get("odata/Contact"), RuntimeError, "Invalid user name or password")
    assert SECRET not in msg
    e, _ = env(login=(500, WCF_FAULT))
    msg = raises(e.login, RuntimeError, "500: Object reference")
    assert SECRET not in msg


def test_odata_crud_and_paths():
    def insert(req):
        return 201, json.dumps({"Id": "new-id", **json.loads(req.data)})
    e, opener = env({("GET", "/0/odata/Contact"): (200, json.dumps({"value": [{"Name": "A"}]})),
                     ("POST", "/0/odata/Contact"): insert,
                     ("PATCH", "/0/odata/Contact(new-id)"): (204, ""),
                     ("DELETE", "/0/odata/Contact(new-id)"): (204, "")})
    assert e.odata("Contact", select=["Id", "Name"], filter="Name eq 'A b'", top=2, orderby="Name") == [{"Name": "A"}]
    q = urllib.parse.parse_qs(opener.requests[-1]["query"])
    assert q == {"$select": ["Id,Name"], "$filter": ["Name eq 'A b'"], "$top": ["2"], "$orderby": ["Name"]}, q
    e.odata("Contact", ["Id", "AccountId"], top=500, orderby="Id", skip=500, expand="Account($select=Name)")
    q = urllib.parse.parse_qs(opener.requests[-1]["query"])
    assert q["$skip"] == ["500"] and q["$expand"] == ["Account($select=Name)"], q
    assert e.odata_insert("Contact", {"Name": "B"}) == "new-id" and opener.requests[-1]["body"] == {"Name": "B"}
    e.odata_update("Contact", "new-id", {"Name": "C"})
    assert opener.requests[-1]["method"] == "PATCH" and opener.requests[-1]["body"] == {"Name": "C"}
    e.odata_delete("Contact", "new-id")
    raises(lambda: e.odata_update("Contact", "missing", {}), RuntimeError, "update Contact(missing): 404: Not Found")
    # the application paths: 0/ added on Framework, dropped on .NET Core; other paths as given
    core = Environment("https://core.example", "u", "p", net_core=True)
    assert [e._path(p) for p in ("odata/X", "0/rest/S/M", "ServiceModel/A.svc/B", "/Shell/#Section")] == \
        ["0/odata/X", "0/rest/S/M", "0/ServiceModel/A.svc/B", "Shell/#Section"]
    assert [core._path(p) for p in ("odata/X", "0/rest/S/M", "0/Nui/ViewModule.aspx")] == ["odata/X", "rest/S/M", "0/Nui/ViewModule.aspx"]
    raises(lambda: Environment("", "u", "p"), ValueError, "url")


def test_fault_reduction_and_response():
    assert reduce_fault(WCF_FAULT) == "Object reference not set to an instance of an object & more"
    assert reduce_fault(json.dumps({"Message": "Bad thing"})) == "Bad thing"
    assert reduce_fault(json.dumps({"ExceptionMessage": "Inner"})) == "Inner"
    assert reduce_fault(json.dumps({"success": False, "errorInfo": {"message": "Process not found"}})) == "Process not found"
    assert reduce_fault("<html><title>Service Unavailable</title></html>") == "Service Unavailable"
    assert reduce_fault("<html><body><h1>Oops</h1>\n<p>more</p></body></html>") == "Oops"  # the first line of text
    assert reduce_fault("") == ""
    r = Response(500, WCF_FAULT)
    assert not r.ok and r.error.startswith("500: Object reference") and r.json() is None
    assert Response(400, "").error == "400: no body" and Response(204, "").json() is None
    wrapped = '<string xmlns="http://schemas.microsoft.com/2003/10/Serialization/">{&quot;a&quot;: 1}</string>'
    assert unwrap_xml_string(wrapped) == '{"a": 1}' and Response(200, wrapped).json() == {"a": 1} and Response(200, "plain").json() is None
    e, _ = env({("POST", "/0/rest/UsrSvc/Do"): (500, WCF_FAULT)})
    r = e.call_service("rest/UsrSvc/Do", {"x": 1})  # non-2xx never raises by itself
    assert r.status == 500 and "Object reference" in r.error
    e, _ = env()
    e._opener.open = lambda req, timeout=None: (_ for _ in ()).throw(urllib.error.URLError("no route"))
    e._logged_in = True
    raises(lambda: e.get("odata/X"), RuntimeError, "no route")


def test_run_process():
    def engine(req):
        body = json.loads(req.data)
        if body["schemaName"] == "UsrMissing":
            return 200, json.dumps({"success": False, "processId": "", "errorInfo": {"message": "Schema not found"}})
        return 200, json.dumps({"success": True, "processId": "p-1", "resultParameterValues": {"Total": 42}})
    e, opener = env({("POST", "/0/ServiceModel/ProcessEngineService.svc/RunProcess"): engine})
    run = e.run_process("UsrOrder_Process", {"OrderId": "o-1", "Qty": 3}, ["Total"])
    assert opener.requests[-1]["body"] == {"schemaName": "UsrOrder_Process", "parameterValues": [{"name": "OrderId", "value": "o-1"},
                                           {"name": "Qty", "value": 3}], "resultParameterNames": ["Total"]}
    assert run == {"process": "UsrOrder_Process", "processId": "p-1", "success": True, "error": None, "results": {"Total": 42}}
    failed = e.run_process("UsrMissing")
    assert failed["success"] is False and failed["error"] == "Schema not found"
    e, _ = env({("POST", "/0/ServiceModel/ProcessEngineService.svc/RunProcess"): (200, "not json")})
    raises(lambda: e.run_process("UsrX"), RuntimeError, "not JSON")
    refusal = "You cannot run this process manually because it only contains automatic start events"  # S49-T02: 8.3.2's answer to a timer start
    e, _ = env({("POST", "/0/ServiceModel/ProcessEngineService.svc/RunProcess"): (200, json.dumps({"success": False, "errorInfo": {"message": refusal}}))})
    assert e.run_process("UsrTimer_Process")["error"].splitlines() == [refusal, "the process starts by timer: process_timers / fire_timer move its next fire to now + N s"]


def test_sql_rows_keep_a_raw_newline_inside_a_value():
    class RawClio(FakeClio):  # clio writes a multi-line value (an error text) with the newline raw; json's strict mode refuses it
        def __call__(self, args):
            self.calls.append(args)
            Path(args[args.index("-d") + 1]).write_text('[{"ErrorDescription": "line one\nline two"}]', encoding="utf-8")
            return 0, "Done"
    e = Environment("https://s", "u", "p", clio_name="dev", clio_run=RawClio())
    assert e.sql("select 1")[0]["ErrorDescription"] == "line one\nline two"


def test_sql_splitting_and_rows():
    assert split_statements("select 1;\nselect ';' as x ;  \r\n-- a comment only\n;\nupdate t set a = 1") == ["select 1", "select ';' as x", "update t set a = 1"]
    clio = FakeClio(rows=[[{"Name": "A"}], [{"Name": "B"}, {"Name": "C"}]])
    e = Environment("https://s", "u", "p", clio_name="dev", clio_run=clio)
    assert e.sql('select "Name" from "SysPackage" where "Name" = \'A\';\nselect 2') == [{"Name": "A"}, {"Name": "B"}, {"Name": "C"}]
    assert clio.scripts == ['select "Name" from "SysPackage" where "Name" = \'A\'', "select 2"]  # the file form: quotes intact, one statement per call
    assert all(c[:3] == ["execute-sql-script", "-e", "dev"] and "-v" in c and c[c.index("-v") + 1] == "json" for c in clio.calls)
    assert Environment("https://s", "u", "p", clio_name="dev", clio_run=FakeClio(rows=[None])).sql("update t set a=1") == []  # no result file
    bad = FakeClio(output="[ERR] - column \"Nme\" does not exist\nDone")
    raises(lambda: Environment("https://s", "u", "p", clio_name="dev", clio_run=bad).sql("select Nme"), RuntimeError, 'column "Nme" does not exist')
    counts = []  # one entry per statement: an update's affected count (clio writes a bare number), None for a select
    mixed = Environment("https://s", "u", "p", clio_name="dev", clio_run=FakeClio(rows=[3, [{"a": 1}]]))
    assert mixed.sql("update t set a=1;\nselect a from t", counts=counts) == [{"a": 1}] and counts == [3, None]
    e = Environment("https://s", "u", "p", clio_name="dev", clio_run=FakeClio())
    e.sql_exec('update "SysSchema" set "IsChanged"=false')
    raises(lambda: Environment("https://s", "u", "p", clio_name="dev", clio_run=bad).sql_exec("x"), RuntimeError, "[ERR]")
    raises(lambda: Environment("https://s", "u", "p").sql("select 1"), ValueError, "clio name")


def test_site_sql_timeout_message():
    import subprocess

    expected = "site SQL timed out after 600 s (the site may be starting: wait and retry)"
    for output in ("[ERR] - connection TIMED OUT", "[ERR] - Timeout expired"):
        e, _ = env({}, clio_name="dev", clio_run=FakeClio(output=output))
        assert raises(lambda: e.sql("select 1"), RuntimeError, expected) == expected
        assert raises(lambda: e.sql_exec("select 1"), RuntimeError, expected) == expected
    e, _ = env({}, clio_name="dev")
    with patch("creatio_schemas.environment.subprocess.run", side_effect=subprocess.TimeoutExpired("clio", 600)):
        assert raises(lambda: e.sql("select 1"), RuntimeError, expected) == expected


def settings_file(tmp: Path) -> Path:
    path = tmp / "appsettings.json"
    path.write_text(json.dumps({"Environments": {"dev": {"Uri": "https://dev.example", "Login": "Supervisor", "Password": SECRET, "IsNetCore": True}}}),
                    encoding="utf-8")
    return path


def test_from_clio_and_from_project():
    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        s = settings_file(tmp)
        e = Environment.from_clio("dev", settings=s)
        assert (e.url, e.login_name, e.net_core, e.clio_name) == ("https://dev.example/", "Supervisor", True, "dev")
        raises(lambda: Environment.from_clio("prod", settings=s), KeyError, "it has dev")
        raises(lambda: Environment.from_clio("dev", settings=tmp / "none.json"), FileNotFoundError)
        project = tmp / "project.json"
        project.write_text(json.dumps({"environment": {"clioName": "dev", "url": "https://p.example", "login": "U", "password": "x"}}), encoding="utf-8")
        p = Environment.from_project(project, settings=s)
        assert (p.url, p.net_core, p.clio_name) == ("https://p.example/", True, "dev")  # IsNetCore taken from clio when project.json omits it
        project.write_text(json.dumps({"environment": {"clioName": "other", "url": "https://p.example", "isNetCore": False}}), encoding="utf-8")
        assert Environment.from_project(project, settings=s).net_core is False
        project.write_text(json.dumps({"environment": {"clioName": "other", "url": "https://p.example"}}), encoding="utf-8")
        assert Environment.from_project(project, settings=s).net_core is False  # unknown to clio: Framework


def run_cli(name, argv, **env_kw):
    out = io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
        code = load(name).main(argv, **env_kw)
    return code, out.getvalue()


def test_sql_cli():
    with tempfile.TemporaryDirectory() as tmp:
        s = settings_file(Path(tmp))
        code, out = run_cli("sql", ["-e", "dev", "--write", "select 1;\nupdate t set a=1"], settings=s, clio_run=FakeClio(rows=[[{"A": "Ж", "B": None}], 4]))
        assert code == 0 and '"A": "Ж"' in out and "affected: 4" in out and "-- statement 2: update t set a=1" in out, out
        code, out = run_cli("sql", ["-e", "dev", "update t set a=1"], settings=s, clio_run=FakeClio())
        assert code == 2 and "needs --write" in out, out
        q = Path(tmp) / "q.sql"
        q.write_text("select 1", encoding="utf-8")
        code, out = run_cli("sql", ["-e", "dev", "--file", str(q), "--csv"], settings=s, clio_run=FakeClio(rows=[[{"A": 1, "B": None}, {"A": 2, "C": "x"}]]))
        assert code == 0 and out == "A,B,C\n1,,\n2,,x\n", repr(out)
        code, out = run_cli("sql", ["-e", "dev", "select x"], settings=s, clio_run=FakeClio(output="[ERR] - bad"))
        assert code == 1 and "[ERR] - bad" in out
        assert run_cli("sql", ["select 1"], settings=s)[0] == 2 and run_cli("sql", ["-e", "dev"], settings=s)[0] == 2


def test_call_get_of_a_served_file_sends_accept_any_and_names_a_406():
    """S48-T05: GET conf/content/... goes through fetch: `Accept: */*`, `0/` on .NET Framework; a 406 names the header."""
    with tempfile.TemporaryDirectory() as tmp:
        s = settings_file(Path(tmp))
        json.dump({"Environments": {"dev": {"Uri": "https://dev.example", "Login": "u", "Password": SECRET, "IsNetCore": False}}}, s.open("w"))
        opener = FakeOpener({("GET", "/0/conf/content/UsrP.js"): (200, "define(1)"), ("GET", "/0/conf/content/UsrNo.js"): (406, "")})
        code, out = run_cli("call", ["-e", "dev", "GET", "conf/content/UsrP.js"], settings=s, opener=opener)
        assert code == 0 and "status: 200" in out and "define(1)" in out, out
        assert opener.requests[-1]["headers"]["Accept"] == "*/*", opener.requests[-1]
        code, out = run_cli("call", ["-e", "dev", "GET", "conf/content/UsrNo.js"], settings=s, opener=opener)
        assert code == 1 and "status: 406" in out and "Accept" in out, out


def test_call_and_proc_run_cli():
    with tempfile.TemporaryDirectory() as tmp:
        s = settings_file(Path(tmp))
        opener = FakeOpener({("POST", "/rest/UsrSvc/Do"): (200, json.dumps({"total": 3})),
                             ("POST", "/rest/UsrSvc/Fail"): (500, WCF_FAULT),
                             ("GET", "/odata/Contact"): lambda req: (200, json.dumps({"q": urllib.parse.urlsplit(req.full_url).query})),
                             ("POST", "/ServiceModel/ProcessEngineService.svc/RunProcess"): lambda req: (200, json.dumps(
                                 {"success": json.loads(req.data)["schemaName"] != "UsrBad", "processId": "p", "errorInfo": {"message": "boom"},
                                  "resultParameterValues": {"Total": json.loads(req.data)["parameterValues"][0]["value"]}}))})
        code, out = run_cli("call", ["-e", "dev", "POST", "0/rest/UsrSvc/Do", '{"id": 1}'], settings=s, opener=opener)  # .NET Core: 0/ dropped
        assert code == 0 and "status: 200" in out and '"total": 3' in out and opener.requests[-1]["body"] == {"id": 1}, out
        code, out = run_cli("call", ["-e", "dev", "POST", "rest/UsrSvc/Fail"], settings=s, opener=opener)
        assert code == 1 and "error: 500: Object reference" in out
        code, out = run_cli("call", ["-e", "dev", "get", "odata/Contact?$top=1"], settings=s, opener=opener)
        assert code == 0 and "%24top=1" in out, out
        assert run_cli("call", ["-e", "dev", "POST", "rest/X", "{bad json"], settings=s, opener=opener)[0] == 2
        done = [[{"Id": "p", "Name": "Order", "Status": "Completed", "ErrorDescription": None, "StartDate": "2026-11-11T08:00:00",
                  "CompleteDate": "2026-11-11T08:00:02", "Process": "UsrOrder_Process"}]]
        clio = FakeClio(rows=done)
        code, out = run_cli("proc-run", ["-e", "dev", "UsrOrder_Process", "Qty=3", "--result", "Total"], settings=s, opener=opener, clio_run=clio)
        assert code == 0 and "UsrOrder_Process: ok" in out and "Total = 3" in out, out  # 3 sent as a number
        assert out.splitlines()[1].endswith(" run-process succeeded via direct UsrOrder_Process; processId p"), out  # S64-T02
        assert "log: not read - 'p' is not an Id (a guid)" in out and clio.calls == [], out  # a non-guid id never reaches SQL
        pid = "aaaaaaaa-0000-0000-0000-000000000002"
        done[0][0]["Id"] = pid
        engine = FakeOpener({("POST", "/ServiceModel/ProcessEngineService.svc/RunProcess"): (200, json.dumps({"success": True, "processId": pid}))})
        code, out = run_cli("proc-run", ["-e", "dev", "UsrOrder_Process"], settings=s, opener=engine, clio_run=FakeClio(rows=done))
        assert code == 0 and "log: Completed (completed)  started 2026-11-11 08:00:00 UTC" in out and "ended 2026-11-11 08:00:02 UTC" in out, out
        code, out = run_cli("proc-run", ["-e", "dev", "UsrBad", "Name=abc"], settings=s, opener=opener, clio_run=FakeClio(rows=done))
        assert code == 1 and "FAILED boom" in out and " run-process failed via direct UsrBad; effect unknown" in out, out
        assert run_cli("proc-run", ["-e", "dev", "UsrX", "novalue"], settings=s, opener=opener)[0] == 2


def test_unit_runner():
    unit = load("unit")
    xml = '<string xmlns="x">' + json.dumps({"Tests": [{"Name": "T1", "Success": True}, {"Name": "T2", "Success": False, "Message": "expected 3"}]}).replace('"', "&quot;") + "</string>"
    assert unit.rows_of(xml) == [{"name": "T1", "passed": True, "message": ""}, {"name": "T2", "passed": False, "message": "expected 3"}]
    assert unit.rows_of([{"test": "A", "status": "Passed"}, {"test": "B", "outcome": "Failed", "error": "x"}, {"Name": "C", "passed": "true"}]) == [
        {"name": "A", "passed": True, "message": ""}, {"name": "B", "passed": False, "message": "x"}, {"name": "C", "passed": True, "message": ""}]
    assert unit.rows_of({"count": 0}) is None and unit.rows_of("not json") is None and unit.rows_of([{"x": 1}])[0] == {"name": "?", "passed": False, "message": ""}
    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        s = settings_file(tmp)
        project = tmp / "project.json"
        project.write_text(json.dumps({"environment": {"clioName": "dev", "url": "https://p.example", "login": "U", "password": "x"},
                                       "tests": {"runner": "UsrRunTests_Process", "categoryParameter": "Category"}}), encoding="utf-8")
        opener = FakeOpener({("POST", "/ServiceModel/ProcessEngineService.svc/RunProcess"): (200, json.dumps(
                                 {"success": True, "processId": "p", "resultParameterValues": {"Result": xml, "UsrResult": xml}})),
                             ("POST", "/rest/UsrTests/Run"): (200, json.dumps([{"Name": "S1", "Success": True}])),
                             ("POST", "/rest/UsrTests/Odd"): (200, json.dumps({"total": 1}))})
        evidence = tmp / "result.json"
        code, out = run_cli("unit", ["run", "--project", str(project), "--category", "UsrOrders", "--evidence", str(evidence)], settings=s, opener=opener)
        assert code == 1 and out.splitlines()[:3] == ["FAIL  T2  - expected 3", "ok    T1", "1 passed, 1 failed"], out  # failures first
        assert opener.requests[-1]["body"]["parameterValues"] == [{"name": "Category", "value": "UsrOrders"}]
        assert json.loads(evidence.read_text(encoding="utf-8")) == xml  # the whole answer
        config = json.loads(project.read_text(encoding="utf-8"))
        config["tests"]["resultParameter"] = "UsrConfiguredResult"
        project.write_text(json.dumps(config), encoding="utf-8")
        code, out = run_cli("unit", ["run", "-e", "dev", "--project", str(project), "--category", "UsrOrders",
                                     "--result", "UsrResult"], settings=s, opener=opener)
        assert code == 1 and "1 passed, 1 failed" in out, out
        assert opener.requests[-1]["body"]["resultParameterNames"] == ["UsrResult"]
        code, out = run_cli("unit", ["run", "-e", "dev", "--runner", "rest/UsrTests/Run", "--class", "UsrOrderTest"], settings=s, opener=opener)
        assert code == 0 and "1 passed, 0 failed" in out and opener.requests[-1]["body"] == {"Class": "UsrOrderTest"}, out
        code, out = run_cli("unit", ["run", "-e", "dev", "--runner", "rest/UsrTests/Odd", "--category", "X"], settings=s, opener=opener)
        assert code == 2 and "no list of tests" in out
        code, out = run_cli("unit", ["run", "-e", "dev", "--category", "X"], settings=s, opener=opener)
        assert code == 2 and "no in-Creatio test runner configured" in out
        code, out = run_cli("unit", ["run", "-e", "dev", "--runner", "rest/UsrTests/Missing", "--category", "X"], settings=s, opener=opener)
        assert code == 2 and "404" in out


def test_api_listing():
    api = load("api")
    output = ("TYPE\tTerrasoft.Core.DB.Select\tTerrasoft.Core.dll\tTerrasoft.Core.DB.Query\r\n"
              "M\tmethod\tColumn\tSelect (String sourceColumnAlias)\r\nM\tctor\tSelect\tUserConnection userConnection\r\n"
              "M\tproperty\tColumns\tQueryColumnExpressionCollection\r\nM\tmethod\tColumn\tSelect (IQueryColumnExpressionConvertible expression)\r\nnoise\n")
    lines, types = api.format_members(output)
    assert types == 1 and lines == ["Terrasoft.Core.DB.Select  (Terrasoft.Core.dll; base Terrasoft.Core.DB.Query)",
                                    "  ctor     Select(UserConnection userConnection)",
                                    "  method   Column  Select (IQueryColumnExpressionConvertible expression)",
                                    "  method   Column  Select (String sourceColumnAlias)",
                                    "  property Columns  QueryColumnExpressionCollection"], lines
    seen = {}

    def runner(bin_dir, type_name, member):
        seen.update(bin=bin_dir, type=type_name, member=member)
        return output if type_name == "Select" else ""
    out = io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
        assert api.main(["Select", "Col", "--bin", str(HERE)], runner=runner) == 0
        assert api.main(["Nope", "--bin", str(HERE)], runner=runner) == 1
        assert api.main(["Select", "--bin", str(HERE / "missing")], runner=runner) == 2
    assert seen == {"bin": str(HERE), "type": "Nope", "member": ""} and "no public type 'Nope'" in out.getvalue()


def test_sqlstate_errors_odata_faults_and_spaces_in_paths():
    # some clio builds print the SQLSTATE and the message, then Done, exit 0 - no [ERR]: still an error, never "no rows"
    bad = FakeClio(output='42703: column "NoSuch" does not exist\nDone')
    raises(lambda: Environment("https://s", "u", "p", clio_name="dev", clio_run=bad).sql('select "NoSuch" from "SysSchema"'), RuntimeError, '42703: column "NoSuch" does not exist')
    raises(lambda: Environment("https://s", "u", "p", clio_name="dev", clio_run=bad).sql_exec("update x set a = 1"), RuntimeError, "42703")
    assert Environment("https://s", "u", "p", clio_name="dev", clio_run=FakeClio(rows=[[{"n": 1}]], output="Done\n")).sql("select 1") == [{"n": 1}]
    assert Environment("https://s", "u", "p", clio_name="dev", clio_run=FakeClio(rows=[5], output="Done")).sql("update x set a = 1") == []  # an update: clio writes the row count
    # an OData fault: the message chain, decoded (no \u escape cut in the middle)
    odata = json.dumps({"error": {"code": "", "message": "An error has occurred.", "innererror": {
        "message": "Column лон is not found", "type": "X", "internalexception": {"message": "deeper", "type": "Y"}}}})
    assert reduce_fault(odata) == "An error has occurred. <- Column лон is not found <- deeper"
    assert not reduce_fault("x" * 496 + "\\u04").endswith("\\u04")
    # a path with spaces, typed by hand, reaches the site percent-encoded; what is encoded already stays
    e, opener = env({("GET", "/0/odata/Contact"): (200, json.dumps({"value": []}))})
    assert e.request("GET", "odata/Contact?$filter=Name eq 'A b'&$top=1").ok
    assert opener.requests[-1]["query"] == "$filter=Name%20eq%20'A%20b'&$top=1", opener.requests[-1]["query"]
    assert e.request("GET", "odata/Contact?$filter=Name%20eq%20'A'").ok and opener.requests[-1]["query"] == "$filter=Name%20eq%20'A'"


def test_process_log_and_proc_run_exit_codes():
    pid = "aaaaaaaa-0000-0000-0000-000000000001"
    route = {("POST", "/ServiceModel/ProcessEngineService.svc/RunProcess"): (200, json.dumps({"success": True, "processId": pid}))}
    row = {"Id": pid, "Name": "Order", "Status": "Error", "ErrorDescription": "Expression expected" + chr(10) + "   at Terrasoft.Core.X()",
           "StartDate": "2026-11-11T08:00:00Z", "CompleteDate": None, "Process": "UsrOrder_Process"}
    clio = FakeClio(rows=[[row]])
    e = Environment("https://s", "u", "p", clio_name="dev", clio_run=clio)
    assert e.process_log(pid, "+03:00") == {"id": pid, "process": "UsrOrder_Process", "status": "Error", "state": "failed", "error": "Expression expected",
                                            "start": "2026-11-11 08:00:00 UTC (11:00 +03:00)", "end": "", "owner": None}
    assert f"where l.\"Id\" = '{pid}'" in clio.scripts[0] and 'left join "SysProcessStatus" st on st."Id" = l."StatusId"' in clio.scripts[0]
    assert Environment("https://s", "u", "p", clio_name="dev", clio_run=FakeClio(rows=[[]])).process_log(pid) is None
    raises(lambda: e.process_log("p'; drop table x"), ValueError, "not an Id")
    with tempfile.TemporaryDirectory() as tmp:
        s = settings_file(Path(tmp))
        code, out = run_cli("proc-run", ["-e", "dev", "UsrOrder_Process"], settings=s, opener=FakeOpener(route), clio_run=FakeClio(rows=[[row]]))
        assert code == 1 and "UsrOrder_Process: ok" in out and "log: Error (failed)" in out and "error: Expression expected" in out, out
        running = dict(row, Status="Running", ErrorDescription=None)
        code, out = run_cli("proc-run", ["-e", "dev", "UsrOrder_Process"], settings=s, opener=FakeOpener(route), clio_run=FakeClio(rows=[[running]]))
        assert code == 1 and "log: Running (running)" in out, out  # not completed: a process waiting on a signal is not done
        code, out = run_cli("proc-run", ["-e", "dev", "UsrOrder_Process"], settings=s, opener=FakeOpener(route), clio_run=FakeClio(rows=[[]]))
        assert code == 0 and f"log: no SysProcessLog row for {pid}" in out, out
        code, out = run_cli("proc-run", ["-e", "dev", "UsrOrder_Process"], settings=s, opener=FakeOpener(route), clio_run=FakeClio(output="[ERR] - denied"))
        assert code == 0 and "log: not read - sql: [ERR] - denied" in out, out
        clio = FakeClio(rows=[[row]])
        code, out = run_cli("proc-run", ["-e", "dev", "UsrOrder_Process", "--no-log"], settings=s, opener=FakeOpener(route), clio_run=clio)
        assert code == 0 and "log:" not in out and clio.calls == []


def test_unit_runner_warns_when_the_test_dll_is_older_than_the_package():
    unit = load("unit")
    stale = FakeClio(rows=[[{"changed": "2026-11-11T09:00:00", "compiled": "2026-11-11T08:00:00"}]])
    e = Environment("https://s", "u", "p", clio_name="dev", clio_run=stale)
    assert unit.stale_dll(e, "UsrTests") == "warning: the test package's dll is older than its last push (UsrTests changed 2026-11-11T09:00:00, compiled 2026-11-11T08:00:00)"
    assert "from \"SysPackage\" p where p.\"Name\" = 'UsrTests'" in stale.scripts[0] and "\"ProjectName\" like '%UsrTests%'" in stale.scripts[0]
    fresh = Environment("https://s", "u", "p", clio_name="dev", clio_run=FakeClio(rows=[[{"changed": "2026-11-11T08:00:00", "compiled": "2026-11-11T08:05:00"}]]))
    assert unit.stale_dll(fresh, "UsrTests") is None
    never = Environment("https://s", "u", "p", clio_name="dev", clio_run=FakeClio(rows=[[{"changed": "2026-11-11T08:00:00", "compiled": None}]]))
    assert "no successful compilation of UsrTests" in unit.stale_dll(never, "UsrTests")
    assert unit.stale_dll(Environment("https://s", "u", "p", clio_name="dev", clio_run=FakeClio(rows=[[]])), "UsrTests") == "warning: no package UsrTests on the site"
    # MS SQL has no boolean literal: the bit form is tried after the first statement fails
    class Bits(FakeClio):
        def __call__(self, args):
            text = Path(args[args.index("-f") + 1]).read_text(encoding="utf-8")
            if '"Result" = true' in text:
                return 0, "[ERR] - Invalid column name 'true'"
            return super().__call__(args)
    bits = Bits(rows=[[{"changed": "2026-11-11T08:00:00", "compiled": "2026-11-11T08:05:00"}]])
    assert unit.stale_dll(Environment("https://s", "u", "p", clio_name="dev", clio_run=bits), "UsrTests") is None and '"Result" = 1' in bits.scripts[-1]
    raises(lambda: unit.stale_dll(e, "Usr'Tests"), ValueError, "not a table or column name")
    with tempfile.TemporaryDirectory() as tmp:
        s = settings_file(Path(tmp))
        opener = FakeOpener({("POST", "/rest/UsrTests/Run"): (200, json.dumps([{"Name": "S1", "Success": True}]))})
        clio = FakeClio(rows=[[{"changed": "2026-11-11T09:00:00", "compiled": "2026-11-11T08:00:00"}]])
        code, out = run_cli("unit", ["run", "-e", "dev", "--runner", "rest/UsrTests/Run", "--class", "UsrOrderTest", "--package", "UsrTests"],
                            settings=s, opener=opener, clio_run=clio)
        assert code == 0 and out.splitlines() == ["ok    S1", "1 passed, 0 failed", "warning: the test package's dll is older than its last push "
                                                  "(UsrTests changed 2026-11-11T09:00:00, compiled 2026-11-11T08:00:00)"], out
        code, out = run_cli("unit", ["run", "-e", "dev", "--runner", "rest/UsrTests/Run", "--class", "X", "--package", "UsrTests"],
                            settings=s, opener=opener, clio_run=FakeClio(output="[ERR] - denied"))
        assert code == 0 and "warning: the dll age was not checked - sql: [ERR] - denied" in out, out

def test_references_to_the_layers_a_merge_removes():
    from creatio_schemas.describe.merge import references
    ids = [{"id": "11111111-0000-4000-8000-000000000001", "package": "UsrB"}, {"id": "11111111-0000-4000-8000-000000000002", "package": "UsrC"}]
    fks = [{"table": "SysEditPage", "column": "SysEntitySchemaId"}, {"table": "SysGridPage", "column": "SysEntitySchemaId"}]
    hits = [{"ref": "SysEditPage.SysEntitySchemaId", "id": ids[1]["id"], "n": "2"}, {"ref": "SysGridPage.SysEntitySchemaId", "id": ids[0]["id"], "n": "0"}]
    clio = FakeClio(rows=[ids, fks, hits])
    e = Environment("https://s", "u", "p", clio_name="dev", clio_run=clio)
    assert references(e, "Contact", ["UsrB", "UsrC"]) == ["references: SysEditPage.SysEntitySchemaId 2 rows point at UsrC's Contact"]
    assert "s.\"Name\" = 'Contact'" in clio.scripts[0] and "p.\"Name\" in ('UsrB', 'UsrC')" in clio.scripts[0]
    assert "rc.delete_rule = 'NO ACTION'" in clio.scripts[1] and "ccu.table_name = 'SysSchema'" in clio.scripts[1]
    assert clio.scripts[2].count("union all") == 1 and f"\"SysEntitySchemaId\" in ('{ids[0]['id']}', '{ids[1]['id']}')" in clio.scripts[2]
    clean = FakeClio(rows=[ids, fks, []])
    assert references(Environment("https://s", "u", "p", clio_name="dev", clio_run=clean), "Contact", ["UsrB", "UsrC"]) == []
    assert references(Environment("https://s", "u", "p", clio_name="dev", clio_run=FakeClio(rows=[[]])), "Contact", ["UsrB"]) == []  # no layer on the site


def test_binary_fetch_keeps_the_bytes():
    blob = bytes(range(256))
    e, _ = env({("GET", "/files/x.bin"): (200, blob)})
    r = e.fetch("files/x.bin", binary=True)
    assert r.ok and r.content == blob and r.text == "", r


def test_call_with_a_file_multipart_and_field():
    with tempfile.TemporaryDirectory() as tmp:
        s = settings_file(Path(tmp))
        f = Path(tmp) / "doc.pdf"
        f.write_bytes(b"%PDF\xff\x00data")
        opener = FakeOpener({("POST", "/rest/UsrSvc/Parse"): (200, json.dumps({"ok": 1}))})
        code, out = run_cli("call", ["-e", "dev", "POST", "rest/UsrSvc/Parse", "--upload", str(f)], settings=s, opener=opener)
        sent = opener.requests[-1]
        ctype = sent["headers"]["Content-type"]
        boundary = ctype.split("boundary=")[1]
        assert code == 0 and ctype.startswith("multipart/form-data") and sent["body"].startswith(f"--{boundary}\r\n".encode()), out
        assert b'name="file"; filename="doc.pdf"' in sent["body"] and b"Content-Type: application/pdf" in sent["body"], sent["body"]
        assert b"%PDF\xff\x00data\r\n--" + boundary.encode() + b"--" in sent["body"]
        code, out = run_cli("call", ["-e", "dev", "POST", "rest/UsrSvc/Parse", '{"kind": "a"}', "--upload", str(f), "--field", "content"], settings=s, opener=opener)
        body = opener.requests[-1]["body"]
        assert code == 0 and body == {"kind": "a", "content": "JVBERv8AZGF0YQ=="}, body
        assert run_cli("call", ["-e", "dev", "POST", "rest/X", "--field", "c"], settings=s, opener=opener)[0] == 2


def test_file_get_writes_the_bytes_and_prints_the_size():
    with tempfile.TemporaryDirectory() as tmp:
        s = settings_file(Path(tmp))
        out_path, pid = Path(tmp) / "got.txt", "aaaaaaaa-0000-0000-0000-000000000003"
        data = b"hello\nworld " * 20
        b64 = base64.encodebytes(data).decode()  # PostgreSQL wraps base64 at 76 characters
        clio = FakeClio(rows=[[{"Name": "note.txt", "B64": b64}]])
        code, out = run_cli("file", ["get", "UsrOrderFile", pid, "-e", "dev", "--out", str(out_path)], settings=s, clio_run=clio)
        assert code == 0 and out.strip() == f"{out_path}: {len(data)} bytes, text/plain" and out_path.read_bytes() == data, out
        assert "encode(\"Data\", 'base64')" in clio.scripts[0] and f"'{pid}'" in clio.scripts[0]
        code, out = run_cli("file", ["get", "UsrOrderFile", pid, "-e", "dev", "--out", str(out_path)], settings=s, clio_run=FakeClio(rows=[[]]))
        assert code == 1 and "no record" in out
        assert run_cli("file", ["get", "Usr;drop", pid, "-e", "dev", "--out", str(out_path)], settings=s, clio_run=FakeClio())[0] == 2


def test_site_restart_polls_until_the_site_answers():
    site = load("site")
    e, opener = env({("GET", "/0/odata/Contact"): (200, "{}")}, clio_name="ti")
    ran, clock = [], iter([0, 41, 42, 99])
    ok, line = site.restart(e, 120, clio_run=ran.append, sleep=lambda s: None, clock=lambda: next(clock))
    assert ok and line == "restarted in 41 s" and ran == [["restart-web-app", "-e", "ti"]], (line, ran)
    e2, _ = env({}, clio_name="ti")  # never answers
    ticks, beats = iter(range(0, 1000, 5)), []
    ok, line = site.restart(e2, 40, clio_run=lambda a: None, sleep=lambda s: None, clock=lambda: next(ticks), log=beats.append)
    assert not ok and line == ("not up after 40 s - the site may still be starting: "
                               "run restart --wait 600 or try the site in a minute"), line
    assert beats == ["... still starting (15 s)", "... still starting (30 s)"], beats  # S52-T06: a line every 15 s


def test_site_restart_default_wait_and_timeout_hint():
    site = load("site")
    e, _ = env({}, clio_name="dev")
    ticks = iter(range(0, 301, 3))
    out = io.StringIO()
    with patch.object(site, "open_environment", return_value=e), contextlib.redirect_stdout(out):
        assert site.main(["-e", "dev", "restart", "--transport", "clio"], sleep=lambda _: None,
                         clock=lambda: next(ticks), restart_run=lambda _: None) == 1
    assert out.getvalue().splitlines() == [
        *(f"... still starting ({n} s)" for n in range(15, 300, 15)),
        "not up after 300 s - the site may still be starting: run restart --wait 600 or try the site in a minute",
    ]


def test_site_process_off_and_on_post_the_service_and_read_the_table_back():
    site = load("site")
    sid = "11111111-2222-3333-4444-555555555555"
    for off, rows, line, good in ((True, 1, "UsrP off (SysProcessDisabled rows: 1)", True), (False, 0, "UsrP on (SysProcessDisabled rows: 0)", True),
                                  (True, 0, "UsrP off (SysProcessDisabled rows: 0)", False)):
        e, opener = env({("POST", "/0/ServiceModel/ProcessEngineService.svc/" + ("DisableProcess" if off else "EnableProcess")): (200, "{}")},
                        clio_name="ti", clio_run=FakeClio([[{"Id": sid, "Package": "UsrA"}], [{"n": rows}]]))
        ok, got = site.switch(e, "UsrP", off)
        post = [r for r in opener.requests if r["method"] == "POST" and "ProcessEngineService" in r["path"]][-1]
        assert got == line and ok == good and post["query"] == "sysSchemaId=" + sid, (got, post)
    e._clio_run = FakeClio([[{"Id": sid, "Package": "UsrA"}, {"Id": sid[::-1], "Package": "UsrB"}]])
    raises(lambda: site.switch(e, "UsrP", True), ValueError, "UsrA, UsrB")
    raises(lambda: site.switch(e, "x'; drop", True), ValueError, "letters")


def test_run_state_reads_cancel_as_cancelled_and_an_error_as_failed():
    from creatio_schemas import runs
    assert runs.state({"Status": "Canceled", "CompleteDate": "2026-11-26T10:05:00"}) == "cancelled"
    assert runs.state({"Status": "Canceled", "ErrorDescription": "boom"}) == "failed" and runs.state({"Status": "Error"}) == "failed"
    assert runs.state({"Status": "Running"}) == "running" and runs.state({"Status": "Done", "CompleteDate": "x"}) == "completed"


def test_cancel_runs_posts_cancel_execution_on_a_dev_project_and_reads_the_log_back():
    # S48-T13 (D14): stuck page tasks are cancelled by their runs; a project that is not `kind: dev` is refused before any call
    from creatio_schemas import runs
    one, two = "aaaaaaaa-0000-4000-8000-000000000001", "aaaaaaaa-0000-4000-8000-000000000002"
    route = ("POST", "/0/ServiceModel/ProcessEngineService.svc/CancelExecution")
    folder = Path(tempfile.mkdtemp())
    try:
        project = folder / "project.json"
        project.write_text(json.dumps({"environment": {"clioName": "dev", "kind": "test"}}), encoding="utf-8")
        e, opener = env({route: (200, "")}, clio_name="dev", clio_run=FakeClio())
        raises(lambda: runs.cancel_runs(e, [one], str(project), "dev"), PermissionError, "refused: dev is not a dev environment")
        assert not [r for r in opener.requests if "CancelExecution" in r["path"]]
        project.write_text(json.dumps({"environment": {"clioName": "dev", "kind": "dev"}}), encoding="utf-8")
        row = {"Name": "UsrP", "Process": "UsrP", "StartDate": "2026-11-26T10:00:00", "OwnerId": None}
        polls = [[dict(row, Id=one, Status="Running", CompleteDate=None)], [dict(row, Id=two, Status="Canceled", CompleteDate="2026-11-26T10:05:00")],
                 [dict(row, Id=one, Status="Canceled", CompleteDate="2026-11-26T10:05:01")], [dict(row, Id=two, Status="Canceled", CompleteDate="2026-11-26T10:05:00")]]
        slept = []
        e, opener = env({route: (200, "")}, clio_name="dev", clio_run=FakeClio(polls))
        logs = runs.cancel_runs(e, [one, two.upper()], str(project), "dev", sleep=slept.append)
        post = [r for r in opener.requests if "CancelExecution" in r["path"]]
        assert len(post) == 1 and post[0]["body"] == {"processDataIds": f"{one};{two}"}, post
        assert slept == [1] and [x["status"] for x in logs] == ["Canceled", "Canceled"]
        assert runs.render_cancel(logs).splitlines()[0].startswith(f"{one}  UsrP  Canceled (cancelled), ended 2026-11-26 10:05:01")
        # the command line: a run still running after --wait is exit 1
        project.write_text(json.dumps({"environment": {"clioName": "dev", "kind": "dev", "url": "https://site.example", "login": "u",
                                                       "password": "p"}}), encoding="utf-8")
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = load("proc-runs").main(["cancel", "--project", str(project), one, "--wait", "2"], opener=FakeOpener({route: (200, "")}),
                                          clio_run=FakeClio([[dict(row, Id=one, Status="Running", CompleteDate=None)]] * 2), sleep=lambda s: None)
        assert code == 1 and out.getvalue().startswith(f"{one}  UsrP  Running (running)"), (code, out.getvalue())
    finally:
        for f in folder.iterdir():
            f.unlink()
        folder.rmdir()


def test_a_pinned_clio_version_that_differs_is_one_stderr_line():
    from creatio_schemas import environment
    environment._PIN_WARNED = False
    err = io.StringIO()
    e = Environment("https://s", "u", "p", clio_name="dev", clio_run=lambda args: (0, "[INF] - clio:   8.1.0.158\n"), clio_pinned="7.0.0.1")
    with contextlib.redirect_stderr(err):
        e._need_clio()
        e._need_clio()
    assert err.getvalue() == "clio 8.1.0.158 (pinned 7.0.0.1)\n", err.getvalue()


def test_the_direct_transport_runs_a_process_over_http_and_hands_the_rest_to_clio():
    from creatio_schemas.transport import DirectTransport, open_transport

    class Clio:
        env, calls = "dev", []

        def run(self, args, cwd=None):
            self.calls.append(args)
            return "done"

    engine = (200, json.dumps({"success": True, "processId": "p-1", "resultParameterValues": {"Total": 42}}))
    restart_path = "/0/ServiceModel/AppInstallerService.svc/UnloadAppDomain"
    e, opener = env({
        ("POST", "/0/ServiceModel/ProcessEngineService.svc/RunProcess"): engine,
        ("POST", restart_path): (200, "{}"),
        ("GET", "/0/odata/Contact"): (200, '{"value":[]}'),
    })
    with tempfile.TemporaryDirectory() as tmp:
        project = Path(tmp) / "project.json"
        project.write_text(json.dumps({"environment": {"transport": "direct"}}), encoding="utf-8")
        lines, clio = [], Clio()
        site = open_transport(clio, project=project, log=lines.append, environment=e)
        assert isinstance(site, DirectTransport)
        run = site.run_process("UsrOrder_Process", {"Qty": 3}, ["Total"])
        assert run["success"] and run["results"] == {"Total": 42} and opener.requests[-1]["path"].endswith("/RunProcess")
        assert not clio.calls and lines[-1].split()[2:4] == ["run-process", "succeeded"], lines
        assert site.restart().ok
        assert any(r["method"] == "POST" and r["path"] == restart_path for r in opener.requests)
        assert all(args[0] != "restart-web-app" for args in clio.calls)


def test_direct_reads_and_compilation_result_over_http():
    from creatio_schemas.transport import open_transport

    uid = "5d2a1c3e-0000-4000-8000-000000000001"
    package_id = "5d2a1c3e-0000-4000-8000-000000000002"
    stamp = "2026-12-01T08:00:00Z"
    routes = {
        ("GET", "/0/odata/SysPackage"): (200, json.dumps({"value": [{"Id": package_id, "Name": "UsrPkg"}]})),
        ("GET", "/0/odata/SysSchema"): (200, json.dumps({"value": [{"Name": "UsrOrder", "UId": uid}]})),
        ("GET", "/0/odata/CompilationHistory"): (200, json.dumps({"value": [
            {"ProjectName": "UsrPkg.csproj", "CreatedOn": stamp, "Result": True}]})),
        ("GET", "/0/odata/SysProcessLog"): (200, json.dumps({"value": [
            {"Id": uid, "Status": {"Name": "Completed"}, "SysSchema": {"Name": "UsrOrder"},
             "CompleteDate": stamp}]})),
        ("GET", "/0/api/ConfigurationStatus/GetLastCompilationResult"): (200, json.dumps(
            {"buildResult": 1, "success": False, "errors": [
                {"fileName": "UsrOrder.UsrPkg.cs", "code": "CS1002", "message": "Expected token"}]})),
    }
    e, opener = env(routes)
    via = open_transport(type("ClioStub", (), {"env": "dev"})(), "direct", environment=e)
    assert via.schemas(uid, where=f"ModifiedOn gt {stamp}")[0]["Name"] == "UsrOrder"
    assert via.compilation_history(top=1) == [{"project": "UsrPkg.csproj", "at": stamp, "ok": True}]
    assert via.compilation_history(stamp)[0]["at"] == stamp
    assert via.process_log(uid)["state"] == "completed"
    assert "UsrOrder.UsrPkg.cs: error CS1002: Expected token" in via.compilation_log()
    assert "Finished building project: Configuration Errors: 1 Succeeded: False" in via.compilation_log()
    queries = [urllib.parse.parse_qs(r["query"]) for r in opener.requests if r["method"] == "GET"]
    assert queries[0]["$filter"] == [f"UId eq {uid}"]
    assert queries[1]["$filter"] == [f"(SysPackage/Id eq {package_id}) and (ModifiedOn gt {stamp})"]
    assert queries[2]["$top"] == ["1"] and queries[3]["$filter"] == [f"CreatedOn gt {stamp}"]
    assert queries[4]["$filter"] == [f"Id eq {uid}"]
    opener.routes[("POST", "/0/ServiceModel/ProcessEngineService.svc/RunProcess")] = (
        200, json.dumps({"success": True, "processId": uid, "resultParameterValues": {}}))
    proc = load("proc-run")
    out = io.StringIO()
    with patch.object(proc, "open_environment", return_value=e), contextlib.redirect_stdout(out):
        assert proc.main(["-e", "dev", "UsrOrder", "--transport", "direct"]) == 0
    assert "Completed" in out.getvalue()
    for table, read in (("SysPackage", lambda: via.schemas(uid)), ("SysSchema", lambda: via.schemas(uid)),
                        ("CompilationHistory", via.compilation_history), ("SysProcessLog", lambda: via.process_log(uid))):
        path = ("GET", "/0/odata/" + table)
        answer = opener.routes[path]
        opener.routes[path] = (500, "read failed")
        raises(read, RuntimeError, table)
        opener.routes[path] = answer
    opener.routes[("GET", "/0/odata/SysPackage")] = (200, '{"value":[]}')
    assert via.schemas(uid) == []
    opener.routes[("GET", "/0/odata/SysProcessLog")] = (200, '{"value":[]}')
    assert via.process_log(uid) is None
    path = ("GET", "/0/api/ConfigurationStatus/GetLastCompilationResult")
    opener.routes[path] = (500, "read failed")
    raises(via.compilation_log, RuntimeError, "compilation log")
    opener.routes[path] = (200, "{}")
    raises(via.compilation_log, RuntimeError, "unexpected compilation result")
    opener.routes[path] = (200, '{"buildResult":2,"success":true,"errors":[]}')
    assert "Errors: 0 Succeeded: True" in via.compilation_log()


def test_call_api_adds_the_application_prefix_on_both_frameworks():
    call = load("call")
    for core, given in ((False, "api/UsrOrder"), (True, "0/api/UsrOrder")):
        e, opener = env({("GET", "/0/api/UsrOrder"): (200, "{}")}, net_core=core)
        with patch.object(call, "open_environment", return_value=e), contextlib.redirect_stdout(io.StringIO()):
            assert call.main(["GET", given]) == 0
        assert opener.requests[-1]["path"] == "/0/api/UsrOrder"


def test_direct_restart_selects_service_and_reauthenticates_while_waiting():
    from creatio_schemas.transport import open_transport

    site = load("site")
    for core, prefix, method in ((False, "/0", "UnloadAppDomain"), (True, "", "RestartApp")):
        restart_path = f"{prefix}/ServiceModel/AppInstallerService.svc/{method}"
        poll_path = f"{prefix}/odata/Contact"
        answers = iter([(503, "starting"), (200, "{}")])
        e, opener = env({("POST", restart_path): (200, "{}"),
                         ("GET", poll_path): lambda req: next(answers)}, net_core=core, clio_name="dev")
        ticks, sleeps = iter([0, 15, 39, 39]), []
        out = io.StringIO()
        with patch.object(site, "open_environment", return_value=e), contextlib.redirect_stdout(out):
            assert site.main(["-e", "dev", "restart", "--transport", "direct"],
                             sleep=sleeps.append, clock=lambda: next(ticks)) == 0
        assert out.getvalue().splitlines() == ["... still starting (15 s)", "restarted in 39 s"]
        assert sleeps == [3]
        assert [r["path"] for r in opener.requests].count(restart_path) == 1
        assert [r["path"] for r in opener.requests].count("/ServiceModel/AuthService.svc/Login") == 3

    def lost(req):
        raise TimeoutError("timed out after restart")

    path = "/0/ServiceModel/AppInstallerService.svc/UnloadAppDomain"
    for answer, expected in ((lost, "unknown"), ((500, "refused"), "failed"), ((200, "{}"), "unknown")):
        e, opener = env({("POST", path): answer})
        ticks = iter([0, 1, 1])
        via = open_transport(type("ClioStub", (), {"env": "dev"})(), "direct", environment=e)
        result = via.restart(wait=1, clock=lambda: next(ticks), sleep=lambda _: None)
        assert result.state == expected and not result.safe_to_retry
        assert [r["path"] for r in opener.requests].count(path) == 1


def test_apply_dependencies_reconciles_and_reads_back_site_rows():
    from types import SimpleNamespace

    with tempfile.TemporaryDirectory() as tmp:
        descriptor = Path(tmp) / "descriptor.json"
        descriptor.write_text(json.dumps({"Descriptor": {"Name": "UsrPkg", "DependsOn": [{"Name": "UsrParent"}]}}),
                              encoding="utf-8")
        calls = []
        site = load("site")
        rows = iter([[{"Name": "UsrChild"}], [{"Name": "UsrParent"}], [{"Name": "UsrParent"}], []])
        env = SimpleNamespace(clio_name="dev", sql=lambda query: next(rows))
        ok, output = site.apply_dependencies(env, "UsrPkg", descriptor, calls.append)
        assert ok and json.loads(output) == {"package": "UsrPkg", "before": ["UsrChild"], "after": ["UsrParent"]}
        assert calls == [
            ["add-package-dependency", "--package-name", "UsrPkg", "--dependencies", "UsrParent", "-e", "dev"],
            ["remove-package-dependency", "--package-name", "UsrPkg", "--dependencies", "UsrChild", "-e", "dev"],
        ]
        assert site.apply_dependencies(env, "UsrPkg", descriptor, calls.append)[0] and len(calls) == 2
        for name in ("UsrPkg", "UsrChild"):
            try:
                site.apply_dependencies(env, name, descriptor, calls.append)
            except ValueError as exc:
                assert "absent" in str(exc) if name == "UsrPkg" else "does not belong" in str(exc)
            else:
                raise AssertionError("invalid dependency request was accepted")


def test_apply_dependencies_uses_sql_only_for_the_archive_refusal():
    from unittest.mock import Mock

    with tempfile.TemporaryDirectory() as folder:
        descriptor = Path(folder) / "descriptor.json"
        descriptor.write_text('{"Descriptor": {"Name": "UsrPkg", "DependsOn": [{"Name": "UsrParent"}]}}',
                              encoding="utf-8")
        site = load("site")
        for before, operation in (([], "insert into"), (["UsrParent", "UsrChild"], "delete from")):
            env = Mock(clio_name="dev")
            graph = [
                {"Package": name, "Id": name, "Level": level, "Dependency": dependency, "DependencyId": dependency}
                for name, level, dependency in [
                    ("UsrParent", 2, None), ("UsrChild", 5, None),
                    ("UsrPkg", 6 if before else 0, None),
                    ("UsrOrder", 7 if before else 1, "UsrPkg"),
                    ("UsrShipment", 8 if before else 2, "UsrOrder"),
                ] + [("UsrPkg", 6, name) for name in before]
            ]
            env.sql.side_effect = [[{"Name": name} for name in before] or [{"Name": None}],
                                   graph, [{"Name": "UsrParent"}]]
            refusal = "Unable to change package created by third-party publisher or installed from the file archive"
            run = Mock(side_effect=RuntimeError(refusal)) if before else Mock(return_value=refusal)
            ok, output = site.apply_dependencies(env, "UsrPkg", descriptor, run)
            assert ok and "sql fallback" in output, output
            env.sql_exec.assert_called_once()
            statement = env.sql_exec.call_args.args[0]
            assert statement.startswith(f'with dependency_change as ({operation} "SysPackageDependency"')
            assert 'set "HierarchyLevel" = levels.level' in statement
            for name, old, new in (("UsrPkg", 6 if before else 0, 3), ("UsrOrder", 7 if before else 1, 4),
                                   ("UsrShipment", 8 if before else 2, 5)):
                assert f"('{name}', {new})" in statement and f"{name} {old} -> {new}" in output
            assert "('UsrParent'," not in statement and "('UsrChild'," not in statement
            if not before:
                for problem, bad_graph in [
                    ("missing packages", [row for row in graph if row["Package"] != "UsrParent"]),
                    ("dependency cycle", graph + [dict(graph[0], Dependency="UsrShipment", DependencyId="UsrShipment")]),
                    ("invalid existing level", [dict(graph[0], Level=None), *graph[1:]]),
                    ("ambiguous package", graph + [dict(graph[0], Id="UsrOther")]),
                    ("missing dependency", [dict(graph[0], DependencyId="UsrOther"), *graph[1:]]),
                ]:
                    env.sql_exec.reset_mock()
                    env.sql.side_effect = [[{"Name": None}], bad_graph]
                    try:
                        site.apply_dependencies(env, "UsrPkg", descriptor, run)
                    except ValueError as exc:
                        assert problem in str(exc), exc
                    else:
                        raise AssertionError(f"fallback accepted {problem}")
                    env.sql_exec.assert_not_called()
                current_graph = [dict(row, Level={"UsrPkg": 3, "UsrOrder": 4, "UsrShipment": 5}.get(
                    row["Package"], row["Level"])) for row in graph]
                env.sql.side_effect = [[{"Name": None}], current_graph, [{"Name": "UsrParent"}]]
                ok, output = site.apply_dependencies(env, "UsrPkg", descriptor, run)
                assert ok and "HierarchyLevel changed" not in output
                assert env.sql_exec.call_args.args[0].startswith('insert into "SysPackageDependency"')
        env.sql.side_effect = None
        env.sql.return_value = [{"Name": None}]
        env.sql_exec.reset_mock()
        try:
            site.apply_dependencies(env, "UsrPkg", descriptor, Mock(side_effect=RuntimeError("other refusal")))
        except RuntimeError as exc:
            assert str(exc) == "other refusal"
        else:
            raise AssertionError("unexpected SQL fallback")
        env.sql_exec.assert_not_called()


def test_mutations_through_call_and_run_process_never_run_twice():
    """S64-T02: the contract table - success, refused before the request, answer lost after the write, partial failure,
    reconciliation impossible - for `run_process` and a non-GET `call` on both adapters."""
    from creatio_schemas.transport import open_transport

    run_path, svc_path, log_path = ("/0/ServiceModel/ProcessEngineService.svc/RunProcess", "/0/rest/UsrSvc/Do",
                                    "/0/odata/SysProcessLog")
    stub = type("ClioStub", (), {"env": "dev"})()
    pid = "5d2a1c3e-0000-4000-8000-000000000001"
    row = {"Id": pid, "Name": "UsrOrder_Process", "Status": {"Name": "Running"}, "SysSchema": {"Name": "UsrOrder_Process"},
           "StartDate": "2026-12-06T10:00:00Z", "CompleteDate": None, "ErrorDescription": None, "OwnerId": None}

    def applied_then_lost(req):
        site.append(req.full_url)  # the fake site carries the request out, then the answer never arrives
        raise TimeoutError("timed out")

    def refused(req):
        raise urllib.error.URLError(ConnectionRefusedError("No connection could be made because the target machine actively refused it"))

    engine_ok = (200, json.dumps({"success": True, "processId": pid, "resultParameterValues": {"Total": 42}}))
    one_row, no_read = (200, json.dumps({"value": [row]})), (500, "read failed")
    cases = (  # (case, RunProcess answer, SysProcessLog answer, state, reconciled, journal text)
        ("success", engine_ok, one_row, "succeeded", False, f"processId {pid}"),
        ("failure before the request", refused, one_row, "not_started", False, "nothing sent"),
        ("lost answer after the write", applied_then_lost, one_row, "succeeded", True, f"SysProcessLog {pid}"),
        ("partial failure", engine_ok, no_read, "succeeded", False, f"processId {pid}"),
        ("reconciliation impossible", applied_then_lost, no_read, "unknown", False, "check the site"),
    )
    for case, answer, log_answer, state, reconciled, text in cases:
        site, lines = [], []
        e, opener = env({("POST", run_path): answer, ("GET", log_path): log_answer})
        via = open_transport(stub, "direct", log=lines.append, environment=e)
        run = via.run_process("UsrOrder_Process", {"Qty": 3}, ["Total"])
        m = run["mutation"]
        assert (m.state, m.reconciled, m.via) == (state, reconciled, "direct"), (case, m)
        assert text in m.line and lines[-1] == "  " + m.line, (case, m.line, lines)
        assert [r["path"] for r in opener.requests].count(run_path) == 1, case
        if case == "partial failure":
            assert run["success"] and run["results"] == {"Total": 42}
            raises(lambda: via.process_log(run["processId"]), RuntimeError, "SysProcessLog")
        if reconciled:
            assert run["processId"] == pid and m.line.split()[3:5] == ["succeeded", "(reconciled)"], m.line
            query = urllib.parse.parse_qs(opener.requests[-1]["query"])["$filter"][0]
            assert query.startswith("SysSchema/Name eq 'UsrOrder_Process' and StartDate ge "), query
        if state == "unknown":
            assert not run["success"] and not m.safe_to_retry
    e, opener = env({("POST", run_path): engine_ok}, login=(200, json.dumps({"Code": 1, "Message": "denied"})))
    m = open_transport(stub, "direct", environment=e).run_process("UsrOrder_Process")["mutation"]
    assert m.state == "not_started" and not any(r["path"] == run_path for r in opener.requests), m
    e, opener = env({("POST", run_path): engine_ok, ("GET", log_path): (200, json.dumps({"value": [row, dict(row, Id="x")]}))})
    opener.routes[("POST", run_path)] = applied_then_lost
    m = open_transport(stub, "direct", environment=e).run_process("UsrOrder_Process")["mutation"]
    assert m.state == "unknown" and "2 runs" in m.line, m.line
    from creatio_schemas import transport
    answers = iter([(200, '{"value": []}'), one_row])  # the row shows once the engine commits the run
    e, opener = env({("POST", run_path): applied_then_lost, ("GET", log_path): lambda req: next(answers)})
    with patch.object(transport.time, "sleep") as slept:
        m = open_transport(stub, "direct", environment=e).run_process("UsrOrder_Process")["mutation"]
    assert m.state == "succeeded" and m.reconciled and slept.call_count == 1, m.line
    e, opener = env({("POST", run_path): applied_then_lost, ("GET", log_path): (200, '{"value": []}')})
    with patch.object(transport, "RECONCILE_WAIT_S", 0):
        m = open_transport(stub, "direct", environment=e).run_process("UsrOrder_Process")["mutation"]
    assert m.state == "unknown" and "postcondition not found" in m.line and [r["path"] for r in opener.requests].count(run_path) == 1

    found = lambda: "UsrOrder o-1"  # noqa: E731 - the caller's postcondition: an OData read of what the service produced
    calls = (  # (case, answer, check, state, reconciled, journal text)
        ("success", (200, '{"ok": true}'), None, "succeeded", False, "HTTP 200"),
        ("failure before the request", refused, found, "not_started", False, "nothing sent"),
        ("lost answer after the write", applied_then_lost, found, "succeeded", True, "UsrOrder o-1"),
        ("partial failure", (500, "Object reference not set"), found, "failed", False, "effect unknown"),
        ("reconciliation impossible", applied_then_lost, None, "unknown", False, "check the site"),
    )
    for case, answer, check, state, reconciled, text in calls:
        site, lines = [], []
        e, opener = env({("POST", svc_path): answer})
        via = open_transport(stub, "direct", log=lines.append, environment=e)
        m = via.call("POST", "rest/UsrSvc/Do", {"x": 1}, check=check)
        assert (m.state, m.reconciled) == (state, reconciled) and text in m.line and lines[-1] == "  " + m.line, (case, m.line)
        assert [r["path"] for r in opener.requests].count(svc_path) == 1, case
    e, opener = env({("GET", svc_path): (200, '{"ok": true}')})
    assert open_transport(stub, "direct", environment=e).call("GET", "rest/UsrSvc/Do").json() == {"ok": True}

    class Clio:
        env = "dev"

        def __init__(self, answer):
            self.answer, self.calls = answer, []

        def call_service(self, path, body):
            self.calls.append(path)
            if isinstance(self.answer, BaseException):
                raise self.answer
            return self.answer

    clio_cases = (
        ("success", {"ok": True}, None, "succeeded", False, "via clio"),
        ("failure before the request", OSError("clio not found"), found, "not_started", False, "nothing sent"),
        ("lost answer after the write", RuntimeError("The operation was canceled (Timeout)"), found, "succeeded", True, "UsrOrder o-1"),
        ("partial failure", RuntimeError("clio call-service wrote no response"), found, "failed", False, "effect unknown"),
        ("reconciliation impossible", RuntimeError("timed out"), None, "unknown", False, "check the site"),
    )
    for case, answer, check, state, reconciled, text in clio_cases:
        clio, lines = Clio(answer), []
        m = open_transport(clio, "clio", log=lines.append).call("POST", "ServiceModel/UsrSvc.svc/Do", {}, check=check)
        assert (m.state, m.reconciled, m.via) == (state, reconciled, "clio") and text in m.line, (case, m.line)
        assert lines[-1] == "  " + m.line and len(clio.calls) == 1, case
    assert json.loads(open_transport(Clio({"ok": True}), "clio").call("POST", "x").output) == {"ok": True}


if __name__ == "__main__":
    for fn in [v for k, v in list(globals().items()) if k.startswith("test_")]:
        fn()
        print("ok", fn.__name__)
