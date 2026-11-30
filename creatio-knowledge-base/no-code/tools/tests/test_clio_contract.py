"""Checks for clio_contract.py, without clio or an environment."""

import re
import sys
import tempfile
from io import StringIO
from pathlib import Path
from contextlib import redirect_stdout

TOOLS = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(TOOLS))

import clio_contract as cc  # noqa: E402
import sync_clio_docs  # noqa: E402

ONE_LINE = """NAME
        push-pkg - install

OPTIONS
        Package name (pos. 0) Name of the folder
        package file

        --force                 -f          Overwrite

        --skip-dates                        Do not stamp

EXAMPLE
        --not-an-option                     below the section
"""
ALONE = """OPTIONS
        -e, --environment <ENVIRONMENT_NAME>
            Target environment name

        --raw
            Print the JSON

TIMEOUT
        --nope  x
"""


def test_both_help_layouts_are_read():
    assert cc.options(ONE_LINE) == {"pos 0": "Package name Name of the folder", "--force": "-f Overwrite", "--skip-dates": "- Do not stamp"}
    assert cc.options(ALONE) == {"--environment": "-e Target environment name", "--raw": "- Print the JSON"}


def test_a_removed_and_an_added_option_are_one_line_and_exit_1():
    with tempfile.TemporaryDirectory() as tmp:
        folder = Path(tmp)
        cc.snapshot(folder, lambda command: ONE_LINE, "1.0.0.1")
        assert (folder / "VERSION").read_text() == "1.0.0.1\n"
        assert cc.check(folder, lambda command: ONE_LINE, "1.0.0.1") == ([], "clio 1.0.0.1 against snapshots of 1.0.0.1: 0 differences")
        newer = ONE_LINE.replace("--force                 -f          Overwrite", "--skip-lock                         Do not lock")
        lines, closing = cc.check(folder, lambda command: newer if command == "push-pkg" else ONE_LINE, "1.0.0.2")
        assert lines == ["push-pkg: option --force removed; option --skip-lock added"], lines
        assert closing == "clio 1.0.0.2 against snapshots of 1.0.0.1: 1 differences", closing
        cc.help_of, original = (lambda command: newer if command == "push-pkg" else ONE_LINE), cc.help_of
        cc.FOLDER, folder_was = folder, cc.FOLDER
        try:
            out = StringIO()
            with redirect_stdout(out):
                assert cc.main(["check"]) == 1
            assert "push-pkg: option --force removed; option --skip-lock added" in out.getvalue()
        finally:
            cc.help_of, cc.FOLDER = original, folder_was


def test_the_wrapped_list_agrees_with_the_toolkits_and_the_docs():
    documented = {c for commands in sync_clio_docs.BLOCKS.values() for c in commands}
    assert set(cc.WRAPPED) <= documented | {"call-service"}, set(cc.WRAPPED) - documented
    called = set()
    for path in TOOLS.rglob("*.py"):
        if "tests" not in path.parts and path.name != "sync_clio_docs.py":
            called |= {m[1] for m in re.finditer(r'(?:\[|\(\[|"clio", )"([a-z]+(?:-[a-z]+)+)"', path.read_text(encoding="utf-8"))}
    assert (called & documented) - set(cc.WRAPPED) == set(), (called & documented) - set(cc.WRAPPED)


def test_the_shipped_snapshots_cover_the_wrapped_commands():
    assert all((cc.FOLDER / f"{c}.txt").is_file() for c in cc.WRAPPED) and (cc.FOLDER / "VERSION").is_file()


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            print("ok", name)
