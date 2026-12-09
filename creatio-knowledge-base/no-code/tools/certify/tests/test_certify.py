"""Check freshness, evidence recording and the generated certification table."""

import json
from pathlib import Path
import shutil
import sys
import os
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import certify as c


def test_status_and_gate(tmp: Path) -> None:
    tools = tmp / "tools"
    records = tmp / "status-records"
    generator = tools / "process/proc.py"
    generator.parent.mkdir(parents=True)
    shutil.copyfile(c.TOOLS / "process/proc.py", generator)
    build = c.project_build(None)
    record = {
        "kind": "process", "build": build, "source_hash": c.source_hash("process", tools),
        "installed": True, "semantic": "same",
    }
    c.write_record(records, record)
    assert c.cells(build, records, tools)["process"][0] == "certified"
    c.require_fresh(build, records, tools)
    source = generator.read_bytes()
    generator.write_bytes(bytes([source[0] ^ 1]) + source[1:])
    status = c.cells(build, records, tools)["process"][0]
    assert status == "stale (generator changed)"
    print(f"Scratch process cell after one-byte edit: {status}")
    try:
        c.require_fresh(build, records, tools)
    except AssertionError as exc:
        assert str(exc) == "process/8.3.2: stale (generator changed)"
    else:
        raise AssertionError("Expected a stale cell to fail the gate")
    assert c.cells("", records, tools)["process"][0] == "stale (build unknown)"
    project = tmp / "project.json"
    project.write_text(json.dumps({"environment": {"platformVersion": "8.3.3"}}), encoding="utf-8")
    assert {status for status, _ in c.cells(c.project_build(project), records, tools).values()} == {"never"}
    project.write_text(json.dumps({"environment": {"platformVersion": "../bad"}}), encoding="utf-8")
    try:
        c.project_build(project)
    except ValueError as exc:
        assert "platformVersion" in str(exc)
    else:
        raise AssertionError("Expected an invalid project build to fail")
    record["source_hash"] = c.source_hash("process", tools)
    record["installed"] = False
    c.write_record(records, record)
    assert c.cells(build, records, tools)["process"][0] == "not certified"
    record["kind"] = "object"
    misplaced = records / "process" / f"{build}.json"
    misplaced.write_text(json.dumps(record), encoding="utf-8")
    try:
        c.cells(build, records, tools)
    except ValueError as exc:
        assert "Wrong build or kind" in str(exc)
    else:
        raise AssertionError("Expected a misplaced record to fail")


def test_render(tmp: Path) -> None:
    doc = tmp / "COMPATIBILITY.md"
    doc.write_text(f"Before\n{c.START}\nold\n{c.END}\nAfter\n", encoding="utf-8")
    matrix = {
        "page-classic": ("certified", {"runtime": "none", "readback": "same | served"}),
        "process": ("certified", {"scenario": "complex", "shape": "script-task"}),
    }
    c.regenerate(doc, c.BASELINE, matrix)
    text = doc.read_text(encoding="utf-8")
    assert text.startswith(f"Before\n{c.START}\n") and text.endswith(f"{c.END}\nAfter\n")
    assert "same &#124; served | not proved" in text
    assert "complex (script-task)" in text
    c.regenerate(doc, c.BASELINE, matrix)
    assert doc.read_text(encoding="utf-8") == text


def test_record_run(tmp: Path) -> None:
    sys.path.insert(0, str(c.KIT / "dev/measure"))
    from roundtrip import build

    sent = build(tmp / "sent")
    back = tmp / "back" / sent.name
    shutil.copytree(sent, back)
    records = tmp / "records"
    proof = {
        "source_hash": c.source_hash("sql"), "scenario": "create",
        "installed": True, "items": ["SqlScripts/UsrRtProbePostgreSql"], "readback": "same",
    }
    evidence = {"site_fingerprint": "0" * 64, "cells": {"sql": proof}}
    assert c.record_run(c.BASELINE, evidence, sent, back, records) == 1
    status, record = c.cells(c.BASELINE, records)["sql"]
    assert status == "certified" and record["byte"] == "same" and record["semantic"] == "same", record

    sql_folder = back / "SqlScripts/UsrRtProbePostgreSql"
    sql_file = next(sql_folder.glob("*.sql"))
    sql_file.write_bytes(sql_file.read_bytes().replace(b"select 1", b"select 2"))
    assert c.record_run(c.BASELINE, evidence, sent, back, records) == 1
    status, record = c.cells(c.BASELINE, records)["sql"]
    assert status == "not certified" and record["semantic"].startswith("differs ("), record

    shutil.rmtree(back / "SqlScripts")
    assert c.record_run(c.BASELINE, evidence, sent, back, records) == 1
    status, record = c.cells(c.BASELINE, records)["sql"]
    assert status == "not certified" and "missing artifact" in record["semantic"]

    invalid = [
        ({"site_fingerprint": "bad"}, "site_fingerprint"),
        ({"cells": {"unknown": proof}}, "Unknown generator"),
        ({"cells": {"sql": {**proof, "source_hash": "bad"}}}, "Invalid source hash"),
        ({"cells": {"sql": {**proof, "scenario": "bad"}}}, "Unknown scenario"),
        ({"cells": {"rule": proof}}, "requires the replacing-rule-patch"),
        ({"cells": {"sql": {**proof, "items": ["../bad"]}}}, "Invalid artifact list"),
    ]
    for overrides, message in invalid:
        try:
            c.record_run(c.BASELINE, {**evidence, **overrides}, sent, back, records)
        except ValueError as exc:
            assert message in str(exc)
        else:
            raise AssertionError(f"Expected {message}")


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as folder:
        root = Path(folder)
        test_status_and_gate(root)
        test_render(root)
        test_record_run(root)
    # The repo's own cells go stale on every generator edit; only CERTIFY_STRICT=1 (a release check) fails on them.
    if os.environ.get("CERTIFY_STRICT"):
        c.require_fresh(c.BASELINE)
    else:
        stale = [k for k, (status, _) in c.cells(c.BASELINE).items() if status.startswith("stale")]
        if stale:
            print("stale (re-certify before a release):", ", ".join(stale))
    print("ok")
