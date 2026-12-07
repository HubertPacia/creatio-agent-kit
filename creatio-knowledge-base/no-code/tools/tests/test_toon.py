"""S60: the dev DSL reader shared by objects, rules and processes.  python tests/test_toon.py"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from creatio_schemas.toon import ToonError, cells, flags, read_blocks  # noqa: E402

SAMPLE = """﻿# two objects, the lookup first
UsrContractType,Contract type,[S60-T01] contract kinds,lookup

UsrContract,Contract,[S60-T01] contracts register,,t
UsrNumber,Number,text,,rip
"UsrNote, long",Note,mtext
UsrAmount,Amount,dec2,,,0
"""


def test_blocks_rows_and_cells_with_quoting_comments_and_a_bom():
    blocks = read_blocks(SAMPLE)
    assert [len(b) for b in blocks] == [1, 4]
    assert blocks[0][0] == ["UsrContractType", "Contract type", "[S60-T01] contract kinds", "lookup"]
    assert blocks[1][2] == ["UsrNote, long", "Note", "mtext"]
    assert cells(blocks[1][2], 6) == ["UsrNote, long", "Note", "mtext", "", "", ""]
    assert cells(blocks[1][3], 6)[5] == "0"


def test_too_many_cells_and_an_unknown_flag_are_named():
    try:
        cells(["a", "b", "c"], 2)
        raise AssertionError("3 cells passed as 2")
    except ToonError as e:
        assert "3 cells, at most 2" in str(e) and "quote" in str(e)
    letters = {"r": "required", "i": "indexed"}
    assert flags("rir", letters) == ["required", "indexed"]
    assert flags("", letters) == []
    try:
        flags("rz", letters)
        raise AssertionError("z passed")
    except ToonError as e:
        assert "'z'" in str(e) and "i=indexed" in str(e)


def test_indented_rows_belong_to_the_row_above_and_flat_rows_have_none():
    blocks = read_blocks("Head,x\nRead,read\n  entity,UsrContract\n  filter\n    UsrAmount,>,1\n  collection,\nDone,end\n")
    head, read, done = blocks[0]
    assert head.sub == [] and done == ["Done", "end"] and done.sub == []
    assert read.sub == [["entity", "UsrContract"], ["filter"], ["collection", ""]]
    assert read.sub[1].sub == [["UsrAmount", ">", "1"]] and read.sub[0].sub == []
    assert all(row.sub == [] for row in read_blocks(SAMPLE)[1])
    try:
        read_blocks("  Head,x\n")
        raise AssertionError("an indented first row passed")
    except ToonError as e:
        assert "line 1: an indented row with no row above it" in str(e)


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            print("ok", name)
